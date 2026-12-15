"""Mining classification for live detection cases."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

from mergecraft.evals.live_detection.mining import (
    PrSnapshot,
    classify_pr,
    line_ranges_touched_by_commit,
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
