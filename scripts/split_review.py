#!/usr/bin/env python3
"""Review one large pull request in parts and decide on the parts together.

A pull request with more than a thousand changed hunks does not fit one review: the
reviewer runs out of tokens or time, and the coverage gate rightly refuses an approval
for a diff nobody finished reading. This splits the reviewer's own diff into
consecutive line ranges, one review run per range, and combines the evidence packets.

The combined verdict is ``success`` only when every part approved, no part reported a
blocking finding, every part reviewed the same commit and the same diff, every part
read the lines it was given, and no changed line is listed as unread by all of them.
Anything else, including a missing or malformed record, is not an approval.

The parts run with a token that cannot write to pull requests, so GitHub refuses
whatever they try to post. ``verdict`` publishes the findings of all parts as one review.

Commands:
    plan: Write the parts of ``merge-base(base, head)..head`` (needs mergeCraft installed).
    record: Store one review run's packet and result.
    check-part: Exit 1 unless one recorded part read its lines and reached a verdict.
    verdict: Combine the recorded parts, publish one review and write the outputs.

Only ``plan`` imports mergeCraft; the others are standard library only, so they run from
a staged copy on a bare runner.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Final

MIN_PARTS: Final = 2
MAX_PARTS: Final = 20
_BLOCKING: Final = frozenset({"Critical", "Major"})
_SEVERITIES: Final = ("Critical", "Major", "Minor", "Trivial")  # most severe first
# The one way a part may end: GitHub refused its posts, because the token is read-only.
# The Action reports the last refusal, of its run record, as ``infra_error``. That replaces
# whatever the run had concluded, so a part is judged from its packet, which also has to
# show that the Action accepted the verdict and tried to post it.
_REFUSED: Final = re.compile(
    r"Client error '403 Forbidden' for url "
    r"'https://api\.github\.com/repos/[^/\s']+/[^/\s']+/pulls/\d+/reviews'"
)
_PUBLISH_STEP: Final = "orchestrator.publish_review"
_MARKER: Final = "<!-- mergecraft-split-review -->"
_MAX_MESSAGE: Final = 4_000
_MAX_BODY: Final = 60_000
_SHA: Final = re.compile(r"^[0-9a-f]{40}$")

Row = tuple[str, int, int]


class SplitReviewError(Exception):
    """The split review cannot be planned or a record cannot be used."""


# ── plan ─────────────────────────────────────────────────────────────────────


def _git(*args: str) -> str:
    done = subprocess.run(["git", *args], check=False, capture_output=True)
    if done.returncode != 0:
        msg = f"git {args[0]} failed: {done.stderr.decode(errors='replace').strip()}"
        raise SplitReviewError(msg)
    return done.stdout.decode("utf-8", errors="replace")


def cut_lines(
    sizes: list[int], *, files: set[int], hunks: set[int], inside: set[int], parts: int
) -> list[int]:
    """Return the first line (1-based) of each part, at most ``parts`` of them.

    Parts are balanced by size and start at a file, at a hunk, or at a line in ``inside``.
    A file start is preferred, then a hunk start, when the part before it is at least half
    full. A part grows past the balanced size when there is no allowed line to cut at.
    """

    def starts_for(capacity: int) -> list[int]:
        # ``done`` is the size before the current line, ``cut_at`` the size before the part.
        starts, cut_at, done = [1], 0, 0
        last_file, last_hunk, last_any = (1, 0), (1, 0), (1, 0)
        for line, size in enumerate(sizes, start=1):
            if line in files:
                last_file = (line, done)
            if line in hunks:
                last_hunk = (line, done)
            if line in files or line in hunks or line in inside:
                last_any = (line, done)
            if done + size - cut_at > capacity and last_any[0] > starts[-1]:
                cut = last_any
                for candidate in (last_hunk, last_file):
                    if candidate[0] > starts[-1] and (candidate[1] - cut_at) * 2 >= capacity:
                        cut = candidate
                starts.append(cut[0])
                cut_at = cut[1]
            done += size
        return starts

    capacity = max(sum(sizes) // parts, 1)
    while len(starts := starts_for(capacity)) > parts:
        capacity += max(capacity // 50, 1)
    return starts


def plan_parts(diff_text: str, parts: int) -> list[dict[str, Any]]:
    """Split ``diff_text`` into line ranges and name the changed lines in each.

    The changed lines come from the same index the coverage gate uses, so a part's
    ``rows`` compare directly with a packet's unread ranges.

    A read is only proven for added lines, so a hunk that removes lines is never cut: the
    part given its removed lines alone would have nothing to prove it read them.
    """
    from mergecraft.diff import diff_lines
    from mergecraft.evidence.coverage import coverage_universe
    from mergecraft.evidence.diff_coverage import parse_diff_toc

    lines = diff_lines(diff_text, strip_cr=True)
    entries = parse_diff_toc(diff_text)
    universe = coverage_universe(diff_text)
    if not entries or not universe:
        msg = "the pull request has no reviewable diff"
        raise SplitReviewError(msg)
    by_path: dict[str, list[tuple[int, int]]] = {}
    for hunk in universe:
        by_path.setdefault(hunk.path, []).append((hunk.start_line, hunk.end_line))

    added: list[tuple[int, str, int]] = []
    deletions: list[tuple[int, str, int, int]] = []
    hunk_starts: set[int] = set()
    inside: set[int] = set()
    for entry in entries:
        headers = _hunk_headers(lines, entry.diff_start, entry.diff_end)
        ranges = by_path.pop(entry.path, [])
        if len(headers) != len(ranges):
            msg = f"the hunks of {entry.path} could not be matched to the diff"
            raise SplitReviewError(msg)
        # The first hunk stays with its file's header.
        hunk_starts.update(headers[1:])
        added.extend((line, entry.path, new_line) for line, new_line in entry.line_map)
        changed = {new_line for _line, new_line in entry.line_map}
        for position, (header, (start, end)) in enumerate(zip(headers, ranges, strict=True)):
            after = headers[position + 1] if position + 1 < len(headers) else entry.diff_end + 1
            if changed.isdisjoint(range(start, end + 1)):
                deletions.append((header, entry.path, start, end))
            elif not any(line.startswith("-") for line in lines[header : after - 1]):
                inside.update(range(header + 2, after))
    if by_path:
        msg = f"the diff index has no section for {len(by_path)} changed file(s)"
        raise SplitReviewError(msg)

    sizes = [len(line.encode("utf-8")) + 1 for line in lines]
    starts = cut_lines(
        sizes,
        files={entry.diff_start for entry in entries},
        hunks=hunk_starts,
        inside=inside,
        parts=parts,
    )
    planned: list[dict[str, Any]] = []
    for number, first in enumerate(starts, start=1):
        last = starts[number] - 1 if number < len(starts) else len(lines)
        rows: list[list[Any]] = []
        for line, path, new_line in added:
            if first <= line <= last:
                if rows and rows[-1][0] == path and rows[-1][2] == new_line - 1:
                    rows[-1][2] = new_line
                else:
                    rows.append([path, new_line, new_line])
        # A hunk that only deletes has no new line to read. Its part must have opened
        # the file's section of the diff.
        rows.extend(
            [path, start, end] for header, path, start, end in deletions if first <= header <= last
        )
        planned.append({"part": number, "first_line": first, "last_line": last, "rows": rows})
    return planned


def _hunk_headers(lines: list[str], first: int, last: int) -> list[int]:
    """Return the diff lines holding a hunk header, skipping content that looks like one."""
    header = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")
    found: list[int] = []
    old = new = 0
    for number in range(first, last + 1):
        raw = lines[number - 1]
        if old > 0 or new > 0:
            if raw.startswith("+"):
                new -= 1
            elif raw.startswith("-"):
                old -= 1
            elif not raw.startswith("\\"):
                old, new = old - 1, new - 1
            continue
        match = header.match(raw)
        if match is not None:
            found.append(number)
            old, new = (int(count) if count is not None else 1 for count in match.groups())
    return found


def _base_review(base: str) -> Any:
    """Return the ``review`` settings of the pull request's base.

    The Action never takes a pull request's ignore paths from the pull request itself, so
    neither may the plan: it would cover other lines than the parts are shown.
    """
    from mergecraft.analyzers.settings_pin import repo_settings_from_text
    from mergecraft.config.settings import default_settings

    config = ".mergecraft/config.yaml"
    if not _git("ls-tree", "--name-only", base, "--", f":/{config}").strip():
        return default_settings().review
    try:
        return repo_settings_from_text(_git("show", f"{base}:{config}")).review
    except ValueError as error:
        msg = f"{config} at {base} is invalid: {error}"
        raise SplitReviewError(msg) from error


def build_plan(*, base: str, head: str, parts: int) -> dict[str, Any]:
    """Plan the review of ``head`` against ``base`` from the checked-out repository."""
    from mergecraft.config.settings import load_repo_settings
    from mergecraft.evidence.coverage import coverage_universe
    from mergecraft.evidence.diff_coverage import parse_diff_toc
    from mergecraft.review_policy.ignore_paths import build_review_ignore, filter_diff
    from mergecraft.utils.run_bounds import apply_diff_line_budget, resolve_run_bounds

    if not MIN_PARTS <= parts <= MAX_PARTS:
        msg = f"split_parts must be between {MIN_PARTS} and {MAX_PARTS}, got {parts}"
        raise SplitReviewError(msg)
    merge_bases = _git("merge-base", "--all", base, head).split()
    if len(merge_bases) != 1:
        msg = f"expected one merge base for {base} and {head}, found {len(merge_bases)}"
        raise SplitReviewError(msg)
    # The same two steps checkout_pr takes: the merge-base diff, then the ignore paths.
    root = Path(_git("rev-parse", "--show-toplevel").strip())
    settings = load_repo_settings(root=root, load_learnings_files=False)
    ignore = build_review_ignore(input_value=None, review=_base_review(base), source="base_sha")
    filtered = filter_diff(_git("diff", merge_bases[0], head), ignore)
    # checkout_pr then drops whole files from a diff over the line limit. No part could
    # read those, so such a run can never approve: say so before paying for it.
    limit = resolve_run_bounds(settings=settings).max_diff_lines
    _reduced, omission = apply_diff_line_budget(filtered.text, max_lines=limit)
    if omission is not None:
        msg = (
            f"the diff has {omission.original_lines} lines and runBounds.maxDiffLines is {limit}, "
            f"so the reviewers would not be shown {len(omission.omitted_paths)} file(s); "
            "raise the limit or promote less at once"
        )
        raise SplitReviewError(msg)
    return {
        "head_sha": _git("rev-parse", f"{head}^{{commit}}").strip(),
        "merge_base": merge_bases[0],
        "hunks_total": len(coverage_universe(filtered.text)),
        "added_lines_total": sum(entry.line_count for entry in parse_diff_toc(filtered.text)),
        "ignored_paths": filtered.ignored_paths,
        # The new-side lines a review comment can be attached to.
        "hunks": [
            [hunk.path, hunk.start_line, hunk.end_line] for hunk in coverage_universe(filtered.text)
        ],
        "parts": plan_parts(filtered.text, parts),
    }


# ── the recorded parts ───────────────────────────────────────────────────────


def _unread(packet: dict[str, Any]) -> list[Row]:
    """Return the packet's unread ranges, without files excluded by policy."""
    return [
        (str(row["path"]), int(row["start_line"]), int(row["end_line"]))
        for row in packet["coverage"]["uncovered"]
        if row["cause"] != "excluded_generated"
    ]


def _overlap(left: list[Row], right: list[Row]) -> list[Row]:
    """Return the ranges both lists contain."""
    by_path: dict[str, list[tuple[int, int]]] = {}
    for path, start, end in right:
        by_path.setdefault(path, []).append((start, end))
    return [
        (path, max(start, other_start), min(end, other_end))
        for path, start, end in left
        for other_start, other_end in by_path.get(path, [])
        if start <= other_end and other_start <= end
    ]


def _result_problem(record: dict[str, Any]) -> str | None:
    """Say why the run itself did not end as a silent part must, or ``None``."""
    if record.get("outcome") == "success":
        return "the review run published by itself; a part must not be able to"
    try:
        result = json.loads(record.get("result") or "")
        outcome, message = result["outcome"], str(result["error"]["message"])
    except (ValueError, KeyError, TypeError):
        return "the review run failed without a usable result"
    if outcome == "infra_error" and _REFUSED.match(message):
        return None
    return f"the review run ended {outcome}: {message[:300]}"


def _publish_problem(packet: dict[str, Any]) -> str | None:
    """Say why the recorded verdict was not one the Action tried to post, or ``None``.

    A verdict the Action rejected afterwards stays in the packet as the reviewer gave it;
    only this step shows the rejection.
    """
    steps = [call for call in packet["trajectory"]["tool_calls"] if call["tool"] == _PUBLISH_STEP]
    if not steps:
        return "the Action never tried to post the verdict"
    error = str(steps[-1]["error"])
    if steps[-1]["ok"] is False and _REFUSED.match(error.removeprefix("HTTPStatusError: ")):
        return None
    return f"the verdict was not refused by GitHub: {error[:300]}"


def review_part(plan: dict[str, Any], number: int, record: object) -> tuple[list[str], list[str]]:
    """Return ``(unfinished, objections)`` for part ``number``.

    ``unfinished`` says why the part is no complete review of its own lines, so it has to
    run again. ``objections`` are a complete review's reasons not to approve.
    """
    planned = next((part for part in plan["parts"] if part["part"] == number), None)
    if planned is None:
        return ["the plan has no such part"], []
    if not isinstance(record, dict) or record.get("part") != number:
        return ["no record of this part"], []
    unfinished = [problem] if (problem := _result_problem(record)) else []
    objections: list[str] = []
    packet = record.get("packet")
    if not isinstance(packet, dict):
        return [*unfinished, "the review produced no evidence packet"], []
    try:
        coverage = packet["coverage"]
        if packet["reviewed_head_sha"] != plan["head_sha"]:
            unfinished.append(f"it reviewed {packet['reviewed_head_sha']}, not {plan['head_sha']}")
        triage = packet.get("triage")
        if triage is not None and triage["tier"] != "full":
            unfinished.append(f"it was a {triage['tier']} review, not a full one")
        for key in ("hunks_total", "added_lines_total"):
            if coverage[key] != plan[key]:
                unfinished.append(f"its diff has {key}={coverage[key]}, the plan has {plan[key]}")
        if problem := _publish_problem(packet):
            unfinished.append(problem)
        if packet["draft_notes"]:
            unfinished.append("it left draft notes that no verdict carried")
        assigned: list[Row] = [(path, start, end) for path, start, end in planned["rows"]]
        unread = _overlap(assigned, _unread(packet))
        if packet["agent_terminal_verdict"] == "request_changes":
            objections.append("the reviewer requested changes")
        elif packet["agent_terminal_verdict"] != "approve":
            unfinished.append(f"the reviewer's verdict is {packet['agent_terminal_verdict']}")
        if _finding_rows(packet) != packet["findings"]:
            unfinished.append("its findings are malformed")
        blocking = [row for row in _finding_rows(packet) if row["severity"] in _BLOCKING]
        if blocking:
            objections.append(f"{len(blocking)} blocking finding(s)")
        if packet["decision"]["verdict"] not in {"success", "neutral"}:
            objections.append(f"mergeCraft decided {packet['decision']['verdict']}")
    except (KeyError, TypeError, ValueError) as err:
        return [*unfinished, f"its evidence packet is malformed ({type(err).__name__}: {err})"], []
    if unread:
        shown = ", ".join(f"{path}:{start}-{end}" for path, start, end in unread[:5])
        unfinished.append(f"{len(unread)} of its own range(s) were not read ({shown})")
    return unfinished, objections


def combine(
    plan: dict[str, Any], records: dict[int, object], *, change_id: str
) -> tuple[str, list[str]]:
    """Return the combined verdict and the reasons it is not ``success``.

    ``success``: every part finished and approved. ``failure``: every part finished and at
    least one objected. ``neutral``: the review is not complete, so there is no verdict.
    """
    numbers = [part["part"] for part in plan["parts"]]
    if not numbers or numbers != list(range(1, len(numbers) + 1)):
        return "neutral", ["the plan's parts are not numbered 1..n"]
    unfinished: list[str] = []
    objections: list[str] = []
    for number in numbers:
        missing, against = review_part(plan, number, records.get(number))
        unfinished.extend(f"part {number}: {reason}" for reason in missing)
        objections.extend(f"part {number}: {reason}" for reason in against)
    if unfinished:
        return "neutral", [*unfinished, *objections]
    packets = _packets(plan, records)
    if any(packet.get("change_id") != change_id for packet in packets):
        return "neutral", [f"a part reviewed another pull request than {change_id}"]
    # Independent of the plan: a line no part read is in every packet's unread list.
    left = _unread(packets[0])
    for packet in packets[1:]:
        left = _overlap(left, _unread(packet))
    if left:
        shown = ", ".join(f"{path}:{start}-{end}" for path, start, end in left[:5])
        return "neutral", [f"{len(left)} range(s) were read by no part ({shown})"]
    return ("failure", objections) if objections else ("success", [])


def _packets(plan: dict[str, Any], records: dict[int, object]) -> list[dict[str, Any]]:
    """Return the packets that exist, in part order."""
    found = (records.get(part["part"]) for part in plan["parts"])
    return [
        record["packet"]
        for record in found
        if isinstance(record, dict) and isinstance(record.get("packet"), dict)
    ]


# ── the one published review ─────────────────────────────────────────────────


def _plain(text: object) -> str:
    """Return reviewer text that cannot notify anyone or hide itself in a comment."""
    safe = str(text).strip().replace("<!--", "&lt;!--").replace("@", "@\u200b")
    return safe if len(safe) <= _MAX_MESSAGE else f"{safe[:_MAX_MESSAGE]}… (cut)"


def _code(text: object) -> str:
    """Return a path as one code span that its own characters cannot end."""
    return f"`{_one_line(_plain(text)).replace('`', chr(39))}`"


def _is_finding(row: object) -> bool:
    return (
        isinstance(row, dict)
        and row.get("severity") in _SEVERITIES
        and all(isinstance(row.get(key), int | None) for key in ("start_line", "end_line"))
    )


def _finding_rows(packet: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the well-formed findings. A part that has any other is not finished."""
    rows = packet.get("findings")
    return [row for row in rows if _is_finding(row)] if isinstance(rows, list) else []


def merged_findings(packets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return every finding once, most severe first.

    Each part runs the analyzers on the whole pull request, so the same finding arrives
    up to once per part.
    """
    unique: dict[tuple[str, object, str], dict[str, Any]] = {}
    for packet in packets:
        for row in _finding_rows(packet):
            key = (str(row.get("path")), row.get("start_line"), str(row.get("message")).strip())
            unique.setdefault(key, row)

    def rank(row: dict[str, Any]) -> tuple[int, str, int]:
        return _SEVERITIES.index(row["severity"]), str(row.get("path")), row.get("start_line") or 0

    return sorted(unique.values(), key=rank)


def _comment_line(row: dict[str, Any], hunks: list[list[Any]]) -> int | None:
    """Return the line a comment on ``row`` can be attached to, or ``None``."""
    for line in (row.get("end_line"), row.get("start_line")):
        if isinstance(line, int) and any(
            path == row.get("path") and start <= line <= end for path, start, end in hunks
        ):
            return line
    return None


def render_review(
    plan: dict[str, Any], packets: list[dict[str, Any]], verdict: str, reasons: list[str]
) -> dict[str, Any]:
    """Return the GitHub request for the single review of all parts.

    A finding on a changed line becomes one inline comment; the others are listed in the
    body. The event is always ``COMMENT``: the required check carries the verdict.
    """
    words = {"success": "approved", "failure": "changes requested", "neutral": "not complete"}
    findings = merged_findings(packets)
    comments: list[dict[str, Any]] = []
    listed: list[str] = []
    for row in findings:
        text = f"**{_plain(row.get('severity'))}** · {_plain(row.get('message'))}"
        if row.get("remediation"):
            text += f"\n\n**Suggested fix:** {_plain(row['remediation'])}"
        line = _comment_line(row, plan["hunks"]) if row.get("source") == "agent" else None
        if line is not None:
            comments.append({"path": row["path"], "line": line, "side": "RIGHT", "body": text})
            continue
        where = str(row.get("path") or "the pull request")
        if row.get("start_line"):
            where += f":{row['start_line']}"
        listed.append(f"- {_code(where)} {_one_line(text)}")
    body = [
        _MARKER,
        f"### mergeCraft split review: {words[verdict]}",
        "",
        f"{plan['hunks_total']} changed hunks on `{plan['head_sha'][:12]}`, reviewed in "
        f"{len(plan['parts'])} parts and combined here. {len(findings)} finding(s), "
        f"{len(comments)} of them commented inline.",
        "",
        "No single reviewer saw the whole change at once.",
    ]
    if plan.get("ignored_paths"):
        ignored = ", ".join(_code(path) for path in plan["ignored_paths"][:20])
        body.append(f"Left out by the review ignore paths: {ignored}.")
    if reasons:
        body.extend(["", "**Why it is not an approval**", ""])
        body.extend(f"- {_plain(_one_line(reason))}" for reason in reasons)
    if listed:
        body.extend(["", "**Findings without an inline comment**", "", *listed])
    text = "\n".join(body)
    return {
        "commit_id": plan["head_sha"],
        "event": "COMMENT",
        "body": _cut(text, _MAX_BODY),
        "comments": comments,
    }


def _cut(text: str, limit: int) -> str:
    """Return ``text``, shortened with a note when it is longer than ``limit``."""
    note = "\n\n… (cut; the run's artifacts hold every finding)"
    return text if len(text) <= limit else text[: max(0, limit - len(note))] + note


def _inline_as_text(review: dict[str, Any]) -> dict[str, Any]:
    """Return ``review`` with its inline comments moved into the body.

    When both do not fit, the body is shortened to a quarter of the room and every
    finding to an equal share of the rest, so no finding is lost to the others.
    """
    share = (_MAX_BODY * 3 // 4 - 100) // max(1, len(review["comments"])) - 1
    rows = []
    for comment in review["comments"]:
        where = _code(f"{comment['path']}:{comment['line']}")
        rows.append(f"- {where} {_one_line(comment['body'])}")
    if sum(len(row) + 1 for row in rows) > _MAX_BODY * 3 // 4 - 100:
        rows = [row if len(row) <= share else f"{row[: share - 1]}…" for row in rows]
    inline = "\n".join(["", "", "**Inline findings**", "", *rows])
    body = _cut(review["body"], _MAX_BODY - len(inline))
    return {**review, "body": _cut(body + inline, _MAX_BODY), "comments": []}


def publish_review(review: dict[str, Any], *, repo: str, pull_number: int) -> None:
    """Post the review, or raise. Retried once without inline comments.

    GitHub refuses a whole review when it cannot place one inline comment (HTTP 422).
    Nothing was created then, so the second attempt is still the only review.
    """
    attempts = [review, _inline_as_text(review)] if review["comments"] else [review]
    error = ""
    for attempt in attempts:
        done = subprocess.run(
            ["gh", "api", f"repos/{repo}/pulls/{pull_number}/reviews", "--input", "-"],
            input=json.dumps(attempt),
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
        if done.returncode == 0:
            return
        error = done.stderr.strip()
        if "HTTP 422" not in error:
            break
    msg = f"the combined review could not be published: {error[:300]}"
    raise SplitReviewError(msg)


# ── command line ─────────────────────────────────────────────────────────────


def _load(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _load_plan(path: Path, *, head: str) -> dict[str, Any]:
    plan = _load(path)
    if not isinstance(plan, dict) or not isinstance(plan.get("parts"), list):
        msg = f"no usable plan at {path}"
        raise SplitReviewError(msg)
    if not _SHA.match(head) or plan.get("head_sha") != head:
        msg = f"the plan is for {plan.get('head_sha')}, not {head}"
        raise SplitReviewError(msg)
    return plan


def _append(variable: str, text: str) -> None:
    if target := os.environ.get(variable):
        with Path(target).open("a", encoding="utf-8") as handle:
            handle.write(text)


def _cmd_plan(args: argparse.Namespace) -> int:
    plan = build_plan(base=args.base, head=args.head, parts=args.parts)
    Path(args.out).write_text(json.dumps(plan), encoding="utf-8")
    matrix = [
        {key: part[key] for key in ("part", "first_line", "last_line")} for part in plan["parts"]
    ]
    run = [part for part in matrix if not args.only or part["part"] == int(args.only)]
    if not run:
        msg = f"there is no part {args.only}; the plan has {len(matrix)} parts"
        raise SplitReviewError(msg)
    _append("GITHUB_OUTPUT", f"matrix={json.dumps(run)}\ntotal={len(matrix)}\n")
    print(f"{plan['hunks_total']} hunks on {plan['head_sha']} in {len(matrix)} parts")
    for part in matrix:
        print(f"  part {part['part']}: diff lines {part['first_line']}-{part['last_line']}")
    return 0


def _cmd_record(args: argparse.Namespace) -> int:
    record = {
        "part": args.part,
        "outcome": os.environ.get("PART_OUTCOME", ""),
        "result": os.environ.get("PART_RESULT", ""),
        "packet": _load(Path(args.packet)) if args.packet else None,
    }
    Path(args.out).write_text(json.dumps(record), encoding="utf-8")
    return 0


def _cmd_check_part(args: argparse.Namespace) -> int:
    """Fail an unfinished part only: one that objects is complete, and must not be rerun."""
    plan = _load_plan(Path(args.plan), head=args.head)
    unfinished, objections = review_part(plan, args.part, _load(Path(args.record)))
    for problem in unfinished:
        print(f"::error title=mergecraft split review part {args.part}::{_annotation(problem)}")
    for problem in objections:
        print(f"::warning title=mergecraft split review part {args.part}::{_annotation(problem)}")
    if not unfinished:
        print(f"part {args.part} read all its lines and reached a verdict")
    return 1 if unfinished else 0


def _cmd_verdict(args: argparse.Namespace) -> int:
    """Publish one review for a complete run, then write the outputs the gate reads.

    An incomplete run publishes nothing: its failed parts can be repeated, and the review
    is posted once they are done. The outputs come last, so a review that could not be
    published leaves the gate without a verdict.
    """
    plan = _load_plan(Path(args.plan), head=args.head)
    records: dict[int, object] = {
        part["part"]: _load(Path(args.records) / f"part-{part['part']}.json")
        for part in plan["parts"]
    }
    verdict, reasons = combine(plan, records, change_id=f"{args.repo}#{args.pr}")
    if args.parts_result != "success":
        verdict = "neutral"
        reasons.insert(0, f"not every part finished ({args.parts_result or 'no result'})")
    review = render_review(plan, _packets(plan, records), verdict, reasons)
    _append("GITHUB_STEP_SUMMARY", _inline_as_text(review)["body"] + "\n")
    for reason in reasons:
        print(f"::error title=mergecraft split review::{_annotation(reason)}")
    print(f"combined verdict: {verdict}")
    if verdict != "neutral":
        publish_review(review, repo=args.repo, pull_number=args.pr)
    _append("GITHUB_OUTPUT", f"approval_verdict={verdict}\napproval_head_sha={plan['head_sha']}\n")
    return 0 if verdict == "success" else 1


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _annotation(text: str) -> str:
    """Return ``text`` as the message of a workflow command, with no escape of its own."""
    return _one_line(text).replace("%", "%25")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Review one pull request in parts.")
    commands = parser.add_subparsers(required=True)
    plan = commands.add_parser("plan")
    plan.add_argument("--base", required=True)
    plan.add_argument("--head", required=True)
    plan.add_argument("--parts", required=True, type=int)
    plan.add_argument("--only", default="", help="run this part alone, as a trial")
    plan.add_argument("--out", required=True)
    plan.set_defaults(run=_cmd_plan)
    record = commands.add_parser("record")
    record.add_argument("--part", required=True, type=int)
    record.add_argument("--packet", default="")
    record.add_argument("--out", required=True)
    record.set_defaults(run=_cmd_record)
    check = commands.add_parser("check-part")
    check.add_argument("--plan", required=True)
    check.add_argument("--head", required=True)
    check.add_argument("--part", required=True, type=int)
    check.add_argument("--record", required=True)
    check.set_defaults(run=_cmd_check_part)
    verdict = commands.add_parser("verdict")
    verdict.add_argument("--plan", required=True)
    verdict.add_argument("--head", required=True)
    verdict.add_argument("--records", required=True)
    verdict.add_argument("--parts-result", required=True)
    verdict.add_argument("--repo", required=True)
    verdict.add_argument("--pr", required=True, type=int)
    verdict.set_defaults(run=_cmd_verdict)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        code: int = args.run(args)
    except SplitReviewError as err:
        print(f"::error title=mergecraft split review::{_annotation(str(err))}", file=sys.stderr)
        return 1
    return code


if __name__ == "__main__":
    raise SystemExit(main())
