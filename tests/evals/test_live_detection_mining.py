"""Mining classification for live detection cases."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mergecraft.evals.live_detection import mining
from mergecraft.evals.live_detection.mining import (
    PrSnapshot,
    classify_pr,
    commit_timestamp,
    line_ranges_touched_by_commit,
    list_merged_prs_from_git,
    paths_changed_in_commit,
    ranges_overlap,
)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "test")
    return repo


def test_ranges_overlap() -> None:
    assert ranges_overlap((1, 5), (5, 10))
    assert not ranges_overlap((1, 4), (6, 10))


def test_bug_case_when_fix_touches_pr_lines(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    bug = repo / "pkg.py"
    bug.write_text("ok\n", encoding="utf-8")
    _git(repo, "add", "pkg.py")
    _git(repo, "commit", "-m", "base")
    bug.write_text("broken\n", encoding="utf-8")
    _git(repo, "add", "pkg.py")
    _git(repo, "commit", "-m", "Merge pull request #42 from feature/bug")
    merge_sha = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        text=True,
    ).strip()
    merged_at = datetime.now(UTC) - timedelta(days=1)
    bug.write_text("ok\n", encoding="utf-8")
    _git(repo, "add", "pkg.py")
    _git(repo, "commit", "-m", "Revert #42 bad line")
    fix_sha = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        text=True,
    ).strip()
    pr = PrSnapshot(
        repo="test/repo",
        number=42,
        merge_sha=merge_sha,
        merged_at=merged_at,
        title="Merge pull request #42",
        changed_paths=("pkg.py",),
    )
    case = classify_pr(repo, pr, window_days=30)
    assert case is not None
    assert case.kind == "bug"
    assert case.fix_or_revert_sha == fix_sha
    assert case.locations[0].path == "pkg.py"
    pr_ranges = line_ranges_touched_by_commit(repo, merge_sha, "pkg.py")
    assert pr_ranges


def test_clean_case_without_followup(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    src = repo / "clean.py"
    src.write_text("a\n", encoding="utf-8")
    _git(repo, "add", "clean.py")
    _git(repo, "commit", "-m", "base")
    src.write_text("b\n", encoding="utf-8")
    _git(repo, "add", "clean.py")
    _git(repo, "commit", "-m", "Merge pull request #99 from feature/clean")
    merge_sha = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        text=True,
    ).strip()
    pr = PrSnapshot(
        repo="test/repo",
        number=99,
        merge_sha=merge_sha,
        merged_at=datetime.now(UTC) - timedelta(days=2),
        title="Merge pull request #99",
        changed_paths=("clean.py",),
    )
    case = classify_pr(repo, pr, window_days=30)
    assert case is not None
    assert case.kind == "clean"
    assert case.fix_or_revert_sha is None


def _head_sha(repo: Path) -> str:
    return subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        text=True,
    ).strip()


def test_fix_beyond_twentieth_path_is_found(tmp_path: Path) -> None:
    """Regression: a fix touching a path beyond index 20 must still classify the PR."""
    repo = _init_repo(tmp_path)
    paths = [f"pkg/file_{index:02d}.py" for index in range(25)]
    (repo / "pkg").mkdir()
    for rel in paths:
        (repo / rel).write_text("ok\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    for rel in paths:
        (repo / rel).write_text("changed\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "Merge pull request #77 from feature/big")
    merge_sha = _head_sha(repo)
    # The repair only touches the 25th path and never mentions the PR in its
    # subject, so only a full changed-paths walk can discover it.
    (repo / paths[-1]).write_text("fixed\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "repair the late file")
    fix_sha = _head_sha(repo)
    pr = PrSnapshot(
        repo="test/repo",
        number=77,
        merge_sha=merge_sha,
        merged_at=datetime.now(UTC) - timedelta(days=1),
        title="Merge pull request #77",
        changed_paths=tuple(paths),
    )
    case = classify_pr(repo, pr, window_days=30)
    assert case is not None
    assert case.kind == "bug"
    assert case.fix_or_revert_sha == fix_sha
    assert case.locations[0].path == paths[-1]


def test_paths_changed_in_merge_commit_uses_pr_side(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    base = repo / "base.py"
    base.write_text("base\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    _git(repo, "checkout", "-b", "feature")
    (repo / "feature.py").write_text("feat\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feature work")
    _git(repo, "checkout", "-")
    _git(repo, "merge", "--no-ff", "-m", "Merge pull request #9 from feature", "feature")
    merge_sha = _head_sha(repo)
    assert paths_changed_in_commit(repo, merge_sha) == ("feature.py",)
    stamp = commit_timestamp(repo, merge_sha)
    assert stamp.tzinfo is not None


def test_clean_classification_skipped_when_path_touched_later(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    src = repo / "clean.py"
    src.write_text("a\n", encoding="utf-8")
    _git(repo, "add", "clean.py")
    _git(repo, "commit", "-m", "base")
    src.write_text("b\n", encoding="utf-8")
    _git(repo, "add", "clean.py")
    _git(repo, "commit", "-m", "Merge pull request #55 from feature/maybe")
    merge_sha = _head_sha(repo)
    # A later commit appends to the same file without overlapping the PR lines:
    # not a fix, but enough to make the clean label ambiguous.
    src.write_text("b\nc\n", encoding="utf-8")
    _git(repo, "add", "clean.py")
    _git(repo, "commit", "-m", "extend clean module")
    pr = PrSnapshot(
        repo="test/repo",
        number=55,
        merge_sha=merge_sha,
        merged_at=datetime.now(UTC) - timedelta(days=1),
        title="Merge pull request #55",
        changed_paths=("clean.py",),
    )
    assert classify_pr(repo, pr, window_days=30) is None


def test_list_merged_prs_from_git(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    base = repo / "base.py"
    base.write_text("base\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    _git(repo, "checkout", "-b", "feature")
    (repo / "feature.py").write_text("feat\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feature work")
    _git(repo, "checkout", "-")
    _git(repo, "merge", "--no-ff", "-m", "Merge pull request #12 from feature", "feature")
    snapshots = list_merged_prs_from_git(repo, repo="test/repo", limit=5)
    assert len(snapshots) == 1
    assert snapshots[0].number == 12
    assert snapshots[0].changed_paths == ("feature.py",)


def test_list_merged_prs_prefers_github(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    snapshot = PrSnapshot(
        repo="test/repo",
        number=3,
        merge_sha="a" * 40,
        merged_at=datetime.now(UTC),
        title="t",
        changed_paths=("x.py",),
    )
    monkeypatch.setattr(
        mining,
        "list_merged_prs_from_github",
        lambda *, repo, limit: [snapshot],
    )
    monkeypatch.setattr(
        mining,
        "list_merged_prs_from_git",
        lambda *args, **kwargs: pytest.fail("git fallback must not run"),
    )
    assert mining.list_merged_prs(tmp_path, repo="test/repo", limit=1) == [snapshot]


def test_list_merged_prs_falls_back_to_git(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(mining, "list_merged_prs_from_github", lambda *, repo, limit: [])
    repo = _init_repo(tmp_path)
    base = repo / "base.py"
    base.write_text("base\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    _git(repo, "checkout", "-b", "feature")
    (repo / "feature.py").write_text("feat\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feature work")
    _git(repo, "checkout", "-")
    _git(repo, "merge", "--no-ff", "-m", "Merge pull request #21 from feature", "feature")
    snapshots = mining.list_merged_prs(repo, repo="test/repo", limit=5)
    assert [snap.number for snap in snapshots] == [21]
