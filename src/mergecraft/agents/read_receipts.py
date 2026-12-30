"""Translate completed native reads into the shared trajectory, independent of tracing."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final, Literal

if TYPE_CHECKING:
    from mergecraft.mcp.tool_state import ToolState


def _numbered_span(content: object) -> tuple[int, int] | None:
    """Claude Code returns cat -n text. Never infer the end from the requested limit."""
    if isinstance(content, list) and len(content) == 1:
        block = content[0]
        if isinstance(block, dict) and block.get("type") == "text":
            content = block.get("text")
    if not isinstance(content, str):
        return None
    first = last = 0
    for line in content.split("\n"):
        match = re.match(r"^ *([1-9][0-9]{0,9})(?:\t|→)", line)
        if not match:
            break
        number = int(match[1])
        if last and number != last + 1:
            break
        first = first or number
        last = number
    return (first, last) if first else None


_WHOLE_FILE: Final = "whole"


def _gemini_receipt(content: object, path: str) -> tuple[int, int] | Literal["whole"] | None:
    """Return what one successful Gemini ``read_file`` result proves was returned.

    The stream's ``output`` is the tool's display text, not the file. Read against
    the source of Gemini CLI 0.70.0, the only version the driver runs
    (``GEMINI_CLI_VERIFIED_VERSION``): a text file returned in full, with no line
    shortened, has the empty string as its display; a part of one has
    ``Read lines A-B of N from <path relative to the workspace>``. Every other
    display (a shortened line, an image, a skipped binary, a missing ``output``)
    names no lines the reviewer certainly saw, so it earns nothing.
    """
    if not isinstance(content, str):
        return None
    if not content:
        return _WHOLE_FILE
    match = re.fullmatch(
        r"Read lines ([0-9]{1,10})-([0-9]{1,10}) of ([0-9]{1,10}) from (.+)", content
    )
    if not match:
        return None
    # The request may name the file absolutely; the display is always relative.
    requested = path.replace("\\", "/")
    shown = match[4]
    if requested != shown and not requested.endswith(f"/{shown}"):
        return None
    start, end, total = map(int, match.groups()[:3])
    return (start, end) if 1 <= start <= end <= total else None


class NativeReads:
    """Match requests to successful results once, even with repeated assistant snapshots."""

    def __init__(self, state: ToolState | None) -> None:
        self.state = state
        self.pending: dict[str, str] = {}
        self.closed: set[str] = set()

    def request(self, key: str, arguments: object) -> None:
        if not key or key in self.closed or not isinstance(arguments, dict):
            return
        path = arguments.get("file_path")
        if isinstance(path, str) and path:
            if self.pending.setdefault(key, path) != path:
                self.closed.add(key)
                self.pending.pop(key)

    def finish(self, key: str, content: object, *, success: bool, gemini: bool = False) -> None:
        from mergecraft.evidence.read_proof import numbered_lines
        from mergecraft.evidence.trajectory import record_driver_read

        path = self.pending.pop(key, None)
        if not path or self.state is None:
            return
        self.closed.add(key)
        if not success:
            return
        receipt = _gemini_receipt(content, path) if gemini else _numbered_span(content)
        if receipt == _WHOLE_FILE:
            record_driver_read(self.state, path=path)
        elif receipt is not None:
            record_driver_read(
                self.state,
                path=path,
                span=receipt,
                returned=None if gemini else numbered_lines(content, start=receipt[0]),
            )
