"""On the untrusted tier the comparison base is the pull request's base commit.

The tests call the real ``run_adapter`` for ``osv-scanner`` and ``trivy`` on a git
repository whose detected base (``main``) and pull-request base (a ``release``
commit named by the event) hold different versions of the manifest. The recorded
scanner (:class:`tests.analyzers.support_recorded_runs.DependencyScans`) keeps the
text of every file it was handed, which shows which revision the base side read.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

import pytest

from mergecraft.analyzers.adapters import run_adapter
from mergecraft.analyzers.contracts import resolve_analyzer_base_ref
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
_MAIN_TEXT = "alpha==1.0\n"
_RELEASE_TEXT = "alpha==1.0\nbeta==2.0\n"
_HEAD_TEXT = "alpha==1.0\nbeta==2.0\ngamma==3.0\n"
_UNKNOWN_COMMIT = "0" * 40


@pytest.fixture(autouse=True)
def _isolated_git_config(monkeypatch: pytest.MonkeyPatch) -> None:
    isolate_git_config(monkeypatch)


@pytest.fixture
def scans(monkeypatch: pytest.MonkeyPatch) -> DependencyScans:
    answers = DependencyScans()
    record_runs(monkeypatch, answers)
    return answers


def _change_against_release(tmp_path: Path) -> tuple[Path, str]:
    """A change proposed against ``release``; returns the checkout and that base commit."""
    repo = tmp_path / "repo"
    init_repo(repo, {_MANIFEST: _MAIN_TEXT})
    git(repo, "checkout", "-q", "-b", "release")
    write_files(repo, {_MANIFEST: _RELEASE_TEXT})
    release_sha = commit_all(repo, "release")
    git(repo, "checkout", "-q", "-b", "change")
    write_files(repo, {_MANIFEST: _HEAD_TEXT})
    commit_all(repo, "head")
    return repo, release_sha


def _run(tool_id: str, repo: Path, *, tier: Literal["trusted", "untrusted"], **kwargs: Any) -> Any:
    kwargs.setdefault("event", {})
    return run_adapter(
        tool_id=tool_id,
        repo_root=repo,
        changed_files=[_MANIFEST],
        tier=tier,
        event_name="pull_request",
        **kwargs,
    )


@pytest.mark.parametrize("tool_id", ["osv-scanner", "trivy"])
def test_untrusted_baseline_is_the_event_base_copy(
    tmp_path: Path, scans: DependencyScans, tool_id: str
) -> None:
    repo, release_sha = _change_against_release(tmp_path)

    result = _run(tool_id, repo, tier="untrusted", event=pr_event(release_sha))

    assert scans.contents() == [[_HEAD_TEXT], [_RELEASE_TEXT]]
    assert [item.rule_id for item in result.findings] == [advisory_id("gamma")]


def test_untrusted_baseline_without_an_event_base_is_the_detected_base_copy(
    tmp_path: Path, scans: DependencyScans
) -> None:
    repo, _release_sha = _change_against_release(tmp_path)

    _run("osv-scanner", repo, tier="untrusted")

    assert scans.contents() == [[_HEAD_TEXT], [_MAIN_TEXT]]


def test_trusted_baseline_is_the_detected_base_copy(tmp_path: Path, scans: DependencyScans) -> None:
    repo, release_sha = _change_against_release(tmp_path)

    _run("osv-scanner", repo, tier="trusted", event=pr_event(release_sha))

    assert scans.contents() == [[_HEAD_TEXT], [_MAIN_TEXT]]


def test_untrusted_base_ref_resolution_prefers_a_readable_event_base(tmp_path: Path) -> None:
    repo, release_sha = _change_against_release(tmp_path)
    cases: list[tuple[Literal["trusted", "untrusted"], dict[str, Any]]] = [
        ("untrusted", pr_event(release_sha)),
        ("untrusted", pr_event(_UNKNOWN_COMMIT)),
        ("untrusted", {}),
        ("trusted", pr_event(release_sha)),
    ]

    resolved = [
        resolve_analyzer_base_ref(
            repo, base_ref=None, changed_files=[_MANIFEST], tier=tier, event=event
        )
        for tier, event in cases
    ]

    assert resolved == [release_sha, "main", "main", "main"]


def test_an_explicit_base_ref_is_returned_unchanged(tmp_path: Path) -> None:
    repo, release_sha = _change_against_release(tmp_path)

    resolved = resolve_analyzer_base_ref(
        repo,
        base_ref="main",
        changed_files=[_MANIFEST],
        tier="untrusted",
        event=pr_event(release_sha),
    )

    assert resolved == "main"
