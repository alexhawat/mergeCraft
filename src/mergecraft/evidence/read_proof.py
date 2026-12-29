"""Verify text in memory. Only the proven line numbers belong in the trajectory."""

from __future__ import annotations

import re
import subprocess
from typing import TYPE_CHECKING, Any

from mergecraft.diff.sections import diff_lines
from mergecraft.utils.git_hardening import hardened_git_command
from mergecraft.utils.workspace import registered_safe_directories

if TYPE_CHECKING:
    from collections.abc import Sequence

    from mergecraft.evidence.trajectory import ToolCallRecord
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
        ["cat-file", "-s", f"{commit}:{path}"],
        safe_directories=(root, *registered_safe_directories()),
    )
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    try:
        # A tiny receipt must not make us buffer an arbitrarily large blob.
        size = subprocess.run(argv, cwd=root, env=env, capture_output=True, check=False, timeout=10)
        if size.returncode or int(size.stdout) > 16 * 1024 * 1024:
            return None
        argv[-2] = "blob"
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
    numbering: str | None = None,
) -> tuple[int, int]:
    """Prove the contiguous prefix of a receipt against the version being reviewed."""
    from mergecraft.evidence.trajectory import UNKNOWN_READ_SPAN
    from mergecraft.mcp.tool_state import primary_repo_state

    repo = primary_repo_state(state)
    if not path or not returned or commit != repo.checkout_sha or span == UNKNOWN_READ_SPAN:
        return UNKNOWN_READ_SPAN
    start, end = span or (1, len(returned))
    if start < 1 or end < start:
        return UNKNOWN_READ_SPAN
    if diff:
        text = state.coverage.delivered_diffs.get(
            path, state.coverage.authoritative_diff if path == repo.diff_path else None
        )
    else:
        text = _blob(repo.dir, commit, path)
    if not text:
        return UNKNOWN_READ_SPAN
    # The Git preview strips one trailing CR per row and keeps embedded CR.
    reference = diff_lines(text, strip_cr=git_preview)
    # Match the label as well as the text. A nonblank-only label is an
    # ordinal among nonempty rows, not a physical file line number.
    matched = 0
    label = start
    if numbering in {"cat", "nl"}:
        label = 1 + sum(bool(line) for line in reference[: start - 1])
    for actual, expected in zip(returned, reference[start - 1 : end], strict=False):
        if numbering and (expected or numbering == "all"):
            expected = f"{label:6}\t{expected}"
            label += 1
        if numbering == "nl" and not expected:
            # GNU nl pads through the separator. BSD nl retains the tab.
            if actual not in {" " * 7, " " * 6 + "\t"}:
                break
        elif actual != expected:
            break
        matched += 1
    return (start, start + matched - 1) if matched else UNKNOWN_READ_SPAN


def certify_read(
    state: ToolState,
    row: ToolCallRecord,
    *,
    command: str,
    returned: list[str] | None,
    output: object,
    shown: tuple[int, int] | None,
    arguments: dict[str, Any],
) -> ToolCallRecord:
    """Bind the candidate span from any tool to the reviewed checkout at receipt time."""
    from mergecraft.evidence.diff_coverage import parse_file_read, source_read_span
    from mergecraft.evidence.trajectory import DRIVER_READ_TOOL, UNKNOWN_READ_SPAN
    from mergecraft.mcp.tool_state import primary_repo_state

    repo = primary_repo_state(state)
    # Local worktree reviews have no committed post-image. Their existing
    # read accounting describes an uncommitted diff, not a PR checkout.
    if not repo.checkout_sha or (not row.paths and not row.diff_read_path and not command):
        return row
    path = row.diff_read_path or (row.paths[0] if len(row.paths) == 1 else "")
    # Derive spans before command redaction can obscure a long option.
    read = parse_file_read(command) if row.tool == "shell" else None
    if row.diff_read_path:
        span = None if row.diff_read == (0, 0) else row.diff_read
    elif read is not None and row.diff_read is None:
        span = read.span
    else:
        span = source_read_span(row)
    if row.tool not in {"shell", "git", "read_diff", DRIVER_READ_TOOL} or span == (0, 0):
        span = UNKNOWN_READ_SPAN
    numbering = None
    if row.tool == "shell":
        if read is None or len(read.operands) != 1:
            span = UNKNOWN_READ_SPAN
        elif read.tool == "nl":
            modes = read.values("-b", "--body-numbering")
            numbering = "all" if modes and modes[-1] == "a" else "nl"
        elif read.tool == "cat":
            flags = {name for name, _ in read.options}
            if flags & {"-b", "--number-nonblank"}:
                numbering = "cat"
            elif flags & {"-n", "--number"}:
                numbering = "all"
    if isinstance(output, str) and returned is None:
        returned = output.removesuffix("\n").split("\n") if output else []
        if shown and row.tool == "shell" and shown[1] >= shown[0]:
            # The capped shell result is a tail prefixed with a notice and
            # possibly a partial line. Only the complete suffix is in range.
            returned = returned[-(shown[1] - shown[0] + 1) :]
    verified = verified_span(
        state,
        path=path,
        span=span,
        returned=returned,
        commit=repo.checkout_sha,
        numbering=numbering,
        diff=bool(row.diff_read_path),
        git_preview=row.tool == "git" and not any(k in arguments for k in ("offset", "limit")),
    )
    return row.model_copy(update={"diff_read": verified})
