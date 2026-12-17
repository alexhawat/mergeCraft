"""DG1 baseline suppression — base-vs-head analyzer diffing (G4, D3).

Wave plan: ``.ignorelocal/waves/05-review-depth-governance-wave-plan.md`` (PR DG1).
Implementation: **DG1.2** — wired through ``analyzers/config.py::baseComparison``.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from tests.findings.support import make_finding


def _head_and_base_hit(*, path: str, line: int, message: str) -> tuple[object, object]:
    import mergecraft.analyzers.finding as finding_mod

    shared = {
        "tool": "ruff",
        "rule_id": "F401",
        "category": "Maintainability & Code Quality",
        "severity": "Minor",
        "confidence": "certain",
        "message": message,
        "path": path,
        "start_line": line,
        "end_line": line,
        "source": "analyzer",
    }
    head = finding_mod.make_finding(**shared, introduced_by_pr="unknown")
    base = finding_mod.make_finding(**shared, introduced_by_pr="false")
    return head, base


def test_preexisting_analyzer_hit_is_suppressed() -> None:
    """A hit present on base and head on an untouched line is suppressed (D3)."""
    from mergecraft.analyzers.baseline_suppression import suppress_baseline_findings

    head, base = _head_and_base_hit(
        path="src/fixture_app/handler.py",
        line=12,
        message="Unused import os",
    )
    diff_text = "diff --git a/README.md b/README.md\n"

    result = suppress_baseline_findings(
        head_findings=[head],
        base_findings=[base],
        diff_text=diff_text,
        base_comparison="full",
    )

    assert result.suppressed == [head]
    assert result.reported == []


def test_new_hit_on_an_untouched_file_is_still_reported() -> None:
    """The diff can expose a defect on a file it never touched — still report it."""
    from mergecraft.analyzers.baseline_suppression import suppress_baseline_findings

    novel = make_finding(
        tool="ruff",
        rule_id="E722",
        category="Maintainability & Code Quality",
        severity="Major",
        message="Bare except on helper",
        path="src/fixture_app/eval_sink.py",
        start_line=5,
        end_line=5,
        source="analyzer",
        introduced_by_pr="true",
    )
    diff_text = "diff --git a/README.md b/README.md\n"

    result = suppress_baseline_findings(
        head_findings=[novel],
        base_findings=[],
        diff_text=diff_text,
        base_comparison="full",
    )

    assert novel in result.reported
    assert result.suppressed == []


def test_suppression_is_skipped_when_it_cannot_pay_for_itself() -> None:
    """Tiny diffs skip the expensive base run — default ``baseComparison`` is ``diff``."""
    from mergecraft.analyzers.baseline_suppression import should_run_baseline_suppression

    tiny_diff = "diff --git a/src/a.py b/src/a.py\n@@ -1 +1 @@\n-old\n+new\n"
    import mergecraft.config.settings as settings_mod

    settings = settings_mod.AnalyzersSettings()

    assert settings.base_comparison == "diff"
    assert (
        should_run_baseline_suppression(
            diff_text=tiny_diff, base_comparison=settings.base_comparison
        )
        is False
    )


def test_suppression_decision_is_auditable() -> None:
    """Every suppression carries an audit trail (convention 7)."""
    from mergecraft.analyzers.baseline_suppression import suppress_baseline_findings

    head, base = _head_and_base_hit(
        path="src/fixture_app/handler.py",
        line=12,
        message="Unused import os",
    )

    result = suppress_baseline_findings(
        head_findings=[head],
        base_findings=[base],
        diff_text="diff --git a/README.md b/README.md\n",
        base_comparison="full",
    )

    assert result.audit_trail
    entry = result.audit_trail[0]
    assert entry.fingerprint == head.fingerprint
    assert entry.decision == "suppressed"
    assert entry.reason


def test_base_collection_failure_is_distinct_from_clean_zero_hits() -> None:
    """An empty base run after failure must not be treated like a clean zero-hit run."""
    from mergecraft.analyzers.baseline_suppression import BaseCollectionResult

    failed = BaseCollectionResult(findings=[], collected=False)
    clean = BaseCollectionResult(findings=[], collected=True)

    assert failed.collected is False
    assert clean.collected is True


def test_base_collection_all_skipped_is_not_collected(monkeypatch, tmp_path: Path) -> None:
    """When every base adapter skips, collection must fail closed (collected=False)."""
    from mergecraft.analyzers import adapters, baseline_suppression, contracts

    worktree = tmp_path / "base-worktree"
    worktree.mkdir()

    monkeypatch.setattr(
        contracts,
        "resolve_analyzer_base_ref",
        lambda *_args, **_kwargs: "base-sha",
    )
    monkeypatch.setattr(
        baseline_suppression,
        "_checkout_base_worktree",
        lambda *_args, **_kwargs: worktree,
    )
    monkeypatch.setattr(
        baseline_suppression, "_remove_base_worktree", lambda *_args, **_kwargs: None
    )

    manifests = [SimpleNamespace(id="ruff"), SimpleNamespace(id="mypy")]

    def _all_skipped(**_kwargs: object) -> adapters.AdapterRunResult:
        return adapters.AdapterRunResult(findings=[], skipped=True, skip_reason="unavailable")

    monkeypatch.setattr(adapters, "run_adapter", _all_skipped)

    result = baseline_suppression.collect_base_analyzer_findings(
        repo_root=tmp_path,
        manifests=manifests,
        changed_files=["src/a.py"],
        head_findings=[],
        tier="trusted",
    )

    assert result.findings == []
    assert result.collected is False


def test_base_collection_fault_isolation_continues_on_adapter_error(
    monkeypatch,
    tmp_path: Path,
) -> None:
    """One failing base adapter must not abort collection for the rest."""
    from mergecraft.analyzers import adapters, baseline_suppression, contracts

    worktree = tmp_path / "base-worktree"
    worktree.mkdir()

    monkeypatch.setattr(
        contracts,
        "resolve_analyzer_base_ref",
        lambda *_args, **_kwargs: "base-sha",
    )
    monkeypatch.setattr(
        baseline_suppression,
        "_checkout_base_worktree",
        lambda *_args, **_kwargs: worktree,
    )
    monkeypatch.setattr(
        baseline_suppression, "_remove_base_worktree", lambda *_args, **_kwargs: None
    )

    manifests = [SimpleNamespace(id="ruff"), SimpleNamespace(id="mypy")]

    base_hit = make_finding(
        tool="mypy",
        rule_id="error",
        category="Functional Correctness",
        severity="Major",
        message="Type error",
        path="src/a.py",
        start_line=1,
        end_line=1,
        source="analyzer",
    )
    calls: list[str] = []

    def _run_adapter(*, tool_id: str, **_kwargs: object) -> adapters.AdapterRunResult:
        calls.append(tool_id)
        if tool_id == "ruff":
            raise OSError("ruff binary missing")
        return adapters.AdapterRunResult(findings=[base_hit], skipped=False)

    monkeypatch.setattr(adapters, "run_adapter", _run_adapter)

    result = baseline_suppression.collect_base_analyzer_findings(
        repo_root=tmp_path,
        manifests=manifests,
        changed_files=["src/a.py"],
        head_findings=[],
        tier="trusted",
    )

    assert calls == ["ruff", "mypy"]
    assert result.collected is True
    assert result.succeeded_manifest_ids == frozenset({"mypy"})
    assert result.findings == [base_hit]


def test_apply_baseline_suppression_skips_diff_when_all_adapters_skipped(
    monkeypatch,
) -> None:
    """All-skipped base collection must not mark findings pre-existing via empty base diff."""
    from mergecraft.analyzers import baseline_suppression, pipeline

    head, _base = _head_and_base_hit(
        path="src/fixture_app/handler.py",
        line=12,
        message="Unused import os",
    )

    monkeypatch.setattr(
        baseline_suppression,
        "collect_base_analyzer_findings",
        lambda **_kwargs: baseline_suppression.BaseCollectionResult(
            findings=[],
            collected=False,
        ),
    )

    large_diff = "\n".join(
        [
            "diff --git a/src/a.py b/src/a.py",
            "@@ -1,20 +1,20 @@",
            *(f"+line {index}" for index in range(20)),
        ]
    )

    result = pipeline._apply_baseline_suppression(
        [head],
        repo_root=Path("/tmp/unused"),
        manifests=[],
        changed_files=["src/a.py"],
        diff_text=large_diff,
        base_comparison="full",
        tier="trusted",
        base_ref=None,
        offline=False,
        allow_repo_binaries=True,
        base_run_performed=False,
    )

    assert result == [head]
    assert head.introduced_by_pr == "unknown"


def test_partial_base_coverage_does_not_mark_introduced_by_pr(
    monkeypatch,
) -> None:
    """Partial base runs must not falsely mark findings via incomplete base diff."""
    from mergecraft.analyzers import baseline_suppression, pipeline

    head, base = _head_and_base_hit(
        path="src/fixture_app/handler.py",
        line=12,
        message="Unused import os",
    )

    monkeypatch.setattr(
        baseline_suppression,
        "collect_base_analyzer_findings",
        lambda **_kwargs: baseline_suppression.BaseCollectionResult(
            findings=[base],
            collected=True,
            succeeded_manifest_ids=frozenset({"mypy"}),
        ),
    )

    large_diff = "\n".join(
        [
            "diff --git a/src/a.py b/src/a.py",
            "@@ -1,20 +1,20 @@",
            *(f"+line {index}" for index in range(20)),
        ]
    )

    result = pipeline._apply_baseline_suppression(
        [head],
        repo_root=Path("/tmp/unused"),
        manifests=[],
        changed_files=["src/a.py"],
        diff_text=large_diff,
        base_comparison="full",
        tier="trusted",
        base_ref=None,
        offline=False,
        allow_repo_binaries=True,
        base_run_performed=False,
        head_succeeded_manifest_ids=frozenset({"ruff", "mypy"}),
    )

    assert result == [head]
    assert head.introduced_by_pr == "unknown"


def test_a_diff_only_analyzer_does_not_switch_baseline_suppression_off(monkeypatch) -> None:
    """``self-silencing`` reads the diff and never runs at base; it is not owed there."""
    from mergecraft.analyzers import baseline_suppression, pipeline

    head, base = _head_and_base_hit(
        path="src/fixture_app/handler.py",
        line=12,
        message="Unused import os",
    )
    monkeypatch.setattr(
        baseline_suppression,
        "collect_base_analyzer_findings",
        lambda **_kwargs: baseline_suppression.BaseCollectionResult(
            findings=[base],
            collected=True,
            succeeded_manifest_ids=frozenset({"ruff"}),
        ),
    )
    large_diff = "\n".join(
        [
            "diff --git a/src/a.py b/src/a.py",
            "@@ -1,20 +1,20 @@",
            *(f"+line {index}" for index in range(20)),
        ]
    )

    result = pipeline._apply_baseline_suppression(
        [head],
        repo_root=Path("/tmp/unused"),
        manifests=[],
        changed_files=["src/a.py"],
        diff_text=large_diff,
        base_comparison="full",
        tier="trusted",
        base_ref=None,
        offline=False,
        allow_repo_binaries=True,
        base_run_performed=False,
        head_succeeded_manifest_ids=frozenset({"ruff", "self-silencing"}),
    )

    assert result == []


def test_base_collection_never_runs_a_diff_only_analyzer(monkeypatch, tmp_path: Path) -> None:
    from mergecraft.analyzers import adapters, baseline_suppression, contracts

    ran: list[str] = []

    def _run_adapter(**kwargs):
        ran.append(kwargs["tool_id"])
        return SimpleNamespace(skipped=False, findings=[])

    monkeypatch.setattr(contracts, "resolve_analyzer_base_ref", lambda *_a, **_kw: "base-sha")
    monkeypatch.setattr(baseline_suppression, "_checkout_base_worktree", lambda *_a: tmp_path)
    monkeypatch.setattr(baseline_suppression, "_hand_worktree_to_drop_target", lambda *_a: None)
    monkeypatch.setattr(baseline_suppression, "_remove_base_worktree", lambda *_a: None)
    monkeypatch.setattr(adapters, "run_adapter", _run_adapter)

    result = baseline_suppression.collect_base_analyzer_findings(
        repo_root=tmp_path,
        manifests=[SimpleNamespace(id="ruff"), SimpleNamespace(id="self-silencing")],
        changed_files=["src/a.py"],
        head_findings=[],
    )

    assert ran == ["ruff"]
    assert result.succeeded_manifest_ids == frozenset({"ruff"})


def test_base_worktree_checkout_timeout_is_a_failure_and_cleans_up(
    monkeypatch, tmp_path: Path
) -> None:
    import subprocess

    from mergecraft.analyzers import baseline_suppression as bs

    created: list[Path] = []
    real_mkdtemp = bs.tempfile.mkdtemp

    def _mkdtemp(prefix: str = "") -> str:
        path = real_mkdtemp(dir=tmp_path, prefix=prefix)
        created.append(Path(path))
        return path

    seen: list[object] = []

    def _hung(argv: list[str], **kwargs: object) -> object:
        seen.append(kwargs.get("timeout"))
        Path(created[-1], "partial").write_text("x", encoding="utf-8")
        raise subprocess.TimeoutExpired(cmd=argv, timeout=120)

    monkeypatch.setattr(bs.tempfile, "mkdtemp", _mkdtemp)
    monkeypatch.setattr(bs.subprocess, "run", _hung)

    assert bs._checkout_base_worktree(tmp_path, "origin/main") is None
    assert seen == [bs._GIT_WORKTREE_TIMEOUT_S]
    assert not created[0].exists(), "a timed-out checkout must not leave its temp tree behind"


def test_base_worktree_failed_checkout_removes_non_empty_temp_tree(
    monkeypatch, tmp_path: Path
) -> None:
    import subprocess

    from mergecraft.analyzers import baseline_suppression as bs

    created: list[Path] = []
    real_mkdtemp = bs.tempfile.mkdtemp

    def _mkdtemp(prefix: str = "") -> str:
        path = real_mkdtemp(dir=tmp_path, prefix=prefix)
        created.append(Path(path))
        return path

    def _failed(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        Path(created[-1], "partial").write_text("x", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 128, stdout="", stderr="fatal: boom")

    monkeypatch.setattr(bs.tempfile, "mkdtemp", _mkdtemp)
    monkeypatch.setattr(bs.subprocess, "run", _failed)

    assert bs._checkout_base_worktree(tmp_path, "origin/main") is None
    assert not created[0].exists()


def test_base_worktree_removal_timeout_still_cleans_the_tree(monkeypatch, tmp_path: Path) -> None:
    import subprocess

    from mergecraft.analyzers import baseline_suppression as bs

    worktree = tmp_path / "mergecraft-base-x"
    worktree.mkdir()
    (worktree / "file").write_text("x", encoding="utf-8")

    def _hung(argv: list[str], **kwargs: object) -> None:
        assert kwargs.get("timeout") == bs._GIT_WORKTREE_TIMEOUT_S
        raise subprocess.TimeoutExpired(cmd=argv, timeout=120)

    monkeypatch.setattr(bs.subprocess, "run", _hung)

    bs._remove_base_worktree(tmp_path, worktree)
    assert not worktree.exists()


def test_base_worktree_checkout_never_runs_attribute_filter(tmp_path: Path, monkeypatch) -> None:
    """A filter selected by base ``.gitattributes`` never runs for the base worktree."""
    import subprocess

    from mergecraft.analyzers import baseline_suppression as bs

    repo = tmp_path / "repo"
    repo.mkdir()

    def _git(*args: str) -> str:
        return subprocess.run(
            [
                "git",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "user.name=Test",
                *args,
            ],
            cwd=repo,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    _git("init", "-q", "-b", "main")
    (repo / ".gitattributes").write_text("*.py filter=f\n", encoding="utf-8")
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    _git("add", ".")
    _git("commit", "-q", "-m", "base with filter attributes")
    base = _git("rev-parse", "HEAD")
    (repo / ".gitattributes").unlink()
    _git("add", "-A")
    _git("commit", "-q", "-m", "head without attributes")

    marker = tmp_path / "filter-ran"
    script = tmp_path / "filter.sh"
    script.write_text(f"#!/bin/sh\necho ran >> {marker}\ncat\n", encoding="utf-8")
    script.chmod(0o700)
    _git("config", "filter.f.clean", str(script))
    _git("config", "filter.f.smudge", str(script))

    worktree = bs._checkout_base_worktree(repo, base, local_review=True)
    try:
        assert worktree is not None
        assert (worktree / "a.py").read_text(encoding="utf-8") == "x = 1\n"
        assert not marker.exists(), "base worktree checkout ran the configured git filter"
    finally:
        if worktree is not None:
            bs._remove_base_worktree(repo, worktree)
