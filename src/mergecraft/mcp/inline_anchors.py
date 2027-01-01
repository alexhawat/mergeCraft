"""Inline review-comment anchor validation against the checked-out diff (#530, D8)."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from loguru import logger

from mergecraft.diff import diff_lines, parse_diff

if TYPE_CHECKING:
    from collections.abc import Mapping

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


#: Line fields of a drafted finding, shared by every tool that takes one. A range
#: bound may be null because a recorded finding is written with every field.
FINDING_LINE_PROPERTIES: dict[str, dict[str, Any]] = {
    "line": {
        "type": "integer",
        "minimum": 1,
        "description": (
            "Line the finding is on; for a range, its last line. Omit for a file-level finding."
        ),
    },
    "start_line": {
        "type": ["integer", "null"],
        "minimum": 1,
        "description": "First line of a multi-line range.",
    },
    "end_line": {
        "type": ["integer", "null"],
        "minimum": 1,
        "description": (
            "Last line of a range; another spelling of line. Must equal line when both are sent."
        ),
    },
}


@dataclass(frozen=True, slots=True)
class InlineAnchorIndex:
    """Valid single-line anchors and per-side hunk ranges from a unified diff."""

    anchors: frozenset[tuple[str, int, str]]
    hunk_ranges: dict[str, dict[str, list[tuple[int, int]]]]


@dataclass(frozen=True, slots=True)
class InlineAnchorAdjustment:
    """Outcome of validating one inline comment against the diff."""

    comment: dict[str, Any] | None
    demoted_body: str | None
    action: Literal["kept", "reanchored", "demoted"]


def build_inline_anchor_index(diff_text: str) -> InlineAnchorIndex:
    """Build the valid ``(path, line, side)`` anchor set from a unified diff.

    ``--- `` / ``+++ `` lines are file headers only while no hunk is open: a
    removed ``-- comment`` or an added ``++ x`` inside a hunk renders with those
    prefixes and is content. A hunk closes once its declared old and new counts
    are consumed, so a header that follows a completed hunk without a
    ``diff --git`` line is still a header.
    """
    anchors: set[tuple[str, int, str]] = set()
    hunk_ranges: dict[str, dict[str, list[tuple[int, int]]]] = defaultdict(
        lambda: {"LEFT": [], "RIGHT": []}
    )

    current_path: str | None = None
    old_line = 0
    new_line = 0
    old_remaining = 0
    new_remaining = 0
    in_hunk = False

    sections = iter(parse_diff(diff_text).files)
    for raw_line in diff_lines(diff_text):
        if raw_line.startswith("diff --git "):
            current_path = next(sections).path
            in_hunk = False
            old_remaining = 0
            new_remaining = 0
            continue

        if current_path is None:
            continue

        if not in_hunk and raw_line.startswith(("--- ", "+++ ")):
            continue

        hunk_match = _HUNK_RE.match(raw_line)
        if hunk_match:
            old_start = int(hunk_match.group(1))
            old_count = int(hunk_match.group(2) or "1")
            new_start = int(hunk_match.group(3))
            new_count = int(hunk_match.group(4) or "1")
            old_line = old_start
            new_line = new_start
            old_remaining = old_count
            new_remaining = new_count
            in_hunk = True
            hunk_ranges[current_path]["LEFT"].append((old_start, old_start + max(old_count, 1) - 1))
            hunk_ranges[current_path]["RIGHT"].append(
                (new_start, new_start + max(new_count, 1) - 1)
            )
            continue

        prefix = raw_line[:1]
        if prefix == " ":
            anchors.add((current_path, old_line, "LEFT"))
            anchors.add((current_path, new_line, "RIGHT"))
            old_line += 1
            new_line += 1
            old_remaining -= 1
            new_remaining -= 1
        elif prefix == "+":
            anchors.add((current_path, new_line, "RIGHT"))
            new_line += 1
            new_remaining -= 1
        elif prefix == "-":
            anchors.add((current_path, old_line, "LEFT"))
            old_line += 1
            old_remaining -= 1
        if in_hunk and old_remaining <= 0 and new_remaining <= 0:
            in_hunk = False

    return InlineAnchorIndex(
        anchors=frozenset(anchors),
        hunk_ranges={path: dict(sides) for path, sides in hunk_ranges.items()},
    )


def _nearest_line_in_hunks(
    path: str,
    *,
    side: str,
    requested_line: int,
    index: InlineAnchorIndex,
) -> int | None:
    valid = sorted(
        line
        for file_path, line, anchor_side in index.anchors
        if file_path == path and anchor_side == side
    )
    if not valid:
        return None
    ranges = index.hunk_ranges.get(path, {}).get(side) or []
    in_range = any(start <= requested_line <= end for start, end in ranges)
    if not in_range:
        return None
    return min(valid, key=lambda line: (abs(line - requested_line), line))


def _anchor_points(
    path: str,
    line: int | None,
    side: str,
    *,
    start_line: int | None = None,
    start_side: str | None = None,
) -> tuple[tuple[str, int, str], ...]:
    resolved_side = side or "RIGHT"
    if line is None:
        return ()
    if start_line is not None:
        resolved_start_side = start_side or resolved_side
        return (
            (path, int(start_line), resolved_start_side),
            (path, int(line), resolved_side),
        )
    return ((path, int(line), resolved_side),)


def valid_finding_line(value: object) -> int | None:
    """Return the integer a finding's line field carries, or ``None`` when it is not one.

    Submission validation and publication both use this one rule: a ``bool`` is
    not an integer even though Python says so; a float with an integral value is
    that integer; a string, a non-integral float, or anything below 1 is not a
    line this publisher can anchor.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 1 else None
    if isinstance(value, float) and value.is_integer():
        return int(value) if value >= 1 else None
    return None


def format_demoted_inline_comment(comment: Mapping[str, Any]) -> str:
    path = str(comment.get("path") or "")
    line = comment.get("line")
    body = str(comment.get("body") or "").strip()
    anchor = f"{path}:{line}" if line is not None else path
    if body:
        return f"**`{anchor}`** (demoted inline finding)\n\n{body}"
    return f"**`{anchor}`** (demoted inline finding)"


def _is_one_hunk_range(
    path: str,
    start: tuple[int, str],
    end: tuple[int, str],
    *,
    index: InlineAnchorIndex,
) -> bool:
    """Return whether GitHub would take ``start`` to ``end`` as one comment range."""
    (first, first_side), (last, last_side) = start, end
    if first_side == last_side and first >= last:
        return False
    sides = index.hunk_ranges[path]
    # Both sides list the hunks in the same order.
    return any(
        first_range[0] <= first <= first_range[1] and last_range[0] <= last <= last_range[1]
        for first_range, last_range in zip(
            sides.get(first_side, []), sides.get(last_side, []), strict=False
        )
    )


def adjust_inline_comment_anchor(
    comment: Mapping[str, Any],
    *,
    index: InlineAnchorIndex,
) -> InlineAnchorAdjustment:
    """Keep, re-anchor, or demote one inline comment against ``index``."""
    path = str(comment.get("path") or "").strip()
    if not path:
        logger.warning("dropping inline comment — missing path")
        return InlineAnchorAdjustment(
            comment=None,
            demoted_body=format_demoted_inline_comment(comment),
            action="demoted",
        )

    line_raw = comment.get("line")
    line = int(line_raw) if line_raw is not None else None
    side = str(comment.get("side") or "RIGHT").upper()
    start_line_raw = comment.get("start_line")
    start_line = int(start_line_raw) if start_line_raw is not None else None
    start_side = str(comment.get("start_side")).upper() if comment.get("start_side") else None

    if path not in index.hunk_ranges:
        logger.warning("dropping inline comment on {}:{} — path not in diff", path, line)
        return InlineAnchorAdjustment(
            comment=None,
            demoted_body=format_demoted_inline_comment(comment),
            action="demoted",
        )

    if line is None:
        nearest = _nearest_line_in_hunks(path, side=side, requested_line=1, index=index)
        if nearest is None:
            logger.warning(
                "dropping inline comment on {} — no valid {} anchors in diff", path, side
            )
            return InlineAnchorAdjustment(
                comment=None,
                demoted_body=format_demoted_inline_comment(comment),
                action="demoted",
            )
        adjusted = dict(comment)
        adjusted["line"] = nearest
        adjusted.setdefault("side", side)
        logger.warning("re-anchoring inline comment on {}:None → {}:{}", path, path, nearest)
        return InlineAnchorAdjustment(comment=adjusted, demoted_body=None, action="reanchored")

    if start_line is not None and not _is_one_hunk_range(
        path, (start_line, start_side or side), (line, side), index=index
    ):
        # Keep the comment on one line instead: the last one, or the first
        # when only that is in the diff.
        comment = {k: v for k, v in comment.items() if k not in {"start_line", "start_side"}}
        first_side = start_side or side
        if (
            _nearest_line_in_hunks(path, side=side, requested_line=line, index=index) is None
            and _nearest_line_in_hunks(
                path, side=first_side, requested_line=start_line, index=index
            )
            is not None
        ):
            line, side = start_line, first_side
            comment |= {"line": line, "side": side}
        start_line = start_side = None
        logger.warning("range on {} is not inside one hunk — commenting on line {}", path, line)

    anchor_points = _anchor_points(
        path,
        line,
        side,
        start_line=start_line,
        start_side=start_side,
    )
    if anchor_points and all(point in index.anchors for point in anchor_points):
        # A collapsed range changes the replacement target even if the end line stayed put.
        return InlineAnchorAdjustment(
            comment=dict(comment),
            demoted_body=None,
            action="reanchored" if start_line_raw is not None and start_line is None else "kept",
        )

    nearest = _nearest_line_in_hunks(path, side=side, requested_line=line, index=index)
    if nearest is not None and (path, nearest, side) in index.anchors:
        adjusted = dict(comment)
        adjusted["line"] = nearest
        adjusted.setdefault("side", side)
        if start_line is not None:
            nearest_start = _nearest_line_in_hunks(
                path,
                side=start_side or side,
                requested_line=start_line,
                index=index,
            )
            if nearest_start is not None:
                adjusted["start_line"] = nearest_start
                adjusted["start_side"] = start_side or side
            else:
                adjusted.pop("start_line", None)
                adjusted.pop("start_side", None)
        logger.warning("re-anchoring inline comment on {}:{} → {}:{}", path, line, path, nearest)
        return InlineAnchorAdjustment(comment=adjusted, demoted_body=None, action="reanchored")

    logger.warning(
        "demoting inline comment on {}:{} — no valid anchor in diff hunk",
        path,
        line,
    )
    return InlineAnchorAdjustment(
        comment=None,
        demoted_body=format_demoted_inline_comment(comment),
        action="demoted",
    )


def append_demoted_inline_comments(body: str, demoted_fragments: list[str]) -> str:
    """Append demoted inline comments into the review body."""
    if not demoted_fragments:
        return body
    snippets = "\n\n".join(fragment.strip() for fragment in demoted_fragments if fragment.strip())
    if not snippets:
        return body
    if body.rstrip():
        return f"{body.rstrip()}\n\n{snippets}\n"
    return f"{snippets}\n"


def _response_json(response: object) -> dict[str, Any] | None:
    json_method = getattr(response, "json", None)
    if not callable(json_method):
        return None
    try:
        payload = json_method()
    except Exception:
        return None
    return payload if isinstance(payload, dict) else None


def parse_comment_422_index(response: object) -> int | None:
    """Return the failing inline-comment index from a GitHub 422 response, if present.

    Only the object form can name an index; a string entry says an anchor was
    rejected but not which one, so it returns ``None``.
    """
    payload = _response_json(response)
    if payload is None:
        return None
    errors = payload.get("errors")
    if not isinstance(errors, list):
        return None
    for error in errors:
        if not isinstance(error, dict):
            continue
        if error.get("field") != "comments":
            continue
        index = error.get("index")
        if isinstance(index, int):
            return index
    return None


# The messages GitHub uses when it rejects an inline comment's anchor. The
# string form carries no ``field`` and no index, so the text is the only signal
# that the 422 is about comment anchors rather than the review body or event.
_ANCHOR_422_MESSAGES: tuple[str, ...] = (
    "must be part of the diff",
    "could not be resolved",
    "diff hunk can't be blank",
    "is outside the diff",
    "path is invalid",
)


def _is_anchor_related_error(error: object) -> bool:
    """Return whether one ``errors[]`` entry describes an inline-comment anchor."""
    if isinstance(error, dict):
        field = str(error.get("field") or "")
        return field == "comments" or field.startswith("pull_request_review_thread.")
    if isinstance(error, str):
        lowered = error.lower()
        return any(message in lowered for message in _ANCHOR_422_MESSAGES)
    return False


def is_comments_anchor_422_response(response: object) -> bool:
    """Return whether a 422 response is about inline comment anchors.

    Both real GitHub shapes count: the object form (a dict whose ``field`` is
    ``comments`` or starts with ``pull_request_review_thread.``) and the string
    form (a list of messages, for example "Pull request review thread line must
    be part of the diff").
    """
    payload = _response_json(response)
    if payload is None:
        return False
    errors = payload.get("errors")
    if not isinstance(errors, list):
        return False
    return any(_is_anchor_related_error(error) for error in errors)


# GitHub's wording when the account that opened the pull request submits a review
# event it may not use there. The body and the comments are fine; only the event
# is refused, so the same review can still be posted with another event.
_EVENT_NOT_ALLOWED_422_MESSAGES: tuple[tuple[str, str], ...] = (
    ("can not request changes on your own pull request", "REQUEST_CHANGES"),
    ("can not approve your own pull request", "APPROVE"),
)


def refused_review_event_422(response: object) -> str | None:
    """Return the review event a 422 refuses for this account on this pull request.

    Matches GitHub's own messages, case-insensitively, in ``errors[]`` strings
    and in ``message``. Returns ``"REQUEST_CHANGES"`` or ``"APPROVE"``, or
    ``None`` for every other 422.
    """
    payload = _response_json(response)
    if payload is None:
        return None
    texts = [str(payload.get("message") or "")]
    errors = payload.get("errors")
    if isinstance(errors, list):
        texts.extend(error for error in errors if isinstance(error, str))
    for text in texts:
        lowered = text.lower()
        for message, event in _EVENT_NOT_ALLOWED_422_MESSAGES:
            if message in lowered:
                return event
    return None


__all__ = [
    "FINDING_LINE_PROPERTIES",
    "InlineAnchorAdjustment",
    "InlineAnchorIndex",
    "adjust_inline_comment_anchor",
    "append_demoted_inline_comments",
    "build_inline_anchor_index",
    "format_demoted_inline_comment",
    "is_comments_anchor_422_response",
    "parse_comment_422_index",
    "refused_review_event_422",
    "valid_finding_line",
]
