"""Read the pull request's diff file through the MCP server.

A reviewer whose own file-read tool is missing or refused could see the diff only
through ``git diff``, whose output names no lines of the review scope and so counts
as reading nothing. This tool reads the diff files the checkout saved, and no other
path, and reports exactly the lines it returned.

Exports:
    line_window: The requested lines of a text, and which whole lines they are.
    read_diff_tool: Build the ``read_diff`` tool.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from mergecraft.diff.sections import diff_lines
from mergecraft.mcp.shared import ToolClass, ToolRefusedError, execute, tool
from mergecraft.mcp.tool_state import primary_repo_state
from mergecraft.utils.blocking import run_blocking

if TYPE_CHECKING:
    from mergecraft.mcp.context import ToolContext
    from mergecraft.mcp.shared import ToolSpec

_WINDOW_LINES = 500
_WINDOW_CHARS = 40_000

#: Schema of the two arguments that name a range of lines.
RANGE_PROPERTIES: dict[str, Any] = {
    "offset": {"type": "integer", "description": "First line to return, counted from 1."},
    "limit": {
        "type": "integer",
        "description": f"How many lines to return, at most {_WINDOW_LINES}.",
    },
}


def positive_count(params: dict[str, Any], key: str) -> int | None:
    """Return ``params[key]`` as a positive integer, or ``None`` when unset.

    Raises:
        ToolRefusedError: When the value is not a whole number of at least 1.
    """
    value = params.get(key)
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        msg = f"Blocked: `{key}` must be a whole number of at least 1, got {value!r}."
        raise ToolRefusedError(msg)
    return value


def line_window(text: str, *, offset: int | None, limit: int | None) -> dict[str, Any]:
    r"""Return the requested lines of ``text`` and which of them came back whole.

    Lines end at ``\n`` alone, as Git counts them. ``shownLines`` is what the read
    is credited with, so a line cut at the size bound is not part of it.

    Args:
        text: The whole text.
        offset: First line, counted from 1; the start when unset.
        limit: Number of lines; the largest window when unset or larger.

    Returns:
        dict[str, Any]: The output, the shown and total lines, and where to go on.

    Raises:
        ToolRefusedError: When the text has no line ``offset``.
    """
    lines = diff_lines(text)
    first = offset or 1
    if first > max(len(lines), 1):
        msg = f"Blocked: `offset` {first} is past the end; the text has {len(lines)} lines."
        raise ToolRefusedError(msg)
    shown: list[str] = []
    used = 0
    for line in lines[first - 1 : first - 1 + min(limit or _WINDOW_LINES, _WINDOW_LINES)]:
        used += len(line) + 1
        if used > _WINDOW_CHARS:
            break
        shown.append(line)
    last = first + len(shown) - 1
    result: dict[str, Any] = {
        "output": "\n".join(shown),
        "shownLines": [first, last],
        "totalLines": len(lines),
        "truncated": last < len(lines),
    }
    if not shown and lines:
        # One line larger than the bound: show its start, credit nothing, move past it.
        result["output"] = lines[first - 1][:_WINDOW_CHARS]
        result["note"] = f"Line {first} is cut at {_WINDOW_CHARS} characters."
        last = first
    if last < len(lines):
        result["nextOffset"] = last + 1
    return result


def read_diff_tool(ctx: ToolContext) -> ToolSpec:
    """Build the tool that reads the diff files the checkout saved."""

    def _read(params: dict[str, Any]) -> dict[str, Any]:
        state = primary_repo_state(ctx.tool_state)
        incremental = bool(params.get("incremental"))
        path = state.incremental_diff_path if incremental else state.diff_path
        if not path or not Path(path).is_file():
            msg = (
                "there is no incremental diff for this review; read the full diff instead"
                if incremental
                else "there is no diff yet; call checkout_pr first"
            )
            raise RuntimeError(msg)
        # Bytes, so carriage returns stay and lines are counted as Git counts them.
        text = Path(path).read_bytes().decode("utf-8", errors="replace")
        return line_window(
            text,
            offset=positive_count(params, "offset"),
            limit=positive_count(params, "limit"),
        )

    async def _run(params: dict[str, Any]) -> dict[str, Any]:
        return await run_blocking(_read, params)

    return tool(
        name="read_diff",
        tool_class=ToolClass.REPOSITORY_READ,
        description=(
            "Read lines of the pull request's diff file (`diffPath`). Use it when you have "
            "no file-read tool or it is refused: unlike `git diff`, the lines it returns "
            "count as read. Follow `nextOffset` until it is absent. `incremental` reads "
            "`incrementalDiffPath` instead."
        ),
        input_schema={
            "type": "object",
            "properties": {**RANGE_PROPERTIES, "incremental": {"type": "boolean"}},
            "additionalProperties": False,
        },
        execute=execute(_run, "read_diff"),
    )


__all__ = ["RANGE_PROPERTIES", "line_window", "positive_count", "read_diff_tool"]
