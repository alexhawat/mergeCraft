"""Verify text in memory. Only the proven line numbers belong in the trajectory."""

from __future__ import annotations

import re
import subprocess
from typing import TYPE_CHECKING

from mergecraft.utils.git_hardening import hardened_git_command
from mergecraft.utils.workspace import registered_safe_directories

if TYPE_CHECKING:
    from collections.abc import Sequence

    from mergecraft.mcp.tool_state import ToolState


# Claude Code and OpenCode's pinned streams contain no complete long-line
# example. A number or a header alone cannot distinguish a shortened line.
def numbered_lines(content: object, *, start: int, opencode: bool = False) -> list[str]:
    """Decode consecutive numbered rows, preserving every character after the label."""
    if isinstance(content, list) and len(content) == 1:
        block = content[0]
        if isinstance(block, dict) and block.get("type") == "text":
            content = block.get("text")
    if not isinstance(content, str):
        return []
    lines = content.split("\n")
    if opencode and lines[0].startswith("Read file "):
        lines = lines[1:]
    result = []
    for number, line in enumerate(lines, start):
        match = re.match(
            r"^ *([1-9][0-9]{0,9})(?:: )" if opencode else r"^ *([1-9][0-9]{0,9})(?:\t|→)", line
        )
        if not match or int(match[1]) != number:
            break
        result.append(line[match.end() :])
    return result


def _blob(root: str, commit: str, path: str) -> str | None:
    if not re.fullmatch(r"[a-fA-F0-9]{40,64}", commit):
        return None
    argv, env = hardened_git_command(
        ["cat-file", "blob", f"{commit}:{path}"],
        safe_directories=(root, *registered_safe_directories()),
    )
    try:
        # Keep raw LF boundaries. Text mode would translate lone carriage returns.
        result = subprocess.run(
            argv, cwd=root, env=env, capture_output=True, check=False, timeout=10
        )
        return result.stdout.decode("utf-8") if result.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def verified_span(
    state: ToolState,
    *,
    path: str,
    span: tuple[int, int] | None,
    returned: Sequence[str] | None,
    commit: str,
    diff: bool = False,
    git_preview: bool = False,
) -> tuple[int, int]:
    """Prove the contiguous prefix of a receipt against the version being reviewed."""
    from mergecraft.evidence.trajectory import UNKNOWN_READ_SPAN
    from mergecraft.mcp.tool_state import primary_repo_state

    repo = primary_repo_state(state)
    if not returned or commit != repo.checkout_sha or span == UNKNOWN_READ_SPAN:
        return UNKNOWN_READ_SPAN
    start, end = span or (1, len(returned))
    if start < 1 or end < start:
        return UNKNOWN_READ_SPAN
    if diff:
        text = (
            state.coverage.authoritative_diff
            if path == repo.diff_path
            else state.coverage.incremental_diff
        )
    else:
        text = _blob(repo.dir, commit, path)
    if not text:
        return UNKNOWN_READ_SPAN
    reference = text.removesuffix("\n").split("\n")
    matched = 0
    position = 0
    for line in reference[start - 1 : end]:
        # A Git preview joins display lines with LF, but the credit unit is one
        # complete blob line, even when it contains other line separators.
        pieces = (line + "\n").splitlines() if git_preview else [line]
        if list(returned[position : position + len(pieces)]) != pieces:
            break
        matched += 1
        position += len(pieces)
    return (start, start + matched - 1) if matched else UNKNOWN_READ_SPAN
