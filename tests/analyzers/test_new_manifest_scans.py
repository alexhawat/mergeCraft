"""Differential analyzers compare with the base revision, and say when they could not.

The scanners are stubbed at ``run_plan``: the fake reads the files the adapter
handed it and reports a planted advisory in the tool's own JSON shape. The
adapter, its git reads and its parsers are the production ones.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from mergecraft.analyzers import contracts, execution, supply_chain
from mergecraft.analyzers.adapters import AdapterRunResult, run_adapter
from mergecraft.analyzers.resolve import AnalyzerPlan
from mergecraft.analyzers.run import AnalyzerOutcome

if TYPE_CHECKING:
    from collections.abc import Callable

_SUPPLY_CHAIN = ("osv-scanner", "trivy")
_BAD = "vulnerable==1.0\n"
_GOOD = "fine==1.0\n"
_SPEC = '{"openapi": "3.0.3", "info": {"title": "t", "version": "1"}, "paths": {}}\n'
_CHANGED = {
    "osv-scanner": "requirements.txt",
    "trivy": "requirements.txt",
    "oasdiff": "openapi/api.yaml",
    "buf": "proto/api.proto",
    "squawk": "db/migrations/001.sql",
}


def _git(repo: Path, *args: str) -> str:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
    done = subprocess.run(
        ["git", *identity, *args], cwd=repo, check=True, capture_output=True, text=True
    )
    return done.stdout


def _write(repo: Path, files: dict[str, str | None]) -> None:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if text is None:
            path.unlink()
        else:
            path.write_text(text, encoding="utf-8")


def _repo(tmp_path: Path, base: dict[str, str], head: dict[str, str | None]) -> Path:
    """A repository on branch ``change`` whose ``main`` holds ``base``."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _write(repo, {"README": "x\n", **base})
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "base")
    _git(repo, "checkout", "-qb", "change")
    _write(repo, head)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "change")
    return repo


def _report(tool_id: str, root: Path, argv: tuple[str, ...]) -> str:
    """The stub scanner's report on every planted line below ``root``."""
    if tool_id == "trivy" and argv[1] == "config":
        hits = [arg for arg in argv if Path(arg).is_file() and "vulnerable" in _text(Path(arg))]
        rows = [{"ID": "AVD-1", "Severity": "CRITICAL", "Title": "planted"}]
        return json.dumps(
            {
                "SchemaVersion": 2,
                "Results": [{"Target": t, "Misconfigurations": rows} for t in hits],
            }
        )
    paths = [p for p in sorted(root.rglob("*")) if p.is_file() and p.name.startswith("req")]
    hits = [str(p) for p in paths if "vulnerable" in _text(p)]
    if tool_id == "trivy":
        found = [{"VulnerabilityID": "CVE-1", "Severity": "CRITICAL", "PkgName": "vulnerable"}]
        return json.dumps(
            {"SchemaVersion": 2, "Results": [{"Target": t, "Vulnerabilities": found} for t in hits]}
        )
    vulnerable = {
        "package": {"name": "vulnerable"},
        "vulnerabilities": [{"id": "CVE-1", "max_severity": "9.8"}],
    }
    return json.dumps(
        {"results": [{"source": {"path": t}, "packages": [vulnerable]} for t in hits]}
    )


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _stub(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    tool_id: str,
    report: Callable[[AnalyzerPlan], tuple[str, int]] | None = None,
) -> list[tuple[str, ...]]:
    """Replace the scanner process; return the list its command lines are added to."""
    runs: list[tuple[str, ...]] = []

    def run(plan: AnalyzerPlan, **_kwargs: Any) -> AnalyzerOutcome:
        runs.append(plan.argv)
        assert plan.cwd is not None
        text, code = report(plan) if report else (_report(tool_id, plan.cwd, plan.argv), 0)
        output = tmp_path / f"report-{len(runs)}"
        output.write_text(text, encoding="utf-8")
        return AnalyzerOutcome(
            name=tool_id,
            command=tool_id,
            status="failed" if code else "passed",
            output=text,
            exit_code=code,
            output_path=str(output),
        )

    plan = AnalyzerPlan(manifest_id=tool_id, mode="managed", argv=(tool_id,))
    sandbox = SimpleNamespace(can_run=True, skip_reason=None, context=None)
    monkeypatch.setattr(contracts, "resolve_analyzer", lambda **_k: plan)
    for module in (supply_chain, contracts):
        monkeypatch.setattr(module, "_provision_plan", lambda *_a, **_k: (plan, None))
    for module in (supply_chain, execution):
        monkeypatch.setattr(module, "plan_sandbox", lambda **_k: sandbox)
        monkeypatch.setattr(module, "finalize_plan", lambda p, **_k: p)
        monkeypatch.setattr(module, "run_plan", run)
    return runs


def _scan(
    tool_id: str,
    repo: Path,
    changed: list[str],
    *,
    base_ref: str | None = "main",
    tier: Any = "trusted",
) -> AdapterRunResult:
    return run_adapter(
        tool_id=tool_id, repo_root=repo, changed_files=changed, tier=tier, base_ref=base_ref
    )


def _found(result: AdapterRunResult) -> list[tuple[str, str, str]]:
    return [(item.path, item.severity, item.introduced_by_pr) for item in result.findings]


def _why(result: AdapterRunResult) -> str:
    return result.skip_reason or getattr(result, "incomplete_reason", None) or ""


# ── files without a base version ─────────────────────────────────────────────


@pytest.mark.parametrize("tool_id", _SUPPLY_CHAIN)
@pytest.mark.parametrize("beside", [False, True], ids=["alone", "beside-a-modified-file"])
def test_every_advisory_in_an_added_manifest_is_new(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool_id: str, beside: bool
) -> None:
    head: dict[str, str | None] = {"svc/requirements.txt": _BAD}
    if beside:
        head["requirements.txt"] = "fine==2.0\n"
    repo = _repo(tmp_path, {"requirements.txt": _GOOD}, head)
    _stub(monkeypatch, tmp_path, tool_id)

    result = _scan(tool_id, repo, list(head))

    assert _found(result) == [("svc/requirements.txt", "Critical", "true")]
    assert (result.skipped, result.could_not_run) == (False, False)


def test_the_pipeline_publishes_an_advisory_in_an_added_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The finding survives diff scoping and the comparison with a full base run."""
    from mergecraft.analyzers import pipeline, sandbox
    from mergecraft.analyzers.registry import get_manifest

    monkeypatch.setattr(sandbox, "analyzer_egress_skip_reason", lambda **_k: None)
    source = "".join(f"line {number}\n" for number in range(200))
    repo = _repo(tmp_path, {}, {"svc/requirements.txt": _BAD, "notes.txt": source})
    _stub(monkeypatch, tmp_path, "osv-scanner")
    monkeypatch.setattr(pipeline, "detect_enabled", lambda **_k: [get_manifest("osv-scanner")])

    state = pipeline.run_analyzer_pipeline(
        repo_root=repo,
        changed_files=["svc/requirements.txt", "notes.txt"],
        tier="trusted",
        base_ref="main",
        diff_text=_git(repo, "diff", "main...change"),
    )

    assert [(row["path"], row["introduced_by_pr"]) for row in state.findings] == [
        ("svc/requirements.txt", "true")
    ]
    assert [(row.status, row.could_not_run) for row in state.analyzers] == [("failed", False)]


@pytest.mark.parametrize("name", ["Dockerfile", "infra/main.tf"])
def test_an_added_infrastructure_file_is_scanned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    repo = _repo(tmp_path, {}, {name: "# vulnerable\n"})
    _stub(monkeypatch, tmp_path, "trivy")

    result = _scan("trivy", repo, [name])

    assert _found(result) == [(name, "Critical", "true")]


@pytest.mark.parametrize("tool_id", _SUPPLY_CHAIN)
def test_a_clean_added_manifest_is_a_finished_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool_id: str
) -> None:
    repo = _repo(tmp_path, {}, {"requirements.txt": _GOOD})
    runs = _stub(monkeypatch, tmp_path, tool_id)

    result = _scan(tool_id, repo, ["requirements.txt"])

    assert len(runs) == 1
    assert (result.findings, result.skipped, result.could_not_run) == ([], False, False)


@pytest.mark.parametrize("tool_id", _SUPPLY_CHAIN)
def test_an_advisory_the_base_already_has_stays_silent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool_id: str
) -> None:
    repo = _repo(tmp_path, {"requirements.txt": _BAD}, {"requirements.txt": _BAD + _GOOD})
    _stub(monkeypatch, tmp_path, tool_id)

    result = _scan(tool_id, repo, ["requirements.txt"])

    assert (result.findings, result.skipped, result.could_not_run) == ([], False, False)


@pytest.mark.parametrize("base_ref", ["main", None], ids=["given", "detected"])
@pytest.mark.parametrize("tool_id", _SUPPLY_CHAIN)
def test_the_base_side_is_read_from_the_base_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool_id: str, base_ref: str | None
) -> None:
    """A ``*.base.*`` file in the reviewed tree is not the earlier version of its neighbour."""
    repo = _repo(
        tmp_path,
        {"requirements.txt": _GOOD, "requirements.base.txt": _BAD},
        {"requirements.txt": _BAD},
    )
    _stub(monkeypatch, tmp_path, tool_id)

    result = _scan(tool_id, repo, ["requirements.txt"], base_ref=base_ref)

    assert _found(result) == [("requirements.txt", "Critical", "true")]


@pytest.mark.parametrize("tool_id", _SUPPLY_CHAIN)
def test_a_deleted_manifest_needs_no_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool_id: str
) -> None:
    repo = _repo(tmp_path, {"requirements.txt": _BAD}, {"requirements.txt": None})
    runs = _stub(monkeypatch, tmp_path, tool_id)

    result = _scan(tool_id, repo, ["requirements.txt"])

    assert runs == []
    assert result.skipped is True
    assert (result.could_not_run, result.tool_error) == (False, False)


# ── a base or a file that cannot be read ─────────────────────────────────────


# squawk reads the head only, so a wrong base does not stop it; a missing one does.
_UNRESOLVABLE = [(tool, None) for tool in sorted(_CHANGED)] + [
    (tool, "no-such-ref") for tool in sorted(_CHANGED) if tool != "squawk"
]


@pytest.mark.parametrize(("tool_id", "base_ref"), _UNRESOLVABLE)
def test_an_unresolvable_base_makes_the_scan_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool_id: str, base_ref: str | None
) -> None:
    name = _CHANGED[tool_id]
    _write(tmp_path, {name: _BAD})  # no repository, so no base can be detected
    runs = _stub(monkeypatch, tmp_path, tool_id)

    result = _scan(tool_id, tmp_path, [name], base_ref=base_ref)

    assert runs == []
    assert result.could_not_run is True
    assert "base" in _why(result)


def _drop_base_object(repo: Path, name: str) -> None:
    blob = _git(repo, "rev-parse", f"main:{name}").strip()
    (repo / ".git" / "objects" / blob[:2] / blob[2:]).unlink()


@pytest.mark.parametrize("tool_id", ["osv-scanner", "trivy", "oasdiff", "buf"])
def test_a_base_file_that_exists_but_cannot_be_read_is_not_an_added_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool_id: str
) -> None:
    name = _CHANGED[tool_id]
    repo = _repo(tmp_path, {name: _GOOD}, {name: _BAD})
    _drop_base_object(repo, name)
    _stub(monkeypatch, tmp_path, tool_id)

    result = _scan(tool_id, repo, [name])

    assert result.could_not_run is True
    assert result.findings == []
    assert name in _why(result)


@pytest.mark.parametrize("tool_id", _SUPPLY_CHAIN)
def test_one_unreadable_base_file_does_not_stop_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool_id: str
) -> None:
    files = {"requirements.txt": _GOOD, "svc/requirements.txt": "fine==3.0\n"}
    repo = _repo(tmp_path, files, dict.fromkeys(files, _BAD))
    _drop_base_object(repo, "requirements.txt")
    _stub(monkeypatch, tmp_path, tool_id)

    result = _scan(tool_id, repo, list(files))

    assert _found(result) == [("svc/requirements.txt", "Critical", "true")]
    assert result.could_not_run is True
    assert "requirements.txt" in _why(result)


@pytest.mark.parametrize("tool_id", _SUPPLY_CHAIN)
@pytest.mark.parametrize("shape", ["missing", "outside-link"])
def test_matching_files_that_were_not_scanned_are_never_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool_id: str, shape: str
) -> None:
    repo = _repo(tmp_path, {}, {"other.txt": "x\n"})
    if shape == "outside-link":
        (tmp_path / "elsewhere").write_text(_BAD, encoding="utf-8")
        (repo / "requirements.txt").symlink_to(tmp_path / "elsewhere")
    runs = _stub(monkeypatch, tmp_path, tool_id)

    result = _scan(tool_id, repo, ["requirements.txt"])

    assert runs == []
    assert result.could_not_run is True
    assert "requirements.txt" in _why(result)


@pytest.mark.parametrize("tool_id", _SUPPLY_CHAIN)
def test_an_untrusted_tree_cannot_supply_its_own_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool_id: str
) -> None:
    from mergecraft.analyzers import sandbox

    monkeypatch.setattr(sandbox, "analyzer_egress_skip_reason", lambda **_k: None)
    _write(tmp_path, {"requirements.txt": _BAD, "requirements.base.txt": _BAD})
    _stub(monkeypatch, tmp_path, tool_id)

    result = _scan(tool_id, tmp_path, ["requirements.txt"], base_ref=None, tier="untrusted")

    assert result.could_not_run is True
    assert "base" in _why(result)


# ── contract tools with an added file ────────────────────────────────────────

_REMOVED = '[{"id": "api-removed", "text": "api removed", "level": 3, "source": "x"}]'


@pytest.mark.parametrize("order", [1, -1], ids=["added-first", "added-last"])
def test_an_added_spec_does_not_stop_the_comparison_of_a_changed_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, order: int
) -> None:
    files = ["openapi/added.yaml", "openapi/api.yaml"][::order]
    repo = _repo(tmp_path, {files[order == 1]: _SPEC}, dict.fromkeys(files, _SPEC + "\n"))

    def report(plan: AnalyzerPlan) -> tuple[str, int]:
        return (_REMOVED, 1) if plan.argv[-1].endswith("/api.yaml") else ("[]", 0)

    runs = _stub(monkeypatch, tmp_path, "oasdiff", report)

    result = _scan("oasdiff", repo, files)

    assert [item.path for item in result.findings] == ["openapi/api.yaml"]
    assert (result.skipped, result.could_not_run) == (False, False)
    assert len(runs) == 2, "the added spec is compared with an empty one"


def test_an_added_proto_file_is_still_linted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = _CHANGED["buf"]
    repo = _repo(tmp_path, {}, {name: "syntax"})
    row = {"path": name, "start_line": 1, "type": "PACKAGE_DEFINED", "message": "no package"}
    runs = _stub(monkeypatch, tmp_path, "buf", lambda _plan: (json.dumps(row), 100))

    result = _scan("buf", repo, [name])

    assert [argv[1] for argv in runs] == ["lint"]
    assert [item.rule_id for item in result.findings] == ["PACKAGE_DEFINED"]
    assert (result.skipped, result.could_not_run) == (False, False)


# ── a scanner that reports and then fails ────────────────────────────────────


@pytest.mark.parametrize("tool_id", _SUPPLY_CHAIN)
@pytest.mark.parametrize("known", [False, True], ids=["new-advisory", "advisory-on-the-base"])
def test_a_scanner_that_fails_after_reporting_is_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool_id: str, known: bool
) -> None:
    """Its findings are kept, and one the base already has stays silent."""
    base = _BAD if known else _GOOD
    repo = _repo(tmp_path, {"requirements.txt": base}, {"requirements.txt": _BAD + _GOOD})

    def report(plan: AnalyzerPlan) -> tuple[str, int]:
        # Only the head side fails; the base side is told apart by what it holds.
        root = Path(str(plan.cwd))
        on_base = _text(root / "requirements.txt") == base
        return _report(tool_id, root, plan.argv), 0 if on_base else 127

    _stub(monkeypatch, tmp_path, tool_id, report)

    result = _scan(tool_id, repo, ["requirements.txt"])

    assert [item.path for item in result.findings] == ([] if known else ["requirements.txt"])
    assert result.could_not_run is True
    assert "exited 127" in _why(result)


@pytest.mark.parametrize("tool_id", ["oasdiff", "buf"])
def test_deleted_contract_does_not_run_a_scanner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool_id: str
) -> None:
    name = _CHANGED[tool_id]
    repo = _repo(tmp_path, {name: _SPEC}, {"README": "changed"})
    (repo / name).unlink()
    runs = _stub(monkeypatch, tmp_path, tool_id)
    result = _scan(tool_id, repo, [name])
    assert not runs
    assert result.skipped
    assert not result.could_not_run


@pytest.mark.parametrize("added", [True, False])
@pytest.mark.parametrize("link_parent", [True, False])
def test_contract_scratch_refuses_redirected_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, added: bool, link_parent: bool
) -> None:
    name = _CHANGED["oasdiff"]
    repo = _repo(tmp_path, {} if added else {name: _SPEC}, {name: _SPEC + "\n"})
    rel = "empty/openapi.json" if added else f"base/main/{name}"
    path = repo / ".mergecraft/analyzer-scratch" / rel
    victim = repo / "protected" / path.name
    victim.parent.mkdir()
    victim.write_text("unchanged", encoding="utf-8")
    link = path.parent if link_parent else path
    link.parent.mkdir(parents=True)
    link.symlink_to(victim.parent if link_parent else victim)
    runs = _stub(monkeypatch, tmp_path, "oasdiff")
    result = _scan("oasdiff", repo, [name])
    assert victim.read_text(encoding="utf-8") == "unchanged"
    assert result.could_not_run
    assert not runs
