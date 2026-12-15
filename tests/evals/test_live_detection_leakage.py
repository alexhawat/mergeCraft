"""Leakage guard for replay workspaces."""

from __future__ import annotations

import subprocess
from pathlib import Path

from mergecraft.evals.live_detection.replay import (
    LeakageError,
    assert_leakage_guard,
    cleanup_workspace,
    prepare_replay_workspace,
)


def _git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def _init_repo(tmp_path: Path) -> tuple[Path, str, str]:
    repo = tmp_path / "source"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "t@example.com"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.name", "t"],
        check=True,
        capture_output=True,
    )
    f = repo / "a.txt"
    f.write_text("one\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "a.txt"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "first"], check=True)
    merge_sha = _git(repo, "rev-parse", "HEAD")
    f.write_text("two\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "a.txt"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "fix"], check=True)
    fix_sha = _git(repo, "rev-parse", "HEAD")
    return repo, merge_sha, fix_sha


def test_forbidden_fix_commit_not_reachable(tmp_path: Path) -> None:
    source, merge_sha, fix_sha = _init_repo(tmp_path)
    tmp = prepare_replay_workspace(
        source_repo=source,
        merge_sha=merge_sha,
        forbidden_sha=fix_sha,
    )
    try:
        repo = tmp / "repo"
        assert_leakage_guard(repo, forbidden_sha=fix_sha)
    finally:
        cleanup_workspace(tmp)


def test_assert_leakage_guard_raises_when_forbidden_is_reachable(tmp_path: Path) -> None:
    import pytest

    from mergecraft.evals.live_detection.replay import LeakageError

    source, _merge_sha, fix_sha = _init_repo(tmp_path)

    with pytest.raises(LeakageError):
        assert_leakage_guard(source, forbidden_sha=fix_sha)


def test_fix_commit_not_reachable_from_merge_pin(tmp_path: Path) -> None:
    from mergecraft.evals.live_detection.replay import commit_reachable

    source, merge_sha, fix_sha = _init_repo(tmp_path)
    tmp = prepare_replay_workspace(source_repo=source, merge_sha=merge_sha)
    try:
        repo = tmp / "repo"
        assert not commit_reachable(repo, fix_sha)
    finally:
        cleanup_workspace(tmp)