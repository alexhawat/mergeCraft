"""Changed-line coverage: did an observed read return every changed hunk?

A review can reach a verdict without every changed hunk ever being read, and nothing
recorded that. This module accounts for it, as structural evidence.

* **The universe** is every changed hunk of the authoritative PR diff, read with
  :func:`mergecraft.analyzers.scope.parse_diff_scope` (deleted-only hunks included,
  binary headers excluded).
* **Covered** means every added line in the hunk lies in an observed read range.
  Receiving the diff is not evidence that it was read. A partly read hunk is
  uncovered and its rows name the unread added-line spans. A hunk that adds no line
  (a deletion) has no added line a read could return, and its removed lines are
  visible only in the diff, so it is covered when an observed read showed its diff
  section. A hunk nothing covers is *uncovered*,
  never *unknown* — the opposite of the trajectory auditor's silence rule, on purpose,
  because this check gates the verdict.
* **No observed read at all** leaves every delivered hunk ``not_observed``, because
  handing over a diff only means writing a file and naming its path. This is what keeps
  a reviewer that never opened the diff off a green check: a run-health row is enough to
  attest a run, so nothing else stops it.
* **Unknown ranges** are never coverable: a file GitHub sent line counts for but no
  ``patch``, and the files beyond the files-API page cap, are listed by path and stay
  uncovered, because no lines exist to read.
* **Promotion credit** (``review.promotionCredit``, off by default): on a promotion, a
  hunk nothing read is *credited* instead of uncovered when only pull requests that
  already passed a trusted review touched its file. It needs at least one observed read,
  so a reviewer that opened nothing is never carried by it, and it is counted apart from
  the covered hunks. Unknown ranges are never credited.
* **Policy exclusions** (generated, minified and vendored files) are listed as
  ``excluded_generated`` and do not count against completeness.

Reads reach this module through :mod:`mergecraft.evidence.diff_coverage`'s line ranges:
MCP shell reads, the lines ``read_diff`` and a ranged ``git show`` returned, a driver's
recorded shell commands and its native read spans. A
whole-file read covers its file; an explicit span covers the lines it returned; a
command whose printed lines cannot be told from it (``tail``, ``grep``, a pipeline)
covers nothing. Claude numbered reads and Gemini read results (a whole file, or the range
the CLI reports) use the same path as OpenCode reads. Cursor Cloud exposes no native read receipts. Only observed reads
(such as MCP commands) count, even when the provider reports success.

Exports:
    Hunk: One changed hunk (path and new-side line range).
    coverage_universe: Every changed hunk of a unified diff.
    account_coverage: Pure accounting over a diff and the reads it observed.
    coverage_section_for_state: The run's coverage section, read from its state.
    gate_read_breakdown: The reads behind that section, for the verdict pre-flight.
    coverage_summary_line: The one line the checks and the record show.
    coverage_gate_reason: The outcome reason for an incomplete run, per policy.
    fresh_approval_gap: Why this coverage cannot back a fresh approval, whatever the policy.
    state_fresh_approval_gap: The same question for a run's state.
    coverage_policy: ``review.coverage.onIncomplete`` from the pinned settings.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal

from loguru import logger

from mergecraft.analyzers.scope import changed_paths_from_scope, parse_diff_scope
from mergecraft.classify.generated_files import ChangeSet, finding_survives_generated_policy
from mergecraft.diff.sections import read_patch
from mergecraft.evidence.packet import CoverageSection, UncoveredCause, UncoveredRange

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from mergecraft.config.settings import RepoSettings
    from mergecraft.evidence.diff_coverage import DiffCoverageBreakdown, LineRange
    from mergecraft.mcp.context import ToolContext
    from mergecraft.mcp.tool_state import ToolState
    from mergecraft.review.promotion_credit import PromotionCredit

OnIncomplete = Literal["inconclusive", "warn"]

# The rows a summary line names before it counts the rest.
_SUMMARY_RANGE_CAP: Final[int] = 10
_TRUNCATED_LISTING_PATH: Final[str] = "(files beyond the files-API page cap)"


@dataclass(frozen=True, order=True, slots=True)
class Hunk:
    """One changed hunk: a path and an inclusive new-side line range."""

    path: str
    start_line: int
    end_line: int

    @property
    def lines(self) -> int:
        return max(self.end_line - self.start_line + 1, 1)


def coverage_universe(diff_text: str) -> list[Hunk]:
    """Return every changed hunk of ``diff_text``, in diff order."""
    scope = parse_diff_scope(diff_text)
    return [
        Hunk(path, start, end)
        for path, ranges in scope.hunk_ranges.items()
        for start, end in ranges
    ]


def _excluded_by_policy(hunk: Hunk, change: ChangeSet) -> bool:
    return not finding_survives_generated_policy(hunk.path, change=change)


def _added_lines_by_path(diff_text: str) -> dict[str, set[int]]:
    """Return the new-side line numbers of every added line, keyed by path."""
    from mergecraft.evidence.diff_coverage import parse_diff_toc

    added: dict[str, set[int]] = {}
    for entry in parse_diff_toc(diff_text):
        added.setdefault(entry.path, set()).update(line for _, line in entry.line_map)
    return added


def _hunk_adds_lines(hunk: Hunk, added: Mapping[str, set[int]]) -> bool:
    """True when ``hunk`` contains at least one added line.

    Only added lines can be returned by a source read, so a hunk with none is
    covered through its diff section instead: there is no added line a read could credit.
    """
    lines = added.get(hunk.path)
    if not lines:
        return False
    return any(hunk.start_line <= line <= hunk.end_line for line in lines)


def _read_ranges(
    path: str, covered: Mapping[str, Sequence[tuple[int, int]]]
) -> tuple[LineRange, ...]:
    """Return the observed read ranges for ``path`` as merged ``LineRange``s."""
    from mergecraft.evidence.diff_coverage import LineRange, _merge_ranges

    ranges = [
        LineRange(start, end) for start, end in covered.get(path, ()) if start > 0 and end >= start
    ]
    return _merge_ranges(ranges)


def _hunk_added_ranges(hunk: Hunk, added: Mapping[str, set[int]]) -> tuple[LineRange, ...]:
    """Return the hunk's added lines as consecutive merged ``LineRange``s."""
    from mergecraft.evidence.diff_coverage import LineRange, _merge_ranges

    lines = sorted(
        line for line in added.get(hunk.path, ()) if hunk.start_line <= line <= hunk.end_line
    )
    return _merge_ranges(LineRange(line, line) for line in lines)


def _hunk_unread_spans(
    hunk: Hunk,
    added: Mapping[str, set[int]],
    covered: Mapping[str, Sequence[tuple[int, int]]],
) -> tuple[LineRange, ...]:
    """Return the added-line spans of ``hunk`` no observed read range covered."""
    from mergecraft.evidence.diff_coverage import _subtract

    return _subtract(
        _hunk_added_ranges(hunk, added),
        _read_ranges(hunk.path, covered),
    )


def account_coverage(
    *,
    authoritative_diff: str,
    delivered_diff: str | None = None,
    unreviewable_paths: Iterable[str] = (),
    diff_truncated: bool = False,
    reads_observed: bool = True,
    covered_lines: Mapping[str, Sequence[tuple[int, int]]] | None = None,
    section_read_paths: Iterable[str] = (),
    added_lines: tuple[int, int] | None = None,
    credit: PromotionCredit | None = None,
) -> CoverageSection:
    """Account for which changed hunks an observed read covered.

    A hunk counts as covered only when a read returned at least one of its added
    lines; receiving the diff is not evidence that it was read. A hunk that adds
    no line — a deletion — has no added line for a read to return, and its removed
    lines are visible only in the diff, so it counts as covered when an observed
    read showed its diff section.
    ``delivered_diff`` is still recorded, because it tells an unread delivered
    hunk (``not_observed``) apart from one the reviewer never received
    (``not_delivered``).

    Args:
        authoritative_diff: The PR diff the universe is built from.
        delivered_diff: The diff the reviewer was handed; ``None`` means the whole
            authoritative diff was.
        unreviewable_paths: Files with line changes but no inline patch.
        diff_truncated: The files listing hit its page cap, so later files were never seen.
        reads_observed: Whether any read in scope was observed at all. ``False``
            means nothing shows the reviewer opened the delivered diff, so its
            hunks are ``not_observed``; absence of evidence is uncovered, not
            unknown, because this check gates the verdict.
        covered_lines: Added-line ranges each observed read returned, keyed by path.
        section_read_paths: Files whose diff section an observed read showed. A
            hunk with no added line is visible only there, so this is what covers
            it.
        added_lines: ``(read, total)`` added lines from the read-tracking layer,
            recorded beside the delivery counts. Ignored when no read was observed.
        credit: What a promotion's own pull requests already had reviewed. Ignored
            when no read was observed.
    """
    universe = coverage_universe(authoritative_diff)
    delivered = set(universe if delivered_diff is None else coverage_universe(delivered_diff))
    scope = parse_diff_scope(authoritative_diff)
    change: ChangeSet = {"changed_paths": changed_paths_from_scope(scope)}
    added = _added_lines_by_path(authoritative_diff)
    observed = covered_lines or {}
    sections_read = set(section_read_paths)

    rows: list[UncoveredRange] = []
    covered_hunks = 0
    credited_hunks = 0
    lines_total = 0
    lines_covered = 0
    for hunk in universe:
        lines_total += hunk.lines
        if _hunk_adds_lines(hunk, added):
            unread = (
                _hunk_unread_spans(hunk, added, observed)
                if reads_observed
                else _hunk_added_ranges(hunk, added)
            )
            covered = not unread
        else:
            # A hunk that adds no line — a deletion, or a hunk git renders with only
            # context — has no added line an observed read could return, and its
            # removed lines are visible only in the diff. It is covered when an
            # observed read showed its diff section; delivery is not evidence, and
            # neither is reading the file's current content.
            covered = reads_observed and hunk.path in sections_read
            unread = ()
        if covered:
            covered_hunks += 1
            lines_covered += hunk.lines
            continue
        if credit is not None and reads_observed and credit.covers(hunk.path):
            credited_hunks += 1
            continue
        cause: UncoveredCause
        if _excluded_by_policy(hunk, change):
            cause = "excluded_generated"
        elif hunk in delivered:
            # Delivered, but nothing shows the reviewer opened it.
            cause = "not_observed"
        else:
            cause = "not_delivered"
        if _hunk_adds_lines(hunk, added):
            for span in unread:
                rows.append(
                    UncoveredRange(
                        path=hunk.path,
                        start_line=span.start,
                        end_line=span.end,
                        cause=cause,
                    )
                )
        else:
            rows.append(
                UncoveredRange(
                    path=hunk.path, start_line=hunk.start_line, end_line=hunk.end_line, cause=cause
                )
            )

    unknown_rows = 0
    for path in dict.fromkeys(unreviewable_paths):
        rows.append(UncoveredRange(path=path, start_line=0, end_line=0, cause="no_inline_patch"))
        unknown_rows += 1
    if diff_truncated:
        rows.append(
            UncoveredRange(
                path=_TRUNCATED_LISTING_PATH, start_line=0, end_line=0, cause="diff_truncated"
            )
        )
        unknown_rows += 1

    return CoverageSection(
        hunks_total=len(universe) + unknown_rows,
        hunks_covered=covered_hunks,
        lines_total=lines_total,
        lines_covered=lines_covered,
        uncovered=rows,
        complete=all(row.cause == "excluded_generated" for row in rows),
        added_lines_read=added_lines[0] if added_lines and reads_observed else None,
        added_lines_total=added_lines[1] if added_lines and reads_observed else None,
        hunks_credited=credited_hunks,
        credited_pulls=list(credit.pulls) if credit is not None and credited_hunks else [],
    )


# ── run state ────────────────────────────────────────────────────────────────


def _delivered_diff(raw: str) -> str:
    path = Path(raw)
    if not path.is_file():
        return ""
    try:
        return read_patch(path)
    except OSError as err:
        logger.debug("coverage: cannot read the delivered diff {} — {}", path, err)
        return ""


def _read_breakdown(
    state: ToolState, authoritative: str, delivered_diffs: Mapping[str, str] | None = None
) -> DiffCoverageBreakdown | None:
    """Return the run's line-range read coverage over ``authoritative``, if there is a diff.

    The evidence comes from :mod:`mergecraft.evidence.diff_coverage`, the same
    line-range layer the auditor and the pre-submit nudge use — one read-tracking
    system, not two. It is computed over the *authoritative* diff so a read of a
    file the delivered diff omitted still counts.
    """
    from mergecraft.evidence.diff_coverage import compute_diff_coverage

    if not authoritative:
        return None
    reads = (getattr(state, "tool_calls", None) or [])[
        getattr(state, "review_scope_tool_call_start", 0) :
    ]
    return compute_diff_coverage(
        authoritative,
        reads,
        delivered_diffs=delivered_diffs,
        allow_source_reads=not state.coverage.checkout_changed,
    )


def _read_evidence(
    state: ToolState, authoritative: str, breakdown: DiffCoverageBreakdown | None = None
) -> tuple[bool, dict[str, list[tuple[int, int]]]]:
    """Return whether any read was observed, and the lines each read covered.

    ``breakdown`` is the caller's own :func:`_read_breakdown` result, passed to
    avoid computing it twice.
    """
    if breakdown is None:
        breakdown = _read_breakdown(state, authoritative)
    if breakdown is None:
        return False, {}
    covered = {
        file.path: [(item.start, item.end) for item in file.covered]
        for file in breakdown.files
        if file.covered
    }
    return breakdown.observed, covered


@dataclass(frozen=True, slots=True)
class _GateScope:
    """What the coverage gate counts for a run, after ``review.ignorePaths``."""

    authoritative: str
    delivered: str
    unreviewable: list[str]
    delivered_diffs: dict[str, str]


def _gate_scope(state: ToolState) -> _GateScope:
    """Return the diffs and unreviewable paths the coverage gate accounts for."""
    from mergecraft.mcp.tool_state import primary_repo_state

    record = state.coverage
    repo = primary_repo_state(state)
    # Map verified physical offsets against the same immutable snapshots.
    delivered_diffs = {
        path: record.delivered_diffs[path]
        if path in record.delivered_diffs
        else _delivered_diff(path)
        for path in (repo.diff_path, repo.incremental_diff_path)
        if path
    }
    delivered = delivered_diffs.get(repo.diff_path or "", "")
    authoritative = (
        record.authoritative_diff if record.authoritative_diff is not None else delivered
    )
    unreviewable = list(record.unreviewable_paths)
    from mergecraft.review_policy.ignore_paths import ReviewIgnore, filter_diff, rename_sources

    ignore = getattr(state, "review_ignore", None)
    if isinstance(ignore, ReviewIgnore) and ignore.active:
        # Files ignored by config are out of scope, not unread (#1109): whatever diff
        # established scope, their hunks never enter the universe.
        # Same change set ``checkout_pr`` judged against; the name-only ignore rule does
        # not read it, so this only keeps the call shape aligned.
        # The record is not trusted as already filtered, because a caller-supplied scope
        # never went through the checkout.
        changed = [*filter_diff(authoritative, None).changed_paths, *unreviewable]
        sources = rename_sources(authoritative)
        filtered_authoritative = filter_diff(authoritative, ignore, changed_paths=changed).text
        filtered_unreviewable = [
            path
            for path in unreviewable
            if not ignore.all_ignored(
                [path, sources[path]] if path in sources else [path], changed_paths=changed
            )
        ]
        # Never filter down to an empty scope: nothing left to account for would read
        # as no gate at all. An all-ignored change is the triage skip's job instead.
        if filtered_authoritative.strip() or filtered_unreviewable or not authoritative.strip():
            authoritative = filtered_authoritative
            delivered = filter_diff(delivered, ignore, changed_paths=changed).text
            unreviewable = filtered_unreviewable
    return _GateScope(authoritative, delivered, unreviewable, delivered_diffs)


def gate_read_breakdown(state: ToolState, *, part_ranges: str = "") -> DiffCoverageBreakdown | None:
    """Return read coverage over what the gate counts and the reviewer could read.

    Only the advisory pre-flight takes split ranges. The evidence packet and fresh
    approval gate always use the full scope. A file missing from the delivered diff is left out:
    asking for it would send the reviewer after lines it was never given, and the gate
    already names it as ``not_delivered``. ``None`` when the run has no full diff.
    """
    from mergecraft.evidence.diff_coverage import parse_diff_toc

    scope = _gate_scope(state)
    if not scope.delivered:
        return None
    breakdown = _read_breakdown(state, scope.authoritative, scope.delivered_diffs)
    if breakdown is None:
        return None
    entries = parse_diff_toc(scope.delivered)
    if part_ranges and scope.delivered == scope.authoritative:
        from mergecraft.evidence.diff_coverage import part_preflight
        from mergecraft.mcp.tool_state import primary_repo_state

        scoped = part_preflight(
            breakdown,
            entries,
            scope.delivered,
            part_ranges,
            calls=state.tool_calls[state.review_scope_tool_call_start :],
            diff_path=str(primary_repo_state(state).diff_path),
        )
        if scoped is not None:
            return scoped
    readable = {entry.path for entry in entries}
    return replace(breakdown, files=tuple(f for f in breakdown.files if f.path in readable))


def coverage_section_for_state(state: ToolState) -> CoverageSection | None:
    """Return the run's coverage section, or ``None`` when there is nothing to account for."""
    record = state.coverage
    scope = _gate_scope(state)
    authoritative, delivered = scope.authoritative, scope.delivered
    unreviewable = scope.unreviewable
    if not authoritative and not unreviewable and not record.diff_truncated:
        return None
    breakdown = _read_breakdown(state, authoritative, scope.delivered_diffs)
    observed, covered = _read_evidence(state, authoritative, breakdown)
    # Files whose diff section an observed read showed. This is the only evidence
    # that can cover a hunk which adds no line.
    sections_read = (
        {file.path for file in breakdown.files if file.section_read} if breakdown else set()
    )
    # Added-line totals stand as read evidence only when a read reached the change
    # itself: its diff or a changed file. A read of an unrelated file is observed,
    # but it shows nothing of a change with no hunk to read.
    added_lines = None
    if breakdown is not None and any(file.read or file.section_read for file in breakdown.files):
        added_lines = (breakdown.covered_lines, breakdown.total_lines)
    section = account_coverage(
        added_lines=added_lines,
        authoritative_diff=authoritative,
        delivered_diff=delivered,
        unreviewable_paths=unreviewable,
        diff_truncated=record.diff_truncated,
        reads_observed=observed,
        covered_lines=covered,
        section_read_paths=sections_read,
        credit=record.promotion_credit,
    )
    if record.checkout_changed:
        section.complete = False
    return section


# ── the line, the policy, the gate ───────────────────────────────────────────


def _range_label(row: UncoveredRange) -> str:
    if row.start_line <= 0:
        return row.path
    if row.end_line == row.start_line:
        return f"{row.path}:{row.start_line}"
    return f"{row.path}:{row.start_line}-{row.end_line}"


def coverage_summary_line(section: CoverageSection, *, on_incomplete: OnIncomplete | None) -> str:
    """Return ``Coverage: X/Y hunks, N uncovered → inconclusive (ranges)``.

    ``on_incomplete=None`` omits the policy arrow (the record states the gap only).
    """
    counted = [row for row in section.uncovered if row.cause != "excluded_generated"]
    excluded = len(section.uncovered) - len(counted)
    head = f"Coverage: {section.hunks_covered}/{section.hunks_total} hunks"
    if section.hunks_credited:
        head += (
            f" read, {section.hunks_credited} credited from"
            f" {len(section.credited_pulls)} reviewed pull request(s)"
        )
    if not counted and not section.complete:
        return f"{head}, incomplete"
    if not counted:
        line = f"{head}, {excluded} excluded generated" if excluded else head
        if (
            section.added_lines_total is not None
            and section.added_lines_read is not None
            and section.added_lines_read < section.added_lines_total
        ):
            # Every hunk was delivered, which is all "complete" claims: say how
            # much of it an observed read covered, so the line is not read as more.
            delivered = "" if section.hunks_credited else " delivered"
            line += (
                f"{delivered}; {section.added_lines_read}/{section.added_lines_total}"
                " added lines read"
            )
        return line
    line = f"{head}, {len(counted)} uncovered"
    if on_incomplete is not None:
        line += f" → {on_incomplete}"
    listed = ", ".join(_range_label(row) for row in counted[:_SUMMARY_RANGE_CAP])
    overflow = len(counted) - _SUMMARY_RANGE_CAP
    if overflow > 0:
        listed += f", +{overflow} more"
    line += f" ({listed})"
    if excluded:
        line += f"; {excluded} excluded generated"
    return line


def coverage_gate_reason(
    section: CoverageSection | None, *, on_incomplete: OnIncomplete
) -> str | None:
    """Return the outcome reason for an incomplete run, or ``None`` when it is not gated."""
    if section is None or section.complete or on_incomplete == "warn":
        return None
    return coverage_summary_line(section, on_incomplete="inconclusive")


def fresh_approval_gap(section: CoverageSection | None) -> str | None:
    """Return why this coverage cannot back a fresh approval, or ``None`` when it can.

    Stricter than :func:`coverage_gate_reason` and independent of
    ``review.coverage.onIncomplete``: ``warn`` lets a run finish, it never lets one
    approve. The approval check and the formal ``APPROVE`` review both ask here, so
    they cannot disagree. The stored ``complete`` flag is not taken on trust: the
    rows and the totals are checked again.

    A change with no hunk to read (a rename, a mode change, a binary file) is not
    exempt: nothing was read, so at least one observed read of the diff or of a
    changed file must exist. ``added_lines_read`` is recorded only for such a read;
    a read of an unrelated file does not count.
    """
    if section is None:
        return "no changed-line coverage was recorded"
    counted = [row for row in section.uncovered if row.cause != "excluded_generated"]
    if counted or not section.complete:
        return coverage_summary_line(section, on_incomplete=None)
    if (
        not section.uncovered
        and section.hunks_covered + section.hunks_credited != section.hunks_total
    ):
        return (
            f"changed-line coverage totals do not add up ({section.hunks_covered} read, "
            f"{section.hunks_credited} credited, {section.hunks_total} hunks)"
        )
    if section.hunks_covered == 0 and section.added_lines_read is None:
        return "no observed read of the diff"
    return None


def state_fresh_approval_gap(state: ToolState) -> str | None:
    """Return why this run's read evidence cannot back a formal APPROVE, or ``None``.

    The run-state form of :func:`fresh_approval_gap`, asked by every path that can
    post an APPROVE review. **Total**: an accounting error is a reason to withhold.
    """
    try:
        gap = fresh_approval_gap(coverage_section_for_state(state))
    except Exception as exc:  # accounting is evidence, never a new way to crash a run
        logger.warning("changed-line coverage could not be accounted for: {}", exc)
        return "Changed-line coverage accounting failed"
    return None if gap is None else f"changed-line coverage is incomplete: {gap}"


def coverage_policy(ctx: ToolContext, *, fallback: RepoSettings | None = None) -> OnIncomplete:
    """Return ``review.coverage.onIncomplete`` from the pinned settings snapshot.

    ``fallback`` is the run's own resolved settings, used only when no snapshot was
    pinned (offline runs); the default is ``inconclusive``.
    """
    from mergecraft.config import default_settings
    from mergecraft.config.settings_snapshot import pinned_repo_settings_from_context

    settings = pinned_repo_settings_from_context(ctx) or fallback or default_settings()
    return settings.review.coverage.on_incomplete


__all__ = [
    "Hunk",
    "OnIncomplete",
    "account_coverage",
    "coverage_gate_reason",
    "coverage_policy",
    "coverage_section_for_state",
    "coverage_summary_line",
    "coverage_universe",
    "fresh_approval_gap",
    "gate_read_breakdown",
    "state_fresh_approval_gap",
]
