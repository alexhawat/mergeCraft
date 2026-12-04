"""Find the local clones of GitHub repositories (spec §8; D6, D18).

The scan runs once at start. ``--cwd`` is examined too, so the checkout the
editor is opened in counts as a clone; each direct child of a ``--repos-dir``
is a candidate. A candidate is only read through its stored ``origin`` URL
(never through ``git remote get-url``, which applies ``insteadOf`` rewrites),
and a child that is a symlink is skipped.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from mergecraft.friend.workspaces import Workspace
from mergecraft.utils.git_hardening import read_remote_origin_url

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

#: Directories the scan examines at most (D6).
MAX_CLONES = 500

_GITHUB_ORIGIN = re.compile(r"github\.com(?::\d+)?[:/]+([^/]+)/(.+?)(?:\.git)?(?:/)?$")


def parse_origin_slug(url: str) -> tuple[str, str] | None:
    """Return ``(owner, name)`` for a GitHub ``origin`` URL, else ``None``."""
    match = _GITHUB_ORIGIN.search(url.strip())
    if match is None:
        return None
    owner, name = match.group(1), match.group(2)
    if not owner or not name:
        return None
    return owner, name


def scan_clones(
    cwd: Path,
    repos_dirs: Sequence[Path],
    *,
    limit: int = MAX_CLONES,
) -> list[Workspace]:
    """Return one local workspace per clone found, up to *limit* directories."""
    candidates: list[Path] = [cwd]
    for directory in repos_dirs:
        if not directory.is_dir():
            continue
        candidates.extend(sorted(directory.iterdir()))

    workspaces: list[Workspace] = []
    examined = 0
    for candidate in candidates:
        if examined >= limit:
            break
        if not candidate.is_dir():
            continue
        examined += 1
        if candidate.is_symlink() or not (candidate / ".git").exists():
            continue
        try:
            url = read_remote_origin_url(str(candidate))
        except (RuntimeError, OSError):
            continue
        slug = parse_origin_slug(url)
        if slug is None:
            continue
        workspaces.append(
            Workspace(
                id=f"clone-{len(workspaces)}",
                kind="local",
                root=candidate.resolve(),
                repo=f"{slug[0]}/{slug[1]}",
                label=candidate.name,
                writable=True,
            )
        )
    return workspaces


__all__ = ["MAX_CLONES", "parse_origin_slug", "scan_clones"]
