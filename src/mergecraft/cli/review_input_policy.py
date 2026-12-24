"""Review-input flag conflict policy for the CLI."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

_FLAG_CONFLICTS: tuple[tuple[str, str], ...] = (
    ("--base", "--staged"),
    ("--base", "--unstaged"),
    ("--head", "--staged"),
    ("--head", "--unstaged"),
    ("--diff", "--token"),
    ("--range", "--staged"),
    ("--range", "--unstaged"),
    ("--range", "--base"),
    ("--range", "--head"),
    ("--diff", "--range"),
    ("--diff", "--staged"),
    ("--diff", "--unstaged"),
    ("--diff", "--base"),
    ("--diff", "--head"),
    ("--diff", "--repo"),
)


def validate_review_flag_conflicts(
    *,
    diff: Path | None,
    repo: str | None,
    base: str | None,
    head: str | None,
    commit_range: str | None,
    staged: bool,
    unstaged: bool,
    explicit_cwd: bool = False,
    token: str | None = None,
) -> None:
    """Refuse flag pairs that select two different review inputs."""
    from mergecraft.utils.source_resolve import is_remote_source

    active = {
        "--token": token is not None,
        "--cwd": explicit_cwd,
        "--diff": diff is not None,
        "--repo": repo is not None,
        "--range": commit_range is not None,
        "--base": base is not None,
        "--head": head is not None,
        "--staged": staged,
        "--unstaged": unstaged,
    }
    conflicts = _FLAG_CONFLICTS
    if repo is not None:
        conflicts += (
            (("--repo", "--staged"), ("--repo", "--unstaged"))
            if is_remote_source(repo)
            else (("--repo", "--cwd"),)
        )
    for first, second in conflicts:
        if active[first] and active[second]:
            msg = f"{first} and {second} cannot be used together"
            raise ValueError(msg)


__all__ = ["validate_review_flag_conflicts"]
