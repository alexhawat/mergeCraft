"""A split review approves only what its parts approved and read between them.

``scripts/split_review.py`` cuts the reviewer's diff into parts and combines their
evidence packets into the verdict behind the required ``mergecraft review`` check. The
packets here are built with the product's own coverage accounting, so a change in how
reads are counted breaks these tests instead of the gate.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from itertools import pairwise
from pathlib import Path
from typing import Any

import httpx
import pytest

import mergecraft.main as main_mod
from mergecraft.action import review_finalize
from mergecraft.action.review_dispatch import _payload_to_ctx
from mergecraft.agents.shared import AgentResult
from mergecraft.cli.gha_cmd import _structured_failure_result
from mergecraft.config.settings import RepoSettings
from mergecraft.evidence.coverage import account_coverage, coverage_universe
from mergecraft.evidence.diff_coverage import compute_diff_coverage, parse_diff_toc
from mergecraft.evidence.trajectory import ToolCallRecord
from mergecraft.utils.payload import JsonPayload, resolve_payload, resolve_prompt_input
from scripts import split_review
from tests.ci.workflow_support import REPO_ROOT, job, load_workflow, workflow_on
from tests.support.publication import (
    RecordingReviewGitHub,
    publication_ctx,
    run_ctx_for,
    submit_verdict,
)

_HEAD = "a" * 40
_OTHER = "b" * 40
_CHANGE = "o/r#1"
_DIFF_PATH = "/work/pr.diff"
_REFUSED = (
    "Client error '403 Forbidden' for url 'https://api.github.com/repos/o/r/pulls/1/reviews'\n"
    "For more information check: https://developer.mozilla.org/"
)
_SCRIPT = REPO_ROOT / "scripts" / "split_review.py"
_WORKFLOW = "mergecraft.yml"


def _added(path: str, count: int, *, start: int = 1) -> str:
    body = "".join(f"+line {number}\n" for number in range(count))
    return (
        f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
        f"@@ -{start - 1 or 0},0 +{start},{count} @@\n{body}"
    )


_DELETED_FILE = (
    "diff --git a/gone.py b/gone.py\ndeleted file mode 100644\n--- a/gone.py\n+++ /dev/null\n"
    "@@ -1,3 +0,0 @@\n-one\n-two\n-three\n"
)
# A context-only tail and a removed line that looks like a hunk header.
_MIXED = (
    "diff --git a/mix.py b/mix.py\n--- a/mix.py\n+++ b/mix.py\n"
    "@@ -1,3 +1,3 @@\n keep\n-old\n+new\n keep\n"
    "@@ -10,3 +10,2 @@\n keep\n-@@ -1,1 +1,1 @@\n keep\n"
)
_DIFF = _added("a.py", 60) + _DELETED_FILE + _MIXED + _added("b.py", 200) + _added("c.py", 30)


def _plan(diff: str = _DIFF, parts: int = 4) -> dict[str, Any]:
    return {
        "head_sha": _HEAD,
        "hunks_total": len(coverage_universe(diff)),
        "added_lines_total": sum(entry.line_count for entry in parse_diff_toc(diff)),
        "ignored_paths": [],
        "hunks": [[h.path, h.start_line, h.end_line] for h in coverage_universe(diff)],
        "parts": split_review.plan_parts(diff, parts),
    }


def _publish_step(error: str | None, *, ok: bool = False) -> dict[str, Any]:
    return {"tool": "orchestrator.publish_review", "ok": ok, "error": error}


def _record(
    part: dict[str, Any],
    *,
    first: int | None = None,
    last: int | None = None,
    ranges: list[list[int]] | None = None,
    diff: str = _DIFF,
) -> Any:
    """Return what a run records after reading ``ranges``, or diff lines ``first``..``last``."""
    spans = ranges or [[first or int(part["first_line"]), last or int(part["last_line"])]]
    reads = [
        ToolCallRecord(
            sequence=number,
            tool="read",
            signature=f"read:{number}",
            intent="read",
            ok=True,
            paths=[],
            diff_read_path=_DIFF_PATH,
            diff_read=(start, end),
        )
        for number, (start, end) in enumerate(spans, start=1)
    ]
    seen = compute_diff_coverage(diff, reads, diff_path=_DIFF_PATH)
    coverage = account_coverage(
        authoritative_diff=diff,
        covered_lines={
            file.path: [(item.start, item.end) for item in file.covered] for file in seen.files
        },
        section_read_paths={file.path for file in seen.files if file.section_read},
        reads_observed=seen.observed,
        added_lines=(seen.covered_lines, seen.total_lines),
    )
    return {
        "part": part["part"],
        "outcome": "failure",
        "result": json.dumps({"outcome": "infra_error", "error": {"message": _REFUSED}}),
        "packet": {
            "change_id": _CHANGE,
            "reviewed_head_sha": _HEAD,
            "agent_terminal_verdict": "approve",
            "decision": {"verdict": "neutral"},
            "triage": {"tier": "full"},
            "findings": [],
            "draft_notes": [],
            "trajectory": {"tool_calls": [_publish_step(f"HTTPStatusError: {_REFUSED}")]},
            "coverage": coverage.model_dump(mode="json"),
        },
    }


def _records(plan: dict[str, Any]) -> dict[int, Any]:
    return {part["part"]: _record(part) for part in plan["parts"]}


def _verdict(plan: dict[str, Any], records: dict[int, Any]) -> tuple[str, str]:
    verdict, reasons = split_review.combine(plan, records, change_id=_CHANGE)
    return verdict, "\n".join(reasons)


def test_the_parts_cover_every_diff_line_once_and_every_changed_line() -> None:
    plan = _plan()
    parts = plan["parts"]
    assert len(parts) == 4
    assert parts[0]["first_line"] == 1
    assert parts[-1]["last_line"] == len(_DIFF.splitlines())
    gaps = [after["first_line"] - before["last_line"] for before, after in pairwise(parts)]
    assert gaps == [1, 1, 1]
    planned = {
        (path, line)
        for part in parts
        for path, start, end in part["rows"]
        for line in range(start, end + 1)
    }
    added = {(entry.path, line) for entry in parse_diff_toc(_DIFF) for _, line in entry.line_map}
    assert added <= planned
    unassigned = [
        hunk
        for hunk in coverage_universe(_DIFF)
        if not any(
            (hunk.path, line) in planned for line in range(hunk.start_line, hunk.end_line + 1)
        )
    ]
    assert unassigned == []


def test_parts_are_balanced_and_prefer_file_boundaries() -> None:
    diff = "".join(_added(f"f{number}.py", 50) for number in range(8))
    starts = {entry.diff_start for entry in parse_diff_toc(diff)}
    parts = split_review.plan_parts(diff, 4)
    assert [part["first_line"] in starts for part in parts] == [True] * 4
    sizes = [part["last_line"] - part["first_line"] for part in parts]
    assert max(sizes) == min(sizes)


@pytest.mark.xfail(reason="green after W2: split only between hunks", strict=False)
def test_a_hunk_that_removes_lines_is_never_cut() -> None:
    """A part given only removed lines would have nothing that proves it read them."""
    mixed = (
        "diff --git a/big.py b/big.py\n--- a/big.py\n+++ b/big.py\n@@ -1,300 +1,100 @@\n"
        + "".join(f"-old {number}\n" for number in range(300))
        + "".join(f"+new {number}\n" for number in range(100))
    )
    removed = (
        "diff --git a/cut.py b/cut.py\n--- a/cut.py\n+++ b/cut.py\n@@ -1,300 +0,0 @@\n"
        + "".join(f"-old {number}\n" for number in range(300))
    )
    diff = _added("a.py", 20) + mixed + removed + _added("b.py", 300)
    sections = {entry.path: entry for entry in parse_diff_toc(diff)}
    firsts = [part["first_line"] for part in split_review.plan_parts(diff, 12)]
    whole = [
        (sections[path].diff_start, sections[path].diff_end)
        for path in ("big.py", "cut.py", "b.py")
    ]
    assert [line for line in firsts for start, end in whole if start < line <= end] == []
    assert [line for line in firsts if line in {start for start, _end in whole}] == firsts


def test_every_part_reading_its_own_lines_is_an_approval() -> None:
    plan = _plan()
    records = _records(plan)
    assert all(not record["packet"]["coverage"]["complete"] for record in records.values())
    assert _verdict(plan, records) == ("success", "")


@pytest.mark.parametrize("part", [1, 2, 3, 4])
def test_one_unread_added_line_in_any_part_is_not_an_approval(part: int) -> None:
    plan = _plan()
    records = _records(plan)
    planned = plan["parts"][part - 1]
    final = max(
        line
        for entry in parse_diff_toc(_DIFF)
        for line, _ in entry.line_map
        if planned["first_line"] <= line <= planned["last_line"]
    )
    records[part] = _record(planned, last=final - 1)
    verdict, reasons = _verdict(plan, records)
    assert verdict == "neutral"
    assert f"part {part}: " in reasons
    assert "not read" in reasons


def test_an_unread_deletion_is_not_an_approval() -> None:
    plan = _plan()
    part = next(p for p in plan["parts"] if any(row[0] == "gone.py" for row in p["rows"]))
    records = _records(plan)
    rows = records[part["part"]]["packet"]["coverage"]["uncovered"]
    hunk = next(hunk for hunk in coverage_universe(_DIFF) if hunk.path == "gone.py")
    rows.append(
        {
            "path": "gone.py",
            "start_line": hunk.start_line,
            "end_line": hunk.end_line,
            "cause": "not_observed",
        }
    )
    verdict, reasons = _verdict(plan, records)
    assert verdict == "neutral"
    assert "gone.py" in reasons


def test_a_line_no_part_read_fails_even_when_the_plan_forgot_it() -> None:
    plan = _plan()
    records = _records(plan)
    last = plan["parts"][-1]
    records[last["part"]] = _record(last, last=last["last_line"] - 1)
    last["rows"] = []
    verdict, reasons = _verdict(plan, records)
    assert verdict == "neutral"
    assert "read by no part" in reasons


def _set(record: dict[str, Any], path: str, value: object) -> None:
    *parents, leaf = path.split(".")
    for key in parents:
        record = record[key]
    record[leaf] = value


@pytest.mark.parametrize(
    ("path", "value", "verdict", "reason"),
    [
        ("packet.agent_terminal_verdict", "request_changes", "failure", "requested changes"),
        ("packet.decision", {"verdict": "failure"}, "failure", "decided failure"),
        ("packet.findings", [{"severity": "Major"}], "failure", "blocking finding"),
        ("packet.findings", [{"severity": "Critical"}], "failure", "blocking finding"),
        ("packet.agent_terminal_verdict", None, "neutral", "verdict is None"),
        ("packet.draft_notes", [{"severity": "Minor"}], "neutral", "draft notes"),
        ("packet.reviewed_head_sha", _OTHER, "neutral", f"reviewed {_OTHER}"),
        ("packet.triage", {"tier": "lite"}, "neutral", "lite review"),
        ("packet.trajectory", {"tool_calls": []}, "neutral", "never tried to post"),
        (
            "packet.trajectory",
            {"tool_calls": [_publish_step("the recorded submission was rejected")]},
            "neutral",
            "submission was rejected",
        ),
        (
            "packet.trajectory",
            {"tool_calls": [_publish_step(None, ok=True)]},
            "neutral",
            "not refused by GitHub",
        ),
        ("packet.trajectory", None, "neutral", "malformed"),
        ("packet.coverage.hunks_total", 3, "neutral", "hunks_total=3"),
        ("packet.coverage.added_lines_total", None, "neutral", "added_lines_total=None"),
        ("packet.coverage", None, "neutral", "malformed"),
        ("packet.change_id", "o/r#2", "neutral", "another pull request"),
        ("packet", None, "neutral", "no evidence packet"),
        ("part", 9, "neutral", "no record"),
        ("outcome", "success", "neutral", "published by itself"),
        ("result", "", "neutral", "without a usable result"),
        (
            "result",
            json.dumps({"outcome": "inconclusive", "error": {"message": "token budget reached"}}),
            "neutral",
            "token budget reached",
        ),
        (
            "result",
            json.dumps({"outcome": "infra_error", "error": {"message": "provider 403 Forbidden"}}),
            "neutral",
            "ended infra_error",
        ),
    ],
)
def test_anything_but_a_clean_approval_of_a_part_fails(
    path: str, value: object, verdict: str, reason: str
) -> None:
    plan = _plan()
    records = _records(plan)
    _set(records[2], path, value)
    found, reasons = _verdict(plan, records)
    assert found == verdict
    assert reason in reasons


def test_an_objection_does_not_hide_an_unfinished_part() -> None:
    plan = _plan()
    records = _records(plan)
    records[1]["packet"]["agent_terminal_verdict"] = "request_changes"
    del records[3]
    verdict, reasons = _verdict(plan, records)
    assert verdict == "neutral"
    assert "part 1: the reviewer requested changes" in reasons


def test_a_minor_finding_does_not_block() -> None:
    plan = _plan()
    records = _records(plan)
    records[1]["packet"]["findings"] = [{"severity": "Minor"}]
    assert _verdict(plan, records) == ("success", "")


def test_a_missing_part_fails_the_verdict() -> None:
    plan = _plan()
    records = _records(plan)
    del records[3]
    assert _verdict(plan, records) == ("neutral", "part 3: no record of this part")


def _load(path: str) -> dict[str, Any]:
    packet: dict[str, Any] = json.loads(Path(path).read_text(encoding="utf-8"))
    return packet


class _ReadOnlyGitHub(RecordingReviewGitHub):
    """GitHub as a part's token sees it: every review write is refused."""

    async def create_review(
        self, owner: str, repo: str, pull_number: int, **payload: Any
    ) -> dict[str, Any]:
        del payload
        url = f"https://api.github.com/repos/{owner}/{repo}/pulls/{pull_number}/reviews"
        response = httpx.Response(403, request=httpx.Request("POST", url))
        response.raise_for_status()
        return {}


async def _refused_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[dict[str, Any], str]:
    """Return the packet and the ``result`` output of a part's run."""
    event = tmp_path / "event.json"
    event.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    prompt = {
        "~mergecraft": True,
        "version": "0.1.0",
        "prompt": "Review part 1 of 2 of pull request #7.",
        "event": {"trigger": "workflow_dispatch", "issue_number": 7, "is_pr": True},
    }
    payload = resolve_payload(resolve_prompt_input(prompt=json.dumps(prompt), prompt_file=""))
    ctx = publication_ctx(
        tmp_path, github=_ReadOnlyGitHub(), trust_tier="trusted", pr_approve_enabled=True
    )
    ctx.payload.event = _payload_to_ctx(payload).event
    await submit_verdict(ctx, "approve")
    run = main_mod.RunContext(
        settings=RepoSettings(),
        tool_context=ctx,
        tool_state=ctx.tool_state,
        run_ctx=run_ctx_for(ctx),
        tmpdir=ctx.tmpdir,
    )
    with pytest.raises(httpx.HTTPStatusError) as refused:
        await main_mod._finalize(run, AgentResult(success=True, output="ok"))
    ended = await main_mod._action_failure_result(run, refused.value)
    assert ended.outcome is not None
    return _load(str(ended.evidence_packet_path)), _structured_failure_result(
        ended.outcome, str(ended.error)
    )


# ── the one review ───────────────────────────────────────────────────────────


def _finding(**fields: object) -> dict[str, Any]:
    row = {"severity": "Minor", "message": "m", "path": "b.py", "start_line": 5, "end_line": 5}
    return {**row, "source": "agent", "remediation": None, **fields}


def _review(findings: dict[int, list[dict[str, Any]]]) -> dict[str, Any]:
    plan = _plan()
    records = _records(plan)
    for number, rows in findings.items():
        records[number]["packet"]["findings"] = rows
    verdict, reasons = split_review.combine(plan, records, change_id=_CHANGE)
    packets = [records[number]["packet"] for number in sorted(records)]
    return split_review.render_review(plan, packets, verdict, reasons)


def test_the_most_severe_copy_of_a_finding_is_kept() -> None:
    minor = _finding()
    major = _finding(severity="Major", source="analyzer")
    own = _finding(severity="Major")
    packets = [{"findings": [row]} for row in (minor, major, own, minor)]
    assert split_review.merged_findings(packets) == [own]
    assert split_review.merged_findings(packets[::-1]) == [own]


def test_the_findings_of_all_parts_become_one_comment_review() -> None:
    review = _review(
        {
            1: [_finding(message="first", path="a.py", start_line=2, end_line=3)],
            2: [_finding(message="second", severity="Major", remediation="do this")],
            3: [_finding(message="second", severity="Major", remediation="do this")],
        }
    )
    assert review["event"] == "COMMENT"
    assert review["commit_id"] == _HEAD
    assert review["comments"] == [
        {
            "path": "b.py",
            "line": 5,
            "side": "RIGHT",
            "body": "**Major** · second\n\n**Suggested fix:** do this",
        },
        {"path": "a.py", "line": 3, "side": "RIGHT", "body": "**Minor** · first"},
    ]
    assert "changes requested" in review["body"]
    assert "2 finding(s), 2 of them commented inline" in review["body"]


@pytest.mark.parametrize(
    "fields",
    [
        {"path": "untouched.py"},
        {"start_line": 5000, "end_line": 5000},
        {"start_line": None, "end_line": None},
        {"source": "analyzer"},
    ],
    ids=["other-file", "outside-the-diff", "no-line", "analyzer"],
)
def test_a_finding_that_cannot_be_inline_is_listed_in_the_body(fields: dict[str, object]) -> None:
    review = _review({1: [_finding(message="keep me", **fields)]})
    assert review["comments"] == []
    assert "keep me" in review["body"]


def test_reviewer_text_cannot_notify_people_or_forge_a_marker() -> None:
    review = _review({1: [_finding(message="ping @someone <!-- hidden -->")]})
    assert review["comments"][0]["body"] == "**Minor** · ping @\u200bsomeone &lt;!-- hidden -->"


def test_a_path_cannot_leave_its_code_span_or_notify_people() -> None:
    path = "a` @someone <!-- x.py"
    shown = "`a' @\u200bsomeone &lt;!-- x.py"
    plan = {**_plan(), "ignored_paths": [path], "hunks": [[path, 1, 9]]}
    packet = {"findings": [_finding(path=path, start_line=line, end_line=line) for line in (5, 50)]}
    review = split_review.render_review(plan, [packet], "success", [])
    assert review["comments"][0]["path"] == path
    body = split_review._inline_as_text(review)["body"]
    assert f"ignore paths: {shown}`." in body
    assert f"- {shown}:50` " in body
    assert f"- {shown}:5` " in body


def _cli(*args: str, cwd: Path, env: dict[str, str] | None = None) -> Any:
    """Run the script the way the bare runner does: isolated, standard library only."""
    path = os.environ.get("PATH", "/usr/bin:/bin")
    return subprocess.run(
        [sys.executable, "-I", str(_SCRIPT), *args],
        check=False,
        capture_output=True,
        text=True,
        cwd=cwd,
        env={"PATH": f"{cwd / 'bin'}:{path}", **(env or {})},
    )


def _run_verdict(
    tmp_path: Path,
    records: dict[int, Any],
    *,
    gh: str = "exit 0",
    parts_result: str = "success",
) -> tuple[int, str, list[dict[str, Any]]]:
    """Run ``verdict`` with a fake ``gh``; return exit code, outputs and posted reviews."""
    (tmp_path / "split-plan.json").write_text(json.dumps(_plan()), encoding="utf-8")
    for number, record in records.items():
        (tmp_path / f"part-{number}.json").write_text(json.dumps(record), encoding="utf-8")
    fake = tmp_path / "bin" / "gh"
    fake.parent.mkdir()
    fake.write_text(
        f'#!/bin/sh\necho "$*" >> calls\ncat >> posted\necho >> posted\n{gh}\n', encoding="utf-8"
    )
    fake.chmod(0o755)
    output = tmp_path / "output"
    output.touch()
    done = _cli(
        *("verdict", "--plan", "split-plan.json", "--head", _HEAD, "--records", "."),
        *("--parts-result", parts_result, "--repo", "o/r", "--pr", "1"),
        cwd=tmp_path,
        env={"GITHUB_OUTPUT": str(output)},
    )
    posted = tmp_path / "posted"
    lines = posted.read_text(encoding="utf-8").splitlines() if posted.exists() else []
    return done.returncode, output.read_text(encoding="utf-8"), [json.loads(x) for x in lines]


def test_an_approval_posts_one_review_and_then_reports_it(tmp_path: Path) -> None:
    code, output, posted = _run_verdict(tmp_path, _records(_plan()))
    assert (code, len(posted)) == (0, 1)
    assert output == f"approval_verdict=success\napproval_head_sha={_HEAD}\n"
    calls = (tmp_path / "calls").read_text(encoding="utf-8")
    assert calls == "api repos/o/r/pulls/1/reviews --input -\n"


def test_blocking_findings_are_posted_and_fail_the_check(tmp_path: Path) -> None:
    records = _records(_plan())
    records[2]["packet"]["findings"] = [_finding(severity="Major", message="broken")]
    code, output, posted = _run_verdict(tmp_path, records)
    assert (code, len(posted)) == (1, 1)
    assert "approval_verdict=failure" in output
    assert "broken" in posted[0]["comments"][0]["body"]


@pytest.mark.parametrize("parts_result", ["failure", "cancelled", "skipped", ""])
def test_an_unfinished_run_posts_nothing(tmp_path: Path, parts_result: str) -> None:
    code, output, posted = _run_verdict(tmp_path, _records(_plan()), parts_result=parts_result)
    assert (code, posted) == (1, [])
    assert "approval_verdict=neutral" in output


def test_a_review_that_cannot_be_posted_leaves_no_verdict(tmp_path: Path) -> None:
    code, output, posted = _run_verdict(
        tmp_path, _records(_plan()), gh='echo "gh: no (HTTP 403)" >&2; exit 1'
    )
    assert (code, output, len(posted)) == (1, "", 1)


def test_a_refused_inline_comment_moves_into_the_body(tmp_path: Path) -> None:
    records = _records(_plan())
    records[2]["packet"]["findings"] = [_finding(message="keep me")]
    refuse_once = 'grep -c . calls | grep -qx 2 || { echo "gh: no (HTTP 422)" >&2; exit 1; }'
    code, output, posted = _run_verdict(tmp_path, records, gh=refuse_once)
    assert (code, len(posted)) == (0, 2)
    assert "approval_verdict=success" in output
    assert posted[1]["comments"] == []
    assert "keep me" in posted[1]["body"]


@pytest.mark.parametrize(
    "findings",
    [["x"], 123, {"a": 1}, {}, "", None, [_finding(start_line="7")], [_finding(severity="Bad")]],
)
def test_malformed_findings_end_without_a_verdict_not_with_a_crash(
    tmp_path: Path, findings: object
) -> None:
    records = _records(_plan())
    records[2]["packet"]["findings"] = [_finding(message="sound"), _finding(start_line=1)]
    records[1]["packet"]["findings"] = findings
    code, output, posted = _run_verdict(tmp_path, records)
    assert (code, posted) == (1, [])
    assert "approval_verdict=neutral" in output


def test_a_long_review_keeps_its_inline_findings_as_text() -> None:
    review = {"body": "b" * 59_990, "comments": [{"path": "a.py", "line": 3, "body": "keep me"}]}
    body = split_review._inline_as_text(review)["body"]
    assert "`a.py:3` keep me" in body
    assert "(cut;" in body
    assert len(body) <= 60_000


def test_many_long_inline_findings_all_stay_in_the_text() -> None:
    comments = [{"path": "a.py", "line": n, "body": f"f{n} " + "x" * 4_000} for n in range(1, 31)]
    review = {"body": "top " + "b" * 59_000, "comments": comments}
    body = split_review._inline_as_text(review)["body"]
    assert [n for n in range(1, 31) if f"`a.py:{n}` f{n} " not in body] == []
    assert body.startswith("top ")
    assert len(body) <= 60_000


def test_a_part_is_recorded_and_checked_by_the_commands(tmp_path: Path) -> None:
    plan = _plan()
    (tmp_path / "split-plan.json").write_text(json.dumps(plan), encoding="utf-8")
    objecting = _record(plan["parts"][0])
    objecting["packet"]["agent_terminal_verdict"] = "request_changes"
    codes: list[tuple[int, int, int]] = []
    for record in (_record(plan["parts"][0]), objecting, _record(plan["parts"][0], last=3)):
        packet = tmp_path / "packet.json"
        packet.write_text(json.dumps(record["packet"]), encoding="utf-8")
        recorded = _cli(
            *("record", "--part", "1", "--packet", str(packet), "--out", "part-1.json"),
            cwd=tmp_path,
            env={"PART_OUTCOME": record["outcome"], "PART_RESULT": record["result"]},
        )
        check = ("check-part", "--plan", "split-plan.json", "--part", "1")
        check = (*check, "--record", "part-1.json", "--head")
        right, wrong = (_cli(*check, head, cwd=tmp_path) for head in (_HEAD, _OTHER))
        codes.append((recorded.returncode, right.returncode, wrong.returncode))
    # approved, objected (complete, so not to be rerun), and not finished
    assert codes == [(0, 0, 1), (0, 0, 1), (0, 1, 1)]


def test_text_from_the_pull_request_is_escaped_in_an_annotation(tmp_path: Path) -> None:
    plan = _plan()
    (tmp_path / "split-plan.json").write_text(json.dumps(plan), encoding="utf-8")
    record = _record(plan["parts"][0])
    record["packet"]["reviewed_head_sha"] = "a%0Ab\n::warning::c"
    (tmp_path / "part-1.json").write_text(json.dumps(record), encoding="utf-8")
    done = _cli(
        *("check-part", "--plan", "split-plan.json", "--part", "1"),
        *("--record", "part-1.json", "--head", _HEAD),
        cwd=tmp_path,
    )
    assert done.returncode == 1
    assert "it reviewed a%250Ab ::warning::c, not" in done.stdout
    assert [line for line in done.stdout.splitlines() if line.startswith("::warning")] == []


def test_the_plan_uses_the_pull_requests_own_diff_and_ignore_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def git(*args: str) -> str:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
        return subprocess.run(
            ["git", *identity, *args], cwd=tmp_path, check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init", "-q", "-b", "base")
    (tmp_path / "a.py").write_text("one\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "base")
    git("switch", "-qc", "head")
    (tmp_path / "a.py").write_text("one\n" + "".join(f"{n}\n" for n in range(80)), encoding="utf-8")
    (tmp_path / "uv.lock").write_text("locked\n" * 50, encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "head")
    monkeypatch.chdir(tmp_path)
    plan = split_review.build_plan(base="base", head="HEAD", parts=2)
    assert plan["head_sha"] == git("rev-parse", "HEAD")
    assert plan["merge_base"] == git("rev-parse", "base")
    assert plan["ignored_paths"] == ["uv.lock"]
    assert plan["added_lines_total"] == 80
    assert len(plan["parts"]) == 2
    for parts in (0, 1, 21):
        with pytest.raises(split_review.SplitReviewError, match="between 2 and 20"):
            split_review.build_plan(base="base", head="HEAD", parts=parts)
    # The Action would drop the file from this diff, so no part could ever read it.
    monkeypatch.setenv("MERGECRAFT_MAX_DIFF_LINES", "40")
    with pytest.raises(split_review.SplitReviewError, match=r"maxDiffLines is 40, .* 1 file"):
        split_review.build_plan(base="base", head="HEAD", parts=2)


def test_the_plan_takes_the_ignore_paths_from_the_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def commit(message: str, files: dict[str, str]) -> None:
        for name, text in files.items():
            (tmp_path / name).parent.mkdir(exist_ok=True)
            (tmp_path / name).write_text(text, encoding="utf-8")
        for args in (("add", "-A"), ("commit", "-qm", message)):
            identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
            subprocess.run(["git", *identity, *args], cwd=tmp_path, check=True)

    def config(pattern: str) -> dict[str, str]:
        return {".mergecraft/config.yaml": f"review:\n  ignorePaths:\n    - {pattern}\n"}

    subprocess.run(["git", "init", "-q", "-b", "base"], cwd=tmp_path, check=True)
    commit("base", config("old.py"))
    subprocess.run(["git", "switch", "-qc", "head"], cwd=tmp_path, check=True)
    commit("head", {**config("new.py"), "old.py": "1\n" * 9, "new.py": "1\n" * 9})
    monkeypatch.chdir(tmp_path)
    plan = split_review.build_plan(base="base", head="HEAD", parts=2)
    assert plan["ignored_paths"] == ["old.py"]
    assert {row[0] for row in plan["hunks"]} == {".mergecraft/config.yaml", "new.py"}


# ── approvals kept from an earlier run ───────────────────────────────────────

_FILES = {name: 60 for name in ("a.py", "b.py", "c.py", "d.py")}


def _diff_of(files: dict[str, int]) -> str:
    return "".join(_added(path, count) for path, count in files.items())


def _earlier(diff: str, *, parts: int = 4) -> dict[str, Any]:
    plan = {**_plan(diff, parts), "merge_base": _OTHER, "change_id": _CHANGE}
    records = {part["part"]: _record(part, diff=diff) for part in plan["parts"]}
    return {"run": "77", "change_id": _CHANGE, "plan": plan, "records": records}


def _kept(earlier: dict[str, Any], before: str, now: str) -> list[str]:
    carried, _notes = split_review.keep_approvals(earlier, before=before, ignored=[], now=now)
    return [row["path"] for row in carried]


def test_unchanged_files_of_approving_parts_keep_their_approval() -> None:
    before, now = _diff_of(_FILES), _diff_of({**_FILES, "b.py": 61, "new.py": 5})
    earlier = _earlier(before)
    assert [{row[0] for row in part["rows"]} for part in earlier["plan"]["parts"]] == [
        {"a.py"},
        {"b.py"},
        {"c.py"},
        {"d.py"},
    ]
    carried, notes = split_review.keep_approvals(earlier, before=before, ignored=[], now=now)
    assert carried == [
        {"path": path, "run": "77", "head_sha": _HEAD} for path in ("a.py", "c.py", "d.py")
    ]
    assert notes == []


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("packet.agent_terminal_verdict", "request_changes"),
        ("packet.agent_terminal_verdict", None),
        ("packet.change_id", "o/r#2"),
        ("packet.reviewed_head_sha", _OTHER),
        ("packet.findings", [{}]),
        ("packet", None),
    ],
)
def test_a_part_without_a_clean_approval_is_reviewed_again(path: str, value: object) -> None:
    diff = _diff_of(_FILES)
    earlier = _earlier(diff)
    _set(earlier["records"][3], path, value)
    assert _kept(earlier, diff, diff) == ["a.py", "b.py", "d.py"]


def test_a_missing_or_unread_part_is_reviewed_again() -> None:
    diff = _diff_of(_FILES)
    earlier = _earlier(diff)
    part = earlier["plan"]["parts"][1]
    earlier["records"][1] = None
    earlier["records"][2] = _record(part, last=part["last_line"] - 1, diff=diff)
    assert _kept(earlier, diff, diff) == ["c.py", "d.py"]


def test_a_file_shared_with_an_objecting_part_is_reviewed_again() -> None:
    diff = _added("a.py", 20) + _multi_hunk_added("big.py", count=80, hunks=4) + _added("c.py", 20)
    earlier = _earlier(diff, parts=3)
    spread = [part["part"] for part in earlier["plan"]["parts"] if "big.py" in str(part["rows"])]
    assert len(spread) >= 2
    earlier["records"][spread[-1]]["packet"]["agent_terminal_verdict"] = "request_changes"
    assert "big.py" not in _kept(earlier, diff, diff)


def test_a_blocking_finding_on_a_file_of_another_part_takes_its_approval() -> None:
    diff = _diff_of(_FILES)
    earlier = _earlier(diff)
    earlier["records"][1]["packet"]["findings"] = [_finding(severity="Major", path="d.py")]
    assert _kept(earlier, diff, diff) == ["b.py", "c.py"]


def test_the_index_line_decides_when_the_shown_lines_are_the_same() -> None:
    """Git prints the blob hashes there, so a change outside the shown context still counts."""
    before = _added("a.py", 60).replace("--- a/", "index 111..222 100644\n--- a/") + _added(
        "b.py", 60
    )
    earlier = _earlier(before, parts=2)
    assert _kept(earlier, before, before.replace("111..222", "333..222")) == ["b.py"]


def test_a_kept_approval_can_be_kept_again_and_names_the_run_that_gave_it() -> None:
    diff = _diff_of(_FILES)
    earlier = _earlier(diff)
    origin = {"path": "a.py", "run": "66", "head_sha": _OTHER}
    earlier["plan"]["carried"] = [origin]
    earlier["plan"]["carried_findings"] = [_finding(path="a.py"), _finding(path="b.py")]
    earlier["records"][1] = earlier["records"][2] = None
    carried, notes = split_review.keep_approvals(earlier, before=diff, ignored=[], now=diff)
    assert carried[0] == origin
    assert [row["path"] for row in carried] == ["a.py", "c.py", "d.py"]
    assert [row["path"] for row in notes] == ["a.py"]
    earlier["plan"]["change_id"] = "o/r#2"
    assert _kept(earlier, diff, diff) == ["c.py", "d.py"]


def test_a_remark_about_a_file_that_is_gone_is_dropped() -> None:
    before, now = _diff_of(_FILES), _diff_of({"a.py": 60, "c.py": 60})
    earlier = _earlier(before)
    remarks = [_finding(path=path) for path in ("a.py", "d.py", None)]
    earlier["records"][1]["packet"]["findings"] = remarks
    _carried, notes = split_review.keep_approvals(earlier, before=before, ignored=[], now=now)
    assert [row["path"] for row in notes] == ["a.py", None]


def test_an_earlier_diff_that_cannot_be_rebuilt_is_refused() -> None:
    diff = _diff_of(_FILES)
    with pytest.raises(split_review.SplitReviewError, match="run 77 reviewed cannot be rebuilt"):
        _kept(_earlier(diff), _diff_of({"a.py": 60}), diff)


def test_a_file_the_earlier_run_was_not_shown_cannot_keep_an_approval() -> None:
    """A binary file has no hunk, so only the ignore paths show that it was left out."""
    shown = _diff_of({"a.py": 60, "b.py": 60})
    binary = (
        "diff --git a/logo.png b/logo.png\nindex 111..222 100644\n"
        "Binary files a/logo.png and b/logo.png differ\n"
    )
    earlier = _earlier(shown, parts=2)
    earlier["plan"]["ignored_paths"] = ["logo.png"]
    assert [h.path for h in coverage_universe(binary + shown)] == ["a.py", "b.py"]
    with pytest.raises(split_review.SplitReviewError, match="run 77 reviewed cannot be rebuilt"):
        _kept(earlier, binary + shown, binary + shown)


def test_the_kept_files_belong_to_no_part_and_the_rest_does() -> None:
    carried = frozenset({"a.py", "mix.py"})
    sections = {entry.path: entry for entry in parse_diff_toc(_DIFF)}
    parts = split_review.plan_parts(_DIFF, 4, carried=carried)
    planned = [
        line for part in parts for first, last in part["ranges"] for line in range(first, last + 1)
    ]
    skipped = {
        line
        for path in carried
        for line in range(sections[path].diff_start, sections[path].diff_end + 1)
    }
    assert planned == [n for n in range(1, len(_DIFF.splitlines()) + 1) if n not in skipped]
    assert {row[0] for part in parts for row in part["rows"]} == {"gone.py", "b.py", "c.py"}
    assert [part["part"] for part in parts] == list(range(1, len(parts) + 1))
    # The parts keep their size, so there are fewer of them.
    assert len(split_review.plan_parts(_DIFF, 4, carried=carried | {"b.py"})) == 1
    with pytest.raises(split_review.SplitReviewError, match="nothing to review"):
        split_review.plan_parts(_DIFF, 4, carried=frozenset(sections))


def _carried_plan() -> dict[str, Any]:
    carried = [{"path": "b.py", "run": "77", "head_sha": _OTHER}]
    return {
        **_plan(),
        "parts": split_review.plan_parts(_DIFF, 4, carried=frozenset({"b.py"})),
        "carried": carried,
        "carried_findings": [_finding(message="old remark")],
    }


def test_the_verdict_counts_kept_files_and_still_needs_every_other_line() -> None:
    plan = _carried_plan()
    records = {part["part"]: _record(part, ranges=part["ranges"]) for part in plan["parts"]}
    assert _verdict(plan, records) == ("success", "")
    # Without the kept approval the same reads leave b.py unread.
    assert _verdict({**plan, "carried": []}, records)[0] == "neutral"
    last = plan["parts"][-1]
    records[last["part"]] = _record(last, ranges=last["ranges"][:-1] or [[1, 1]])
    assert _verdict(plan, records)[0] == "neutral"


def test_the_review_says_what_was_not_reviewed_again() -> None:
    plan = _carried_plan()
    body = split_review.render_review(plan, [], "success", [])["body"]
    assert "**1 of 5 files were not reviewed again.**" in body
    assert f"1 in run 77 on `{_OTHER[:12]}`" in body
    assert "- `b.py:5` **Minor** old remark" in body
    assert "reviewed again" not in split_review.render_review(_plan(), [], "success", [])["body"]


def test_a_plan_keeps_approvals_only_when_a_run_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def git(*args: str) -> str:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
        return subprocess.run(
            ["git", *identity, *args], cwd=tmp_path, check=True, capture_output=True, text=True
        ).stdout

    def commit(files: dict[str, int]) -> str:
        for name, count in files.items():
            (tmp_path / name).write_text("".join(f"{n}\n" for n in range(count)), encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", "x")
        return git("rev-parse", "HEAD").strip()

    out = str(tmp_path / ".git" / "plan.json")

    def plan_again(*extra: str) -> dict[str, Any]:
        command = ["plan", "--base", "base", "--head", "HEAD", "--parts", "4"]
        assert split_review.main([*command, "--change-id", _CHANGE, "--out", out, *extra]) == 0
        return json.loads(Path(out).read_text(encoding="utf-8"))

    git("init", "-q", "-b", "base")
    (tmp_path / ".mergecraft").mkdir()
    (tmp_path / ".mergecraft/config.yaml").write_text(
        "review:\n  splitReview:\n    mode: manual\n    carry: unchangedFiles\n", encoding="utf-8"
    )
    commit({"README": 1})
    git("switch", "-qc", "head")
    old_head = commit(_FILES)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    old = plan_again()
    diff = git("diff", old["merge_base"], old_head)
    folder = tmp_path / ".git" / "earlier"
    folder.mkdir()
    (folder / "split-plan.json").write_text(json.dumps(old), encoding="utf-8")
    for part in old["parts"]:
        record = _record(part, diff=diff)
        record["packet"]["reviewed_head_sha"] = old_head
        (folder / f"part-{part['part']}.json").write_text(json.dumps(record), encoding="utf-8")
    commit({"b.py": 70})

    assert plan_again()["carried"] == []
    carry = ("--carry-from", str(folder), "--carry-run", "77", "--carry-head")
    capsys.readouterr()
    new = plan_again(*carry, old_head)
    assert [row["path"] for row in new["carried"]] == ["a.py", "c.py", "d.py"]
    assert {row[0] for part in new["parts"] for row in part["rows"]} == {"b.py"}
    assert "3 file(s) keep the approval of an earlier run:" in capsys.readouterr().out
    command = ["plan", "--base", "base", "--head", "HEAD", "--parts", "4", "--out", out]
    assert split_review.main([*command, *carry, _OTHER]) == 1
    assert f"the plan is for {old_head}, not {_OTHER}" in capsys.readouterr().err


def _check_earlier(tmp_path: Path, run: str, **changed: object) -> tuple[int, str]:
    facts: dict[str, object] = {
        "path": ".github/workflows/mergecraft.yml",
        "event": "workflow_dispatch",
        "status": "completed",
        "head_branch": "test",
        "head_sha": _HEAD,
        "head_repository": {"full_name": "o/r"},
    }
    fake = tmp_path / "bin" / "gh"
    fake.parent.mkdir(exist_ok=True)
    fake.write_text(f"#!/bin/sh\ncat <<'X'\n{json.dumps({**facts, **changed})}\nX\n")
    fake.chmod(0o755)
    output = tmp_path / "output"
    output.write_text("", encoding="utf-8")
    done = subprocess.run(
        ["bash", "-c", _step("split-plan", name="Check the earlier run")["run"]],
        check=False,
        capture_output=True,
        text=True,
        env={
            "PATH": f"{fake.parent}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            "GITHUB_OUTPUT": str(output),
            "DISPATCH_REPO": "o/r",
            "DISPATCH_REF": "test",
            "EARLIER_RUN": run,
        },
    )
    return done.returncode, output.read_text(encoding="utf-8")


def test_only_a_finished_manual_run_on_this_branch_can_be_named(tmp_path: Path) -> None:
    assert _check_earlier(tmp_path, "77") == (0, f"head={_HEAD}\n")
    assert _check_earlier(tmp_path, "77/../78") == (1, "")
    others: list[dict[str, object]] = [
        {"path": ".github/workflows/other.yml"},
        {"event": "pull_request_target"},
        {"status": "in_progress"},
        {"head_branch": "main"},
        {"head_repository": {"full_name": "fork/r"}},
    ]
    assert [_check_earlier(tmp_path, "77", **other) for other in others] == [(1, "")] * 5


def test_keeping_approvals_is_off_by_default() -> None:
    doc = load_workflow(_WORKFLOW)
    assert workflow_on(doc)["workflow_dispatch"]["inputs"]["split_carry"]["default"] == ""
    assert _step("split-plan", name="Check the earlier run")["if"] == "inputs.split_carry != ''"
    download = _step("split-plan", uses="actions/download-artifact@")
    assert download["if"] == "inputs.split_carry != ''"
    assert download["with"]["run-id"] == "${{ inputs.split_carry }}"


def test_one_part_can_be_run_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(split_review, "_git", lambda *_args: _HEAD)
    monkeypatch.setattr(split_review, "require_manual_split", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(split_review, "build_plan", lambda **_: _plan())
    out = str(tmp_path / "plan.json")
    common = ["plan", "--base", "b", "--head", "h", "--parts", "4", "--out", out, "--only"]
    assert split_review.main([*common, "3"]) == 0
    matrix, total = output.read_text(encoding="utf-8").splitlines()
    assert [part["part"] for part in json.loads(matrix.removeprefix("matrix="))] == [3]
    assert total == "total=4"
    trial = json.loads(Path(out).read_text(encoding="utf-8"))
    assert len(trial["parts"]) == 4
    assert trial["trial"] is True
    output.unlink()
    assert split_review.main([*common, "9"]) == 1
    assert not output.exists()


# ── accepting a finished run ─────────────────────────────────────────────────

_PLAN_NAME = "mergecraft split review (plan)"
_VERDICT_NAME = "mergecraft split review (verdict)"
_GATE_NAME = "mergecraft review"


def _run_row(number: int, **changed: object) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": number,
        "path": ".github/workflows/mergecraft.yml",
        "event": "workflow_dispatch",
        "status": "completed",
        "conclusion": "success",
        "head_branch": "test",
        "head_sha": _HEAD,
        "head_repository": {"full_name": "o/r"},
    }
    return {**row, **changed}


def _jobs(plan: str = "success", verdict: str = "success", gate: str = "success") -> dict[str, Any]:
    names = {_PLAN_NAME: plan, _VERDICT_NAME: verdict, _GATE_NAME: gate}
    return {"jobs": [{"name": name, "conclusion": ended} for name, ended in names.items()]}


def _accept(
    monkeypatch: pytest.MonkeyPatch,
    runs: list[dict[str, Any]],
    jobs: dict[int, dict[str, Any]],
    **changed: str,
) -> int | None:
    def api(path: str) -> Any:
        if "/workflows/mergecraft.yml/runs?" in path and f"head_sha={_HEAD}" in path:
            return {"workflow_runs": runs}
        return jobs[int(path.split("/runs/")[1].split("/")[0])]

    monkeypatch.setattr(split_review, "_api", api)
    asked = {"repo": "o/r", "head_repo": "o/r", "branch": "test", "head": _HEAD, **changed}
    return split_review.accepted_run(**asked)[0]


def test_an_approving_split_run_of_the_head_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _accept(monkeypatch, [_run_row(5)], {5: _jobs()}) == 5


@pytest.mark.parametrize(
    "changed",
    [{"branch": "feature"}, {"head_repo": "fork/r"}, {"head": "a" * 7}],
    ids=["other-branch", "fork", "short-sha"],
)
def test_only_the_promotion_branch_can_use_a_split_run(
    monkeypatch: pytest.MonkeyPatch, changed: dict[str, str]
) -> None:
    assert _accept(monkeypatch, [_run_row(5)], {5: _jobs()}, **changed) is None


@pytest.mark.parametrize(
    "changed",
    [
        {"head_sha": _OTHER},
        {"event": "pull_request"},
        {"head_branch": "feature"},
        {"head_repository": {"full_name": "fork/r"}},
        {"path": ".github/workflows/other.yml"},
        {"status": "in_progress", "conclusion": None},
        {"conclusion": "failure"},
    ],
)
def test_any_other_run_is_not_accepted(
    monkeypatch: pytest.MonkeyPatch, changed: dict[str, object]
) -> None:
    assert _accept(monkeypatch, [_run_row(5, **changed)], {5: _jobs()}) is None


@pytest.mark.parametrize(
    "jobs",
    [
        _jobs(verdict="failure"),
        _jobs(verdict="skipped"),
        _jobs(gate="failure"),
        _jobs(gate="skipped"),
        _jobs(plan="skipped"),
        {"jobs": [{"name": _PLAN_NAME, "conclusion": "success"}]},
        {"jobs": []},
    ],
)
def test_both_the_verdict_and_the_gate_must_have_passed(
    monkeypatch: pytest.MonkeyPatch, jobs: dict[str, Any]
) -> None:
    assert _accept(monkeypatch, [_run_row(5)], {5: jobs}) is None


def test_the_newest_split_run_decides(monkeypatch: pytest.MonkeyPatch) -> None:
    runs = [_run_row(5), _run_row(7, conclusion="failure")]
    assert _accept(monkeypatch, runs, {5: _jobs(), 7: _jobs(verdict="failure")}) is None
    # A later manual run that was no split review says nothing about this one.
    other = _jobs(plan="skipped", verdict="skipped")
    assert _accept(monkeypatch, runs, {5: _jobs(), 7: other}) == 5


@pytest.mark.parametrize("gh", ["exit 1", "echo no", "echo '{}'"])
def test_without_an_answer_from_github_nothing_is_accepted(tmp_path: Path, gh: str) -> None:
    fake = tmp_path / "bin" / "gh"
    fake.parent.mkdir()
    fake.write_text(f"#!/bin/sh\n{gh}\n", encoding="utf-8")
    fake.chmod(0o755)
    output = tmp_path / "output"
    asked = ("accepted", "--repo", "o/r", "--head-repo", "o/r", "--branch", "test", "--head", _HEAD)
    done = _cli(*asked, cwd=tmp_path, env={"GITHUB_OUTPUT": str(output)})
    assert done.returncode == 0, done.stderr
    assert "::notice title=mergecraft split review::" in done.stdout
    assert output.read_text(encoding="utf-8") == "accepted=false\n"


def test_the_automatic_gate_uses_the_base_script_and_never_overrules_an_objection() -> None:
    gate = job(load_workflow(_WORKFLOW), "approval-gate")
    checkout = _step("approval-gate", uses="actions/checkout@")
    assert checkout["with"]["ref"] == "${{ github.event.pull_request.base.sha }}"
    condition = " ".join(checkout["if"].split())
    verdict = "needs.review-backstop.outputs.approval_verdict"
    wanted = [
        "github.event_name == 'pull_request_target' &&",
        "github.event.pull_request.base.ref == 'main' &&",
        "github.event.pull_request.head.ref == 'test' &&",
        "github.event.pull_request.head.repo.full_name == github.repository &&",
        f"({verdict} == 'neutral' || {verdict} == '')",
    ]
    assert [part for part in wanted if part not in condition] == []
    look = _step("approval-gate", name="Look for an approving split review of this commit")
    assert look["if"] == "steps.split-policy.outputs.permitted == 'true'"
    policy = _step("approval-gate", name="Check whether the promotion base permits split reviews")
    assert policy["id"] == "split-policy"
    assert policy["if"] == "steps.base.outcome == 'success'"
    assert policy["env"]["BASE_SHA"] == "${{ github.event.pull_request.base.sha }}"
    assert '--base "${BASE_SHA}" --promotion' in policy["run"]
    assert gate["steps"].index(policy) < gate["steps"].index(look)
    assert "write" not in gate["permissions"].values()


# ── what the Action leaves behind ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_refused_part_run_leaves_the_record_this_script_accepts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run the Action's own publish stage with a GitHub that refuses every write."""
    packet, result = await _refused_run(tmp_path, monkeypatch)
    assert packet["change_id"] == "acme/demo#7"
    assert packet["agent_terminal_verdict"] == "approve"
    assert split_review._result_problem({"outcome": "failure", "result": result}) is None
    assert split_review._publish_problem(packet) is None


@pytest.mark.asyncio
async def test_a_verdict_the_action_rejected_is_not_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(*_args: object, **_kwargs: object) -> None:
        msg = "rejected"
        raise ValueError(msg)

    monkeypatch.setattr(review_finalize, "finalize_agent_result", fail)
    packet, result = await _refused_run(tmp_path, monkeypatch)
    assert packet["agent_terminal_verdict"] == "approve"
    assert split_review._result_problem({"outcome": "failure", "result": result}) is None
    assert "post-run validation" in str(split_review._publish_problem(packet))


# ── the workflow ─────────────────────────────────────────────────────────────


def _step(job_name: str, *, uses: str = "", name: str = "") -> dict[str, Any]:
    steps = job(load_workflow(_WORKFLOW), job_name)["steps"]
    found = [
        step
        for step in steps
        if (uses and str(step.get("uses", "")).startswith(uses))
        or (name and step.get("name") == name)
    ]
    assert len(found) == 1
    return found[0]


def test_a_split_run_replaces_the_usual_reviewers_and_never_runs_on_a_pull_request() -> None:
    doc = load_workflow(_WORKFLOW)
    assert workflow_on(doc)["workflow_dispatch"]["inputs"]["split_parts"]["default"] == ""
    assert "!inputs.split_parts &&" in job(doc, "review")["if"]
    plan_if = job(doc, "split-plan")["if"]
    assert "github.event_name == 'workflow_dispatch' && inputs.split_parts &&" in plan_if
    assert job(doc, "split-part")["needs"] == "split-plan"


def test_a_part_cannot_post_or_approve() -> None:
    doc = load_workflow(_WORKFLOW)
    assert set(job(doc, "split-part")["permissions"].values()) == {"read"}
    step = _step("split-part", uses="alexhawat/mergeCraft@")
    assert step["with"]["token"] == "${{ github.token }}"
    assert step["with"]["status_checks"] == "disabled"
    assert step["with"]["model_pin"] == "enabled"
    assert "secrets.MERGECRAFT_APP" not in json.dumps(job(doc, "split-part"))
    uploads = _step("split-part", uses="actions/upload-artifact@")
    assert not uploads["with"]["name"].startswith("mergecraft-evidence-")


def test_only_the_verdict_job_can_write_to_the_pull_request() -> None:
    doc = load_workflow(_WORKFLOW)
    assert job(doc, "split-verdict")["permissions"] == {
        "contents": "read",
        "actions": "read",
        "pull-requests": "write",
    }
    assert "write" not in job(doc, "split-plan")["permissions"].values()


def test_the_part_steps_use_the_pinned_action() -> None:
    pin = load_workflow(_WORKFLOW)["env"]["MERGECRAFT_ACTION_SHA"]
    assert _step("split-part", uses="alexhawat/mergeCraft@")["uses"].endswith(f"@{pin}")


def test_the_gate_judges_the_combined_verdict() -> None:
    gate = job(load_workflow(_WORKFLOW), "approval-gate")
    assert "split-verdict" in gate["needs"]
    assert "inputs.split_parts" in gate["if"]
    env = _step("approval-gate", name="Fail when a manual review would not approve")["env"]
    assert "needs.split-verdict.outputs.approval_verdict" in env["APPROVAL_VERDICT"]
    assert "needs.split-verdict.outputs.approval_head_sha" in env["REVIEWED_SHA"]


def test_the_part_prompt_names_its_lines_and_no_verdict(tmp_path: Path) -> None:
    output = tmp_path / "output"
    done = subprocess.run(
        ["bash", "-c", _step("split-part", name="Compose the part's prompt")["run"]],
        check=False,
        capture_output=True,
        text=True,
        env={
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "GITHUB_OUTPUT": str(output),
            "PR_NUMBER": "7",
            "BASE_REF": "main",
            "PART": "2",
            "TOTAL": "5",
            "RANGES": "101-202, 300-340",
        },
    )
    assert done.returncode == 0, done.stderr
    payload = resolve_prompt_input(
        prompt=output.read_text(encoding="utf-8").removeprefix("payload=").strip(), prompt_file=""
    )
    assert isinstance(payload, JsonPayload)
    assert payload.event == {
        "trigger": "workflow_dispatch",
        "issue_number": 7,
        "is_pr": True,
        "authorPermission": "write",
    }
    text = payload.prompt
    assert "part 2 of 5 of pull request #7" in text
    assert "Once a submission is accepted, stop" in text
    assert "these lines of the file at diffPath: 101-202, 300-340." in text
    assert "approved:true" not in text


def test_manual_split_admission_reads_the_base_not_the_dispatch_head(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def git(*args: str) -> str:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
        return subprocess.run(
            ["git", *identity, *args], cwd=tmp_path, check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init", "-q")
    git("commit", "--allow-empty", "-qm", "No settings")
    omitted = git("rev-parse", "HEAD")
    config = tmp_path / ".mergecraft/config.yaml"
    config.parent.mkdir()
    revisions = {}
    for mode in ("off", "manual", "shadow", "auto"):
        policy = {
            "mode": mode,
            "maxParts": 4,
            "carry": "unchangedFiles" if mode == "auto" else "off",
        }
        config.write_text(json.dumps({"review": {"splitReview": policy}}), encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", mode)
        revisions[mode] = git("rev-parse", "HEAD")

    monkeypatch.chdir(tmp_path)
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    common = ["--base", revisions["off"], "--parts", "2"]
    assert split_review.main(["admit", *common]) == 1
    assert "review.splitReview.mode" in capsys.readouterr().err
    out = tmp_path / "plan.json"
    assert split_review.main(["plan", *common, "--head", "HEAD", "--out", str(out)]) == 1
    assert "review.splitReview.mode" in capsys.readouterr().err
    assert not output.exists()
    assert not out.exists()
    assert split_review.main(["admit", "--base", revisions["off"], "--promotion"]) == 0
    assert output.read_text().splitlines() == ["permitted=false"]
    assert split_review.main(["admit", "--base", revisions["manual"], "--promotion"]) == 0
    assert output.read_text().splitlines() == ["permitted=false", "permitted=true"]
    for base in (omitted, revisions["off"]):
        with pytest.raises(split_review.SplitReviewError, match=r"review\.splitReview\.mode"):
            split_review.require_manual_split(base, parts=2, carry=False)
    for mode in ("manual", "shadow", "auto"):
        split_review.require_manual_split(revisions[mode], parts=4, carry=False)
    with pytest.raises(split_review.SplitReviewError, match="carry"):
        split_review.require_manual_split(revisions["manual"], parts=2, carry=True)
    split_review.require_manual_split(revisions["auto"], parts=2, carry=True)
    with pytest.raises(split_review.SplitReviewError, match="maxParts"):
        split_review.require_manual_split(revisions["auto"], parts=5, carry=False)


def test_manual_split_admission_precedes_credentials_and_carry_download() -> None:
    steps = job(load_workflow(_WORKFLOW), "split-plan")["steps"]
    commands = [str(step.get("run", "")) for step in steps]
    gates = [i for i, command in enumerate(commands) if "scripts/split_review.py admit" in command]
    assert len(gates) == 1
    gate = gates[0]
    assert steps[gate]["env"]["BASE_SHA"] == "${{ steps.pr.outputs.base_sha }}"
    assert steps[gate]["env"]["EARLIER_RUN"] == "${{ inputs.split_carry }}"
    assert '--base "${BASE_SHA}"' in commands[gate]
    assert '--carry-run "${EARLIER_RUN}"' in commands[gate]
    assert not steps[gate].get("continue-on-error")
    assert gate < next(
        i for i, step in enumerate(steps) if "OPENCODE_GO_API_KEY" in json.dumps(step)
    )
    assert gate < next(i for i, step in enumerate(steps) if step.get("id") == "earlier")
    assert gate < steps.index(_step("split-plan", uses="actions/download-artifact@"))


def test_self_review_keeps_explicit_manual_carry() -> None:
    from mergecraft.analyzers.settings_pin import repo_settings_from_text

    path = REPO_ROOT / ".mergecraft/config.yaml"
    policy = repo_settings_from_text(path.read_text(encoding="utf-8")).review.split_review
    assert policy.mode == "manual"
    assert policy.carry == "unchangedFiles"


def test_trial_cannot_approve_even_if_carry_leaves_one_part() -> None:
    carried = frozenset({"a.py", "mix.py", "b.py"})
    plan = _plan()
    plan["carried"] = [{"path": path, "run": "77", "head_sha": _OTHER} for path in sorted(carried)]
    plan["parts"] = split_review.plan_parts(_DIFF, 4, carried=carried)
    (part,) = plan["parts"]
    records = {part["part"]: _record(part, ranges=part["ranges"])}
    assert _verdict(plan, records) == ("success", "")
    assert _verdict({**plan, "trial": True}, records)[0] == "neutral"


# ── file-preserving cuts and crossing manifest ───────────────────────────────


def _multi_hunk_added(path: str, *, count: int, hunks: int) -> str:
    lines = [
        f"diff --git a/{path} b/{path}",
        f"--- a/{path}",
        f"+++ b/{path}",
    ]
    for index in range(hunks):
        start = index * count + 1
        lines.append(f"@@ -0,0 +{start},{count} @@")
        lines.extend(f"+hunk {index} line {line}" for line in range(count))
    return "\n".join(lines) + "\n"


def _hunk_file(path: str, specs: list[tuple[int, int]]) -> str:
    lines = [
        f"diff --git a/{path} b/{path}",
        f"--- a/{path}",
        f"+++ b/{path}",
    ]
    old_start = 1
    new_start = 1
    for index, (removed, added) in enumerate(specs):
        lines.append(f"@@ -{old_start},{removed} +{new_start},{added} @@")
        lines.extend(f"-removed {index} {line}" for line in range(removed))
        lines.extend(f"+added {index} {line}" for line in range(added))
        old_start += removed + 1
        new_start += added + 1
    return "\n".join(lines) + "\n"


def _owners_by_path(parts: list[dict[str, Any]]) -> dict[str, list[int]]:
    owners: dict[str, set[int]] = {}
    for part in parts:
        for path, _start, _end in part["rows"]:
            owners.setdefault(path, set()).add(part["part"])
    return {path: sorted(numbers) for path, numbers in sorted(owners.items())}


@pytest.mark.xfail(reason="green after W2: keep a fitting file whole", strict=False)
def test_a_fitting_small_file_straddling_a_balanced_cut_stays_whole() -> None:
    diff = _added("f0.py", 5) + _added("f1.py", 5) + _added("f2.py", 25) + _added("f3.py", 10)
    parts = split_review.plan_parts(diff, 4)
    assert _owners_by_path(parts) == {
        "f0.py": [1],
        "f1.py": [2],
        "f2.py": [3],
        "f3.py": [4],
    }
    sections = {entry.path: (entry.diff_start, entry.diff_end) for entry in parse_diff_toc(diff)}
    start, end = sections["f3.py"]
    assert [part["part"] for part in parts if start < part["first_line"] <= end] == []
    assert [part["part"] for part in parts] == [1, 2, 3, 4]
    assert split_review.plan_parts(diff, 4) == parts


@pytest.mark.xfail(reason="green after W2: split only between hunks", strict=False)
def test_an_oversized_multi_hunk_file_is_split_only_between_hunks() -> None:
    diff = _multi_hunk_added("big.py", count=80, hunks=3)
    parts = split_review.plan_parts(diff, 3)
    assert [part["part"] for part in parts] == [1, 2, 3]
    header_lines = set(split_review._diff_hunk_lines(diff))
    assert all(part["first_line"] in header_lines for part in parts[1:])
    hunks = coverage_universe(diff)
    owner_lists = [
        [
            part["part"]
            for part in parts
            if any(
                path == hunk.path and start <= hunk.start_line and end >= hunk.end_line
                for path, start, end in part["rows"]
            )
        ]
        for hunk in hunks
    ]
    assert [len(containing) for containing in owner_lists] == [1] * len(hunks)
    assert [containing[0] for containing in owner_lists] == [1, 2, 3]
    assert split_review.plan_parts(diff, 3) == parts


@pytest.mark.xfail(reason="green after W2: deletion and mixed hunks stay whole", strict=False)
def test_deletion_only_and_mixed_hunks_stay_whole_and_keep_their_rows() -> None:
    diff = (
        _added("before.py", 30)
        + _DELETED_FILE
        + _hunk_file("mixed.py", [(10, 10), (5, 0), (10, 10), (10, 10)])
    )
    parts = split_review.plan_parts(diff, 2)
    assert [part["part"] for part in parts] == [1, 2]
    kept_hunks = [hunk for hunk in coverage_universe(diff) if hunk.path != "before.py"]
    owner_lists = [
        [
            part["part"]
            for part in parts
            if any(
                path == hunk.path and start <= hunk.start_line and end >= hunk.end_line
                for path, start, end in part["rows"]
            )
        ]
        for hunk in kept_hunks
    ]
    assert [len(containing) for containing in owner_lists] == [1] * len(kept_hunks)
    rows = [
        tuple(row) for part in parts for row in part["rows"] if row[0] in {"gone.py", "mixed.py"}
    ]
    assert ("gone.py", 1, 3) in rows
    assert ("mixed.py", 5, 5) in rows
    assert split_review.plan_parts(diff, 2) == parts


@pytest.mark.xfail(reason="green after W2: indivisible hunk stays whole", strict=False)
def test_a_single_hunk_larger_than_the_part_cap_stays_whole() -> None:
    diff = _added("small.py", 20) + _added("huge.py", 250)
    parts = split_review.plan_parts(diff, 4)
    assert _owners_by_path(parts) == {"huge.py": [2], "small.py": [1]}
    assert [part["part"] for part in parts] == [1, 2]
    huge = parts[1]
    assert huge["rows"] == [["huge.py", 1, 250]]
    assert split_review.plan_parts(diff, 4) == parts


@pytest.mark.xfail(reason="green after W2: no safe plan for an oversized hunk", strict=False)
def test_a_hunk_larger_than_configured_limits_reports_no_safe_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def git(*args: str) -> str:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
        return subprocess.run(
            ["git", *identity, *args], cwd=tmp_path, check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init", "-q", "-b", "base")
    (tmp_path / ".mergecraft").mkdir()
    (tmp_path / ".mergecraft/config.yaml").write_text(
        "review:\n  splitReview:\n    mode: shadow\n    threshold:\n      hunks: 1\n",
        encoding="utf-8",
    )
    (tmp_path / "README.md").write_text("base\n", encoding="utf-8")
    git("add", "-A")
    base = git("commit", "-qm", "base")
    git("switch", "-qc", "head")
    (tmp_path / "huge.py").write_text(
        "".join(f"line {number}\n" for number in range(120)), encoding="utf-8"
    )
    head = git("commit", "-qam", "head")
    monkeypatch.chdir(tmp_path)
    binding = {
        "model": "opencode-go/deepseek-v4.1-flash",
        "harness": "opencode",
        "harness_version": "2.5.1",
        "action_image": "sha256:" + "1" * 64,
        "coverage_implementation": "mergecraft-coverage-v1",
    }
    sizing = split_review.SizingResult(
        max_part_hunks=10,
        max_part_diff_lines=10,
        completed_parts=190,
        measured_parts=200,
        cost_per_part_usd=0.25,
        provenance="synthetic",
    )
    result = split_review.build_shadow_plan(
        repo="acme/demo", pr=7, base=base, head=head, binding=binding, sizing=sizing
    )
    assert result["status"] == "no_valid_plan"
    reasons = " ".join(result["reasons"]).lower()
    assert "no safe plan" in reasons
    assert "hunk" in reasons


@pytest.mark.xfail(reason="green after W2: union and disjointness oracle", strict=False)
def test_plan_coverage_problems_check_union_disjointness_rename_and_ignored_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def git(*args: str) -> str:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
        return subprocess.run(
            ["git", *identity, *args], cwd=tmp_path, check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init", "-q", "-b", "base")
    (tmp_path / ".mergecraft").mkdir()
    (tmp_path / ".mergecraft/config.yaml").write_text(
        "review:\n  splitReview:\n    mode: manual\n  ignorePaths:\n    - ignored.py\n",
        encoding="utf-8",
    )
    (tmp_path / "old.py").write_text("one\ntwo\nthree\n", encoding="utf-8")
    (tmp_path / "ignored.py").write_text("one\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "base")
    git("switch", "-qc", "head")
    git("mv", "old.py", "new.py")
    (tmp_path / "new.py").write_text("one\nchanged\nthree\n", encoding="utf-8")
    (tmp_path / "ignored.py").write_text("changed\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "rename and ignored")
    monkeypatch.chdir(tmp_path)
    plan = split_review.build_plan(base="base", head="HEAD", parts=2)
    assert plan["ignored_paths"] == ["ignored.py"]
    assert all(row[0] != "ignored.py" for part in plan["parts"] for row in part["rows"])
    checker = getattr(split_review, "plan_coverage_problems", None)
    assert callable(checker), "plan_coverage_problems is not implemented"
    filtered = split_review._reviewed_diff(
        base=git("rev-parse", "base"), merge_base=plan["merge_base"], head=plan["head_sha"]
    )
    assert checker(filtered.text, plan["parts"]) == []
    broken = [dict(part) for part in plan["parts"]]
    broken[-1] = {**broken[-1], "rows": []}
    assert checker(filtered.text, broken)
    overlapping = [dict(plan["parts"][0]), {**plan["parts"][0], "part": 2}]
    assert checker(filtered.text, overlapping)
