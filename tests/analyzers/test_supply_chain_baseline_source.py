"""Which copy of a dependency manifest is the baseline of a supply-chain scan.

The tests call the real ``run_adapter`` for ``osv-scanner`` and ``trivy`` on a git
repository with a base and a head commit. The recorded scanner
(:class:`tests.analyzers.support_recorded_runs.DependencyScans`) keeps the text of
every file it was handed, which shows what each side of the comparison read.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

import pytest

from mergecraft.analyzers.adapters import run_adapter
from mergecraft.analyzers.baseline_suppression import collect_base_analyzer_findings
from mergecraft.analyzers.contracts import resolve_analyzer_base_ref
from mergecraft.analyzers.registry import get_manifest
from tests.analyzers.support_recorded_runs import (
    DependencyScans,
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
_COMPANION = "requirements.base.txt"
_BASE_TEXT = "alpha==1.0\n"
_HEAD_TEXT = "alpha==1.0\nbeta==2.0\n"
_COMPANION_TEXT = "alpha==1.0\nbeta==2.0\ngamma==3.0\n"


@pytest.fixture(autouse=True)
def _isolated_git_config(monkeypatch: pytest.MonkeyPatch) -> None:
    isolate_git_config(monkeypatch)


@pytest.fixture
def scans(monkeypatch: pytest.MonkeyPatch) -> DependencyScans:
    answers = DependencyScans()
    record_runs(monkeypatch, answers)
    return answers


def _change_with_companion(tmp_path: Path) -> tuple[Path, str]:
    """A change to ``requirements.txt`` on a branch, with a companion file in the head."""
    repo = tmp_path / "repo"
    base_sha = init_repo(repo, {_MANIFEST: _BASE_TEXT, "app.py": "x = 1\n"})
    git(repo, "checkout", "-q", "-b", "change")
    write_files(repo, {_MANIFEST: _HEAD_TEXT, _COMPANION: _COMPANION_TEXT})
    commit_all(repo, "head")
    return repo, base_sha


def _run(tool_id: str, repo: Path, *, tier: str, **kwargs: Any) -> Any:
    kwargs.setdefault("event", {})
    return run_adapter(
        tool_id=tool_id,
        repo_root=repo,
        changed_files=[_MANIFEST],
        tier=tier,  # type: ignore[arg-type]
        event_name="pull_request",
        **kwargs,
    )


@pytest.mark.parametrize("tool_id", ["osv-scanner", "trivy"])
def test_untrusted_baseline_is_the_base_revision_copy(
    tmp_path: Path, scans: DependencyScans, tool_id: str
) -> None:
    repo, base_sha = _change_with_companion(tmp_path)

    _run(tool_id, repo, tier="untrusted", event=pr_event(base_sha))

    assert scans.contents() == [[_HEAD_TEXT], [_BASE_TEXT]]


@pytest.mark.parametrize("tool_id", ["osv-scanner", "trivy"])
def test_untrusted_baseline_without_an_event_is_the_merge_base_copy(
    tmp_path: Path, scans: DependencyScans, tool_id: str
) -> None:
    repo, _base_sha = _change_with_companion(tmp_path)

    _run(tool_id, repo, tier="untrusted")

    assert scans.contents() == [[_HEAD_TEXT], [_BASE_TEXT]]


@pytest.mark.parametrize("tool_id", ["osv-scanner", "trivy"])
def test_trusted_baseline_keeps_the_companion_file(
    tmp_path: Path, scans: DependencyScans, tool_id: str
) -> None:
    repo, base_sha = _change_with_companion(tmp_path)

    _run(tool_id, repo, tier="trusted", event=pr_event(base_sha))

    assert scans.contents() == [[_HEAD_TEXT], [_COMPANION_TEXT]]


def test_untrusted_scan_never_reads_a_companion_named_as_the_base(
    tmp_path: Path, scans: DependencyScans
) -> None:
    repo, _base_sha = _change_with_companion(tmp_path)

    _run("osv-scanner", repo, tier="untrusted", base_ref="fixture-base")

    assert [_COMPANION_TEXT] not in scans.contents()


def test_base_ref_resolution_uses_companion_files_on_the_trusted_tier_only(
    tmp_path: Path,
) -> None:
    repo, base_sha = _change_with_companion(tmp_path)

    cases: list[tuple[Literal["trusted", "untrusted"], dict[str, Any]]] = [
        ("trusted", pr_event(base_sha)),
        ("untrusted", pr_event(base_sha)),
        ("untrusted", {}),
    ]
    resolved = [
        resolve_analyzer_base_ref(
            repo, base_ref=None, changed_files=[_MANIFEST], tier=tier, event=event
        )
        for tier, event in cases
    ]

    assert resolved == ["fixture-base", base_sha, "main"]


def test_an_explicit_base_ref_is_returned_unchanged(tmp_path: Path) -> None:
    repo, base_sha = _change_with_companion(tmp_path)

    resolved = resolve_analyzer_base_ref(
        repo, base_ref="main", changed_files=[_MANIFEST], tier="untrusted", event=pr_event(base_sha)
    )

    assert resolved == "main"


def test_untrusted_base_collection_runs_at_the_base_revision(tmp_path: Path) -> None:
    """With a companion file in the tree, the base run still uses a real revision."""
    repo, _base_sha = _change_with_companion(tmp_path)

    collection = collect_base_analyzer_findings(
        repo_root=repo,
        manifests=[get_manifest("antislop")],
        changed_files=[_MANIFEST, "app.py"],
        head_findings=[],
        tier="untrusted",
    )

    assert collection.succeeded_manifest_ids == frozenset({"antislop"})
