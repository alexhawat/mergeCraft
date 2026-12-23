"""Review-input flag conflict policy for the CLI."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

_FLAG_CONFLICTS: tuple[tuple[str, str], ...] = (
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
) -> None:
    """Refuse flag pairs that select two different review inputs."""
    active = {
        "--diff": diff is not None,
        "--repo": repo is not None,
        "--range": commit_range is not None,
        "--base": base is not None,
        "--head": head is not None,
        "--staged": staged,
        "--unstaged": unstaged,
    }
    for first, second in _FLAG_CONFLICTS:
        if active[first] and active[second]:
            msg = f"{first} and {second} cannot be used together"
            raise ValueError(msg)


__all__ = ["validate_review_flag_conflicts"]
