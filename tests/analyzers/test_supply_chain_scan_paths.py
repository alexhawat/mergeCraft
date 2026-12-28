"""Supply-chain findings keep their manifest path through the production capture path.

The tests call the real ``run_adapter`` for ``osv-scanner`` and ``trivy`` on git
repositories and replace only the process spawn (see
:mod:`tests.analyzers.support_recorded_runs`), so the recorded scanner's report is
redacted before it is parsed, as in a real run. The recorded scanner reports one
advisory per requirement in each file it is handed; the reported findings show
which manifest each advisory was attributed to and what it was compared with.
"""

from __future__ import annotations

import json
import shutil
from typing import TYPE_CHECKING, Any

import pytest

from mergecraft.analyzers import supply_chain
from mergecraft.analyzers.adapters import run_adapter
from mergecraft.analyzers.redact import redact_analyzer_output
from tests.analyzers.support_recorded_runs import (
    DependencyScans,
    advisory_id,
    commit_all,
    git,
    init_repo,
    isolate_git_config,
    pr_event,
    record_runs,
    write_files,
)

if TYPE_CHECKING:
    from pathlib import Path

_MANIFEST = "requirements.txt"
_NESTED = "services/api/requirements.txt"
_ALPHA = "alpha==1.0\n"
_ALPHA_BETA = "alpha==1.0\nbeta==2.0\n"
_TOOLS = ["osv-scanner", "trivy"]


@pytest.fixture(autouse=True)
def _isolated_git_config(monkeypatch: pytest.MonkeyPatch) -> None:
    isolate_git_config(monkeypatch)


@pytest.fixture
def scans(monkeypatch: pytest.MonkeyPatch) -> DependencyScans:
    answers = DependencyScans()
    record_runs(monkeypatch, answers)
    return answers


def _change(
    tmp_path: Path,
    *,
    base: dict[str, str],
    head: dict[str, str],
    removed: tuple[str, ...] = (),
) -> tuple[Path, str]:
    """A checkout at the head of a change on a branch; returns it with the base commit id."""
    repo = tmp_path / "repo"
    base_sha = init_repo(repo, {"app.py": "x = 1\n", **base})
    git(repo, "checkout", "-q", "-b", "change")
    write_files(repo, head)
    for rel in removed:
        (repo / rel).unlink()
    commit_all(repo, "head")
    return repo, base_sha


def _run(tool_id: str, repo: Path, changed: list[str], **kwargs: Any) -> Any:
    kwargs.setdefault("tier", "untrusted")
    kwargs.setdefault("event", {})
    return run_adapter(
        tool_id=tool_id,
        repo_root=repo,
        changed_files=changed,
        event_name="pull_request",
        **kwargs,
    )


def _reported(result: Any) -> list[tuple[str, str, str]]:
    return sorted((item.rule_id, item.path, item.introduced_by_pr) for item in result.findings)


@pytest.mark.parametrize("tool_id", _TOOLS)
@pytest.mark.parametrize("tier", ["untrusted", "trusted"])
def test_changed_manifest_reports_only_advisories_absent_at_base(
    tmp_path: Path, scans: DependencyScans, tool_id: str, tier: str
) -> None:
    repo, base_sha = _change(tmp_path, base={_NESTED: _ALPHA}, head={_NESTED: _ALPHA_BETA})

    result = _run(tool_id, repo, [_NESTED], tier=tier, event=pr_event(base_sha))

    assert _reported(result) == [(advisory_id("beta"), _NESTED, "true")]
    # The base copy is scanned at the head manifest's path.
    assert scans.paths() == [[_NESTED], [_NESTED]]
    assert scans.contents() == [[_ALPHA_BETA], [_ALPHA]]


@pytest.mark.parametrize("tool_id", _TOOLS)
def test_companion_baseline_is_scanned_at_the_manifest_path(
    tmp_path: Path, scans: DependencyScans, tool_id: str
) -> None:
    """Outside a repository a trusted run compares with the companion beside the manifest."""
    tree = tmp_path / "plain-directory"
    write_files(tree, {_MANIFEST: _ALPHA_BETA, "requirements.base.txt": _ALPHA})

    result = _run(tool_id, tree, [_MANIFEST], tier="trusted")

    assert _reported(result) == [(advisory_id("beta"), _MANIFEST, "true")]
    assert scans.paths() == [[_MANIFEST], [_MANIFEST]]


def test_changed_added_and_removed_manifests_in_one_run(
    tmp_path: Path, scans: DependencyScans
) -> None:
    repo, base_sha = _change(
        tmp_path,
        base={_MANIFEST: _ALPHA, "old/requirements.txt": _ALPHA},
        head={_MANIFEST: _ALPHA_BETA, _NESTED: "gamma==3.0\n"},
        removed=("old/requirements.txt",),
    )

    result = _run(
        "osv-scanner",
        repo,
        [_MANIFEST, _NESTED, "old/requirements.txt"],
        event=pr_event(base_sha),
    )

    assert _reported(result) == [
        (advisory_id("beta"), _MANIFEST, "true"),
        (advisory_id("gamma"), _NESTED, "true"),
    ]
    assert (result.skipped, result.could_not_run) == (False, False)


def _path_after_redaction(path: Path) -> str:
    report = json.dumps({"results": [{"source": {"path": str(path)}, "packages": []}]})
    return json.loads(redact_analyzer_output(report, tool_id="osv-scanner"))["results"][0][
        "source"
    ]["path"]


def test_snapshot_paths_survive_output_redaction(tmp_path: Path) -> None:
    """Every snapshot draw yields a manifest path the redactor leaves unchanged."""
    write_files(tmp_path, {_MANIFEST: _ALPHA})

    draws = [
        supply_chain._snapshot_root(tmp_path, [_MANIFEST], tool_id="osv-scanner") for _ in range(25)
    ]
    scanned = [root / files[0] for root, files in draws]
    copied = [path.is_file() for path in scanned]
    altered = [str(path) for path in scanned if _path_after_redaction(path) != str(path)]
    for root, _files in draws:
        shutil.rmtree(root, ignore_errors=True)

    assert copied == [True] * 25
    assert altered == []


def test_snapshot_places_a_base_copy_at_the_head_path(tmp_path: Path) -> None:
    staged = ".mergecraft/analyzer-scratch/base/main/requirements.txt"
    write_files(tmp_path, {staged: _ALPHA})

    root, files = supply_chain._snapshot_root(
        tmp_path, [staged], tool_id="osv-scanner", placed_as={staged: _MANIFEST}
    )
    placed = {path.name: path.read_text(encoding="utf-8") for path in root.iterdir()}
    shutil.rmtree(root, ignore_errors=True)

    assert files == [_MANIFEST]
    assert placed == {_MANIFEST: _ALPHA}
