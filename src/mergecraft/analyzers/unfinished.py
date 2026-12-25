"""The analyzers of a review that did not finish — the one source every summary reads.

Exports:
    UnfinishedAnalyzer: One analyzer and why it did not finish.
    unfinished_analyzers: The unfinished analyzers of a run's status rows.
    unfinished_line: One line that names them with their reasons.
    analyzer_summary: The pre-merge Analyzers row of a run, naming them.

The list is information: nothing here changes a verdict or an exit code.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from mergecraft.analyzers.redact import redacted_diagnostic_text

if TYPE_CHECKING:
    from collections.abc import Sequence

    from mergecraft.mcp.tool_state import AnalyzerRunState, AnalyzerStatusRow

# A reason can echo text the analyzer read, so it is redacted and bounded.
_REASON_LIMIT: Final = 200


@dataclass(frozen=True, slots=True)
class UnfinishedAnalyzer:
    """One selected analyzer that gave no verdict, or only a part of one."""

    id: str
    reason: str | None = None

    def as_record(self) -> dict[str, str | None]:
        """The JSON shape the CLI writes."""
        return {"id": self.id, "reason": self.reason}


def unfinished_analyzers(rows: Sequence[AnalyzerStatusRow]) -> list[UnfinishedAnalyzer]:
    """Return the selected analyzers that did not finish, in row order.

    A disabled analyzer, one without matching files and an absent
    repository-provided tool were never due to finish, so they are not listed.
    """
    return [
        UnfinishedAnalyzer(
            row.id,
            redacted_diagnostic_text(row.reason, limit=_REASON_LIMIT, first_line_only=True)
            if row.reason
            else None,
        )
        for row in rows
        if row.could_not_run or row.status == "tool-error"
    ]


def unfinished_line(unfinished: Sequence[UnfinishedAnalyzer]) -> str | None:
    """Name the unfinished analyzers and their reasons, or ``None`` when all finished."""
    if not unfinished:
        return None
    named = [f"{item.id}: {item.reason}" if item.reason else item.id for item in unfinished]
    return f"analyzers: incomplete ({', '.join(named)})"


def analyzer_summary(state: AnalyzerRunState | None) -> str | None:
    """Return the pre-merge Analyzers row: the run's own summary and the unfinished names.

    The names come from the rows, not from the stored summary, because a run
    merged from several scopes keeps only the latest scope's summary text.
    """
    if state is None:
        return None
    names = [item.id for item in unfinished_analyzers(state.analyzers)]
    parts = [state.pre_merge_summary, f"incomplete ({', '.join(names)})" if names else None]
    return "; ".join(part for part in parts if part) or None


__all__ = [
    "UnfinishedAnalyzer",
    "analyzer_summary",
    "unfinished_analyzers",
    "unfinished_line",
]
