"""Translate completed native reads into the shared trajectory, independent of tracing."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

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


def _gemini_span(content: object, path: str) -> tuple[int, int] | None:
    """Only trust the CLI's explicit returned range, never a request or a preview."""
    if not isinstance(content, str):
        return None
    match = re.fullmatch(
        r"Read lines ([0-9]{1,10})-([0-9]{1,10}) of ([0-9]{1,10}) from (.+)", content
    )
    if not match or match[4] != path:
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
        from mergecraft.evidence.trajectory import record_driver_read

        path = self.pending.pop(key, None)
        if not path or self.state is None:
            return
        self.closed.add(key)
        if success:
            span = _gemini_span(content, path) if gemini else _numbered_span(content)
            if span:
                record_driver_read(self.state, path=path, span=span)
