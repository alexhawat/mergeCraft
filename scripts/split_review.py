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

Commands:
    plan: Write the parts of ``merge-base(base, head)..head`` (needs mergeCraft installed).
    record: Store one review run's packet and result.
    check-part: Exit 1 unless one recorded part approved and read its lines.
    verdict: Combine the recorded parts and write the approval outputs.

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
# The one reason a part may end inconclusive: it did not read the other parts' lines.
# Coverage is the last gate the Action applies, so this reason also says that every
# earlier gate (setup, verdict, publication) passed.
_COVERAGE_REASON: Final = re.compile(r"^Coverage: \d+/\d+ hunks, \d+ uncovered → inconclusive ")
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


def cut_lines(sizes: list[int], files: set[int], hunks: set[int], parts: int) -> list[int]:
    """Return the first line (1-based) of each part, at most ``parts`` of them.

    Parts are balanced by size. A part ends before a file when that leaves it at least
    half full, else before a hunk, else at the line where it is full.
    """

    def starts_for(capacity: int) -> list[int]:
        # ``done`` is the size before the current line, ``cut_at`` the size before the part.
        starts, cut_at, done = [1], 0, 0
        last_file, last_hunk = (1, 0), (1, 0)
        for line, size in enumerate(sizes, start=1):
            if line in files:
                last_file = (line, done)
            if line in hunks:
                last_hunk = (line, done)
            if done + size - cut_at > capacity and line > starts[-1]:
                cut = (line, done)
                for candidate in (last_hunk, last_file):
                    if candidate[0] > starts[-1] and (candidate[1] - cut_at) * 2 >= capacity:
                        cut = candidate
                starts.append(cut[0])
                cut_at = cut[1]
            done += size
        return starts

    total = sum(sizes)
    capacity = max(total // parts, 1)
    while len(starts := starts_for(capacity)) > parts:
        capacity += max(capacity // 50, 1)
    return starts


def plan_parts(diff_text: str, parts: int) -> list[dict[str, Any]]:
    """Split ``diff_text`` into line ranges and name the changed lines in each.

    The changed lines come from the same index the coverage gate uses, so a part's
    ``rows`` compare directly with a packet's unread ranges.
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
    deletions: list[tuple[int, int, str, int, int]] = []
    hunk_starts: set[int] = set()
    for entry in entries:
        headers = _hunk_headers(lines, entry.diff_start, entry.diff_end)
        ranges = by_path.pop(entry.path, [])
        if len(headers) != len(ranges):
            msg = f"the hunks of {entry.path} could not be matched to the diff"
            raise SplitReviewError(msg)
        hunk_starts.update(headers)
        added.extend((line, entry.path, new_line) for line, new_line in entry.line_map)
        changed = {new_line for _line, new_line in entry.line_map}
        for position, (header, (start, end)) in enumerate(zip(headers, ranges, strict=True)):
            if changed.isdisjoint(range(start, end + 1)):
                after = headers[position + 1] if position + 1 < len(headers) else entry.diff_end + 1
                deletions.append((header, after - 1, entry.path, start, end))
    if by_path:
        msg = f"the diff index has no section for {len(by_path)} changed file(s)"
        raise SplitReviewError(msg)

    sizes = [len(line.encode("utf-8")) + 1 for line in lines]
    starts = cut_lines(sizes, {entry.diff_start for entry in entries}, hunk_starts, parts)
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
        # A hunk that only deletes has no new line to read. Each part that shows
        # some of it must have opened the file's section of the diff.
        rows.extend(
            [path, start, end]
            for top, bottom, path, start, end in deletions
            if top <= last and first <= bottom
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


def build_plan(*, base: str, head: str, parts: int) -> dict[str, Any]:
    """Plan the review of ``head`` against ``base`` from the checked-out repository."""
    from mergecraft.config.settings import load_repo_settings
    from mergecraft.evidence.coverage import coverage_universe
    from mergecraft.evidence.diff_coverage import parse_diff_toc
    from mergecraft.review_policy.ignore_paths import build_review_ignore, filter_diff

    if not MIN_PARTS <= parts <= MAX_PARTS:
        msg = f"split_parts must be between {MIN_PARTS} and {MAX_PARTS}, got {parts}"
        raise SplitReviewError(msg)
    merge_bases = _git("merge-base", "--all", base, head).split()
    if len(merge_bases) != 1:
        msg = f"expected one merge base for {base} and {head}, found {len(merge_bases)}"
        raise SplitReviewError(msg)
    # The same two steps checkout_pr takes: the merge-base diff, then the ignore paths.
    root = Path(_git("rev-parse", "--show-toplevel").strip())
    review = load_repo_settings(root=root, load_learnings_files=False).review
    ignore = build_review_ignore(input_value=None, review=review, source="run_start_snapshot")
    filtered = filter_diff(_git("diff", merge_bases[0], head), ignore)
    return {
        "head_sha": _git("rev-parse", f"{head}^{{commit}}").strip(),
        "merge_base": merge_bases[0],
        "hunks_total": len(coverage_universe(filtered.text)),
        "added_lines_total": sum(entry.line_count for entry in parse_diff_toc(filtered.text)),
        "ignored_paths": filtered.ignored_paths,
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
    """Say why the run itself did not end well, or ``None``."""
    if record.get("outcome") == "success":
        return None
    try:
        result = json.loads(record.get("result") or "")
        outcome, message = result["outcome"], str(result["error"]["message"])
    except (ValueError, KeyError, TypeError):
        return "the review run failed without a usable result"
    if outcome == "inconclusive" and _COVERAGE_REASON.match(message):
        return None
    return f"the review run ended {outcome}: {message[:300]}"


def part_problems(plan: dict[str, Any], number: int, record: object) -> list[str]:
    """Return every reason part ``number`` is not an approval of its own lines."""
    planned = next((part for part in plan["parts"] if part["part"] == number), None)
    if planned is None:
        return ["the plan has no such part"]
    if not isinstance(record, dict) or record.get("part") != number:
        return ["no record of this part"]
    problems = [problem] if (problem := _result_problem(record)) else []
    packet = record.get("packet")
    if not isinstance(packet, dict):
        return [*problems, "the review produced no evidence packet"]
    try:
        coverage = packet["coverage"]
        if packet["reviewed_head_sha"] != plan["head_sha"]:
            problems.append(f"it reviewed {packet['reviewed_head_sha']}, not {plan['head_sha']}")
        if packet["agent_terminal_verdict"] != "approve":
            problems.append(f"the reviewer's verdict is {packet['agent_terminal_verdict']}")
        if packet["decision"]["verdict"] not in {"success", "neutral"}:
            problems.append(f"mergeCraft decided {packet['decision']['verdict']}")
        triage = packet.get("triage")
        if triage is not None and triage["tier"] != "full":
            problems.append(f"it was a {triage['tier']} review, not a full one")
        blocking = [row for row in packet["findings"] if row["severity"] in _BLOCKING]
        if blocking:
            problems.append(f"{len(blocking)} blocking finding(s)")
        for key in ("hunks_total", "added_lines_total"):
            if coverage[key] != plan[key]:
                problems.append(f"its diff has {key}={coverage[key]}, the plan has {plan[key]}")
        assigned: list[Row] = [(path, start, end) for path, start, end in planned["rows"]]
        unread = _overlap(assigned, _unread(packet))
    except (KeyError, TypeError, ValueError) as err:
        return [*problems, f"its evidence packet is malformed ({type(err).__name__}: {err})"]
    if unread:
        shown = ", ".join(f"{path}:{start}-{end}" for path, start, end in unread[:5])
        problems.append(f"{len(unread)} of its own range(s) were not read ({shown})")
    return problems


def combine(
    plan: dict[str, Any], records: dict[int, object], *, parts_result: str
) -> tuple[str, list[str]]:
    """Return the combined verdict and the reasons it is not ``success``."""
    numbers = [part["part"] for part in plan["parts"]]
    reasons: list[str] = []
    if not numbers or numbers != list(range(1, len(numbers) + 1)):
        reasons.append("the plan's parts are not numbered 1..n")
    if parts_result != "success":
        reasons.append(f"the part reviews did not all succeed ({parts_result or 'no result'})")
    for number in numbers:
        reasons.extend(
            f"part {number}: {problem}"
            for problem in part_problems(plan, number, records.get(number))
        )
    if reasons:
        return "neutral", reasons
    # Independent of the plan: a line no part read is in every packet's unread list.
    packets = [record["packet"] for record in records.values() if isinstance(record, dict)]
    if len({str(packet.get("change_id")) for packet in packets}) != 1:
        return "neutral", ["the parts reviewed different pull requests"]
    left = _unread(packets[0])
    for packet in packets[1:]:
        left = _overlap(left, _unread(packet))
    if left:
        shown = ", ".join(f"{path}:{start}-{end}" for path, start, end in left[:5])
        return "neutral", [f"{len(left)} range(s) were read by no part ({shown})"]
    return "success", []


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
    _append("GITHUB_OUTPUT", f"matrix={json.dumps(matrix)}\ntotal={len(matrix)}\n")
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
    plan = _load_plan(Path(args.plan), head=args.head)
    problems = part_problems(plan, args.part, _load(Path(args.record)))
    for problem in problems:
        print(f"::error title=mergecraft split review part {args.part}::{_one_line(problem)}")
    if not problems:
        print(f"part {args.part} approved and read all its lines")
    return 1 if problems else 0


def _cmd_verdict(args: argparse.Namespace) -> int:
    plan = _load_plan(Path(args.plan), head=args.head)
    records = {
        part["part"]: _load(Path(args.records) / f"part-{part['part']}.json")
        for part in plan["parts"]
    }
    verdict, reasons = combine(plan, records, parts_result=args.parts_result)
    _append("GITHUB_OUTPUT", f"approval_verdict={verdict}\napproval_head_sha={plan['head_sha']}\n")
    summary = [
        "### mergecraft split review",
        "",
        f"Verdict: **{verdict}** on `{plan['head_sha']}`, "
        f"{plan['hunks_total']} hunks in {len(plan['parts'])} parts.",
        "",
        "Each part was reviewed on its own, so no reviewer saw the whole change at once.",
    ]
    if plan.get("ignored_paths"):
        ignored = ", ".join(f"`{path}`" for path in plan["ignored_paths"][:20])
        summary.append(f"Left out by the review ignore paths: {ignored}.")
    summary.extend(f"- {_one_line(reason)}" for reason in reasons)
    _append("GITHUB_STEP_SUMMARY", "\n".join(summary) + "\n")
    for reason in reasons:
        print(f"::error title=mergecraft split review::{_one_line(reason)}")
    print(f"combined verdict: {verdict}")
    return 0 if verdict == "success" else 1


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Review one pull request in parts.")
    commands = parser.add_subparsers(required=True)
    plan = commands.add_parser("plan")
    plan.add_argument("--base", required=True)
    plan.add_argument("--head", required=True)
    plan.add_argument("--parts", required=True, type=int)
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
    verdict.set_defaults(run=_cmd_verdict)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        code: int = args.run(args)
    except SplitReviewError as err:
        print(f"::error title=mergecraft split review::{_one_line(str(err))}", file=sys.stderr)
        return 1
    return code


if __name__ == "__main__":
    raise SystemExit(main())
