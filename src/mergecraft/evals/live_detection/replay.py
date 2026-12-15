"""Leakage-safe workspaces for replay at a PR merge commit."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

from mergecraft.utils.git_hardening import git_argv


class LeakageError(RuntimeError):
    """Raised when a replay workspace can reach commits after the merge pin."""


def _git(repo_root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        git_argv(["-C", str(repo_root), *args]),
        capture_output=True,
        text=True,
        check=check,
    )


def commit_reachable(repo_root: Path, sha: str) -> bool:
    proc = _git(repo_root, "cat-file", "-e", f"{sha}^{{commit}}", check=False)
    return proc.returncode == 0


def prepare_replay_workspace(
    *,
    source_repo: Path,
    merge_sha: str,
    forbidden_sha: str | None = None,
) -> Path:
    """Materialise a repo containing only history up to ``merge_sha``.

    Returns a temporary directory the caller must clean up.
    """
    tmp = Path(tempfile.mkdtemp(prefix="mergecraft-ld-replay-"))
    dest = tmp / "repo"
    dest.mkdir()
    source = source_repo.resolve()
    _git(dest, "init")
    _git(dest, "remote", "add", "origin", str(source))
    fetch = _git(
        dest,
        "fetch",
        "--depth=1",
        "--no-tags",
        "origin",
        merge_sha,
        check=False,
    )
    if fetch.returncode != 0:
        shutil.rmtree(tmp, ignore_errors=True)
        msg = f"fetch of merge pin failed: {fetch.stderr.strip()}"
        raise RuntimeError(msg)
    _git(dest, "checkout", "--force", "FETCH_HEAD")
    _git(dest, "remote", "remove", "origin", check=False)
    _git(dest, "gc", "--prune=now", check=False)
    if forbidden_sha:
        assert_leakage_guard(dest, forbidden_sha=forbidden_sha)
    return tmp


def assert_leakage_guard(repo_root: Path, *, forbidden_sha: str) -> None:
    """Fail when ``forbidden_sha`` is reachable from the replay workspace."""
    if commit_reachable(repo_root, forbidden_sha):
        msg = (
            f"leakage guard failed: commit {forbidden_sha} is reachable "
            f"from replay workspace at {repo_root}"
        )
        raise LeakageError(msg)


def cleanup_workspace(tmp: Path) -> None:
    shutil.rmtree(tmp, ignore_errors=True)


__all__ = [
    "LeakageError",
    "assert_leakage_guard",
    "cleanup_workspace",
    "commit_reachable",
    "prepare_replay_workspace",
]
