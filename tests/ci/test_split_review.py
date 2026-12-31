"""A split review approves only what its parts approved and read between them.

``scripts/split_review.py`` cuts the reviewer's diff into parts and combines their
evidence packets into the verdict behind the required ``mergecraft review`` check. The
packets here are built with the product's own coverage accounting, so a change in how
reads are counted breaks these tests instead of the gate.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import subprocess
import sys
from itertools import pairwise
from pathlib import Path
from typing import Any, cast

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
_MANIFEST: dict[str, Any] = {
    "schema_version": 1,
    "kind": "mergecraft-split-manifest",
    "files": [
        {"path": path, "parts": [part], "edges": "known"}
        for part, path in enumerate(("a.py", "gone.py", "mix.py", "b.py", "c.py"), start=1)
    ]
    + [{"path": "logo.bin", "parts": [], "edges": "unknown"}],
    "edges": [
        {
            "id": "edge-import",
            "kind": "python_import",
            "owners": [1, 2],
            "from": {"part": 1, "path": "a.py", "line": 1},
            "to": {"part": 2, "path": "b.py", "line": None},
            "question": "Does b.py still match the changed module a.py it imports?",
        },
        {
            "id": "edge-test",
            "kind": "test_convention",
            "owners": [2, 3],
            "from": {"part": 3, "path": "c.py", "line": None},
            "to": {"part": 2, "path": "b.py", "line": None},
            "question": "Does the changed test c.py still match b.py?",
        },
    ],
    "unchanged_consumers": [
        {
            "path": "a.py",
            "part": 1,
            "line": 1,
            "symbol": "calc",
            "kind": "function",
            "consumers": [{"path": "old_caller.py", "line": 2}],
        }
    ],
    "additional_questions": ["Reviewer question: does mix.py still match c.py?"],
    "import_edges": 1,
    "cost": {"files_parsed": 5, "bytes_parsed": 128},
}


def _plan(diff: str = _DIFF, parts: int = 4) -> dict[str, Any]:
    return {
        "head_sha": _HEAD,
        "hunks_total": len(coverage_universe(diff)),
        "added_lines_total": sum(entry.line_count for entry in parse_diff_toc(diff)),
        "ignored_paths": [],
        "hunks": [[h.path, h.start_line, h.end_line] for h in coverage_universe(diff)],
        "parts": split_review.plan_parts(diff, parts),
        "change_id": _CHANGE,
        "manifest": json.loads(json.dumps(_MANIFEST)),
        "max_runs": 24,
    }


def _api(name: str) -> Any:
    value = getattr(split_review, name, None)
    assert value is not None, f"split_review.{name} is not implemented"
    return value


_MISSING = object()
_AUTO = object()
_DEFAULT_PACKET = object()


def _integration_packet(plan: dict[str, Any], **changes: object) -> dict[str, Any]:
    packet: dict[str, Any] = {
        "change_id": plan["change_id"],
        "reviewed_head_sha": plan["head_sha"],
        "agent_terminal_verdict": None,
        "decision": {"verdict": "neutral"},
        "draft_notes": [],
        "trajectory": {"tool_calls": [{"tool": "set_output", "ok": True, "error": None}]},
    }
    return {**packet, **changes}


def _clean_integration(plan: dict[str, Any], records: dict[int, Any]) -> Any:
    """Build a clean integration record when the contract exists, else a marker."""
    request_fn = getattr(split_review, "integration_request", None)
    record_fn = getattr(split_review, "integration_record", None)
    digest_fn = getattr(split_review, "manifest_digest", None)
    if not (callable(request_fn) and callable(record_fn) and callable(digest_fn)):
        return _MISSING
    request = cast("dict[str, Any]", request_fn(plan, records))
    payload = {
        "schema_version": 1,
        "kind": getattr(
            split_review, "INTEGRATION_VERDICT_KIND", "mergecraft-split-integration-verdict"
        ),
        "change_id": plan["change_id"],
        "head_sha": plan["head_sha"],
        "manifest_id": request["manifest_id"],
        "request_digest": request["request_digest"],
        "verdict": "approve",
        "answers": [
            {"edge_id": edge["id"], "status": "ok", "finding": None}
            for edge in request["required_edges"]
        ],
        "unchanged_consumers": [
            {"path": row["path"], "symbol": row["symbol"], "status": "ok", "finding": None}
            for row in request["unchanged_consumers"]
        ],
        "unknown_files": [
            {"path": row["path"], "status": "ok", "finding": None}
            for row in request["unknown_files"]
        ],
    }
    return record_fn(
        plan,
        records,
        outcome="success",
        result=json.dumps(payload),
        packet=_integration_packet(plan),
    )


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


def _verdict(
    plan: dict[str, Any], records: dict[int, Any], *, integration: object = _AUTO
) -> tuple[str, str]:
    if integration is _AUTO:
        integration = _clean_integration(plan, records)
    parameters = inspect.signature(split_review.combine).parameters
    if "integration" not in parameters:
        verdict, reasons = split_review.combine(plan, records, change_id=_CHANGE)
    else:
        verdict, reasons = split_review.combine(
            plan,
            records,
            change_id=_CHANGE,
            integration=None if integration is _MISSING else integration,
        )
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
        for path in ("a.py", "big.py", "cut.py", "b.py")
    ]
    assert [line for line in firsts for start, end in whole if start < line <= end] == []
    assert [line for line in firsts if line in {start for start, _end in whole}] == firsts


def test_every_part_reading_its_own_lines_is_an_approval() -> None:
    plan = _plan()
    records = _records(plan)
    checked_records = list(records.values())
    assert checked_records
    assert all(not record["packet"]["coverage"]["complete"] for record in checked_records)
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


def _render(
    plan: dict[str, Any],
    packets: list[dict[str, Any]],
    verdict: str,
    reasons: list[str] | str,
    *,
    records: dict[int, Any] | None = None,
    integration: object = _AUTO,
) -> dict[str, Any]:
    reason_list = reasons.splitlines() if isinstance(reasons, str) else reasons
    if "integration" in inspect.signature(split_review.render_review).parameters:
        if integration is _AUTO and records is not None:
            integration = _clean_integration(plan, records)
        kwargs: dict[str, Any] = {
            "integration": None if integration is _AUTO or integration is _MISSING else integration
        }
        if records is not None:
            kwargs["records"] = records
        return split_review.render_review(plan, packets, verdict, reason_list, **kwargs)
    return split_review.render_review(plan, packets, verdict, reason_list)


def _review(findings: dict[int, list[dict[str, Any]]]) -> dict[str, Any]:
    plan = _plan()
    records = _records(plan)
    for number, rows in findings.items():
        records[number]["packet"]["findings"] = rows
    verdict, reasons = _verdict(plan, records)
    packets = [records[number]["packet"] for number in sorted(records)]
    return _render(plan, packets, verdict, reasons, records=records)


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
    integration_result: str = "success",
    integration: object = _AUTO,
    current_head: str = _HEAD,
    plan: dict[str, Any] | None = None,
) -> tuple[int, str, list[dict[str, Any]]]:
    """Run ``verdict`` with a fake ``gh``; return exit code, outputs and posted reviews."""
    plan = _plan() if plan is None else plan
    (tmp_path / "split-plan.json").write_text(json.dumps(plan), encoding="utf-8")
    for number, record in records.items():
        (tmp_path / f"part-{number}.json").write_text(json.dumps(record), encoding="utf-8")
    if integration is _AUTO:
        integration = _clean_integration(plan, records)
    if integration is not _AUTO and integration is not _MISSING and integration is not None:
        (tmp_path / "integration.json").write_text(json.dumps(integration), encoding="utf-8")
    fake = tmp_path / "bin" / "gh"
    fake.parent.mkdir()
    fake.write_text(
        "#!/bin/sh\n"
        'echo "$*" >> calls\n'
        'case "$*" in\n'
        f"  *pulls/1/reviews*) cat >> posted; echo >> posted; {gh} ;;\n"
        f'  *pulls/1*) printf \'{{"head":{{"sha":"{current_head}"}}}}\\n\' ;;\n'
        "  *) exit 0 ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    output = tmp_path / "output"
    output.touch()
    done = _cli(
        *("verdict", "--plan", "split-plan.json", "--head", _HEAD, "--records", "."),
        *("--parts-result", parts_result, "--integration-result", integration_result),
        *("--repo", "o/r", "--pr", "1"),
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
    assert calls == (
        "api repos/o/r/pulls/1\napi repos/o/r/pulls/1/reviews --input -\n"
        if "integration" in inspect.signature(split_review.combine).parameters
        else "api repos/o/r/pulls/1/reviews --input -\n"
    )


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
    refuse_once = 'grep -c reviews calls | grep -qx 2 || { echo "gh: no (HTTP 422)" >&2; exit 1; }'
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


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"agent_terminal_verdict": "request_changes"}, 0),
        ({"findings": [{"severity": "Major"}]}, 0),
        ({"findings": [{"severity": "Critical", "start_line": "4"}]}, 0),
        ({"draft_notes": [{"severity": "Major"}]}, 0),
        ({"agent_terminal_verdict": "request_changes", "trajectory": None}, 0),
        ({}, 1),
        ({"findings": [{"severity": "Minor"}]}, 1),
        ({"agent_terminal_verdict": None, "decision": {"verdict": "failure"}}, 1),
    ],
)
def test_a_part_with_a_recorded_objection_is_not_retried_for_unread_lines(
    tmp_path: Path, changes: dict[str, Any], code: int
) -> None:
    """A retry replaces the part's record, so a clean one would erase the objection."""
    plan = _plan()
    (tmp_path / "split-plan.json").write_text(json.dumps(plan), encoding="utf-8")
    record = _record(plan["parts"][0], last=3)
    record["packet"].update(changes)
    (tmp_path / "part-1.json").write_text(json.dumps(record), encoding="utf-8")
    done = _cli(
        *("check-part", "--plan", "split-plan.json", "--part", "1"),
        *("--record", "part-1.json", "--head", _HEAD),
        cwd=tmp_path,
    )
    assert done.returncode == code
    # Either way the part stays unfinished, so the run cannot approve.
    assert "::error title=mergecraft split review part 1::" in done.stdout
    assert "read all its lines and reached a verdict" not in done.stdout
    assert _verdict(plan, {**_records(plan), 1: record})[0] == "neutral"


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
    # One file with one hunk is indivisible, so the fitting file stays whole.
    assert len(plan["parts"]) == 1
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
_INTEGRATION_NAME = "mergecraft split review (integration)"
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


def _jobs(
    plan: str = "success",
    integration: str = "success",
    verdict: str = "success",
    gate: str = "success",
) -> dict[str, Any]:
    names = {
        _PLAN_NAME: plan,
        _INTEGRATION_NAME: integration,
        _VERDICT_NAME: verdict,
        _GATE_NAME: gate,
    }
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
        _jobs(integration="failure"),
        _jobs(integration="skipped"),
        _jobs(verdict="failure"),
        _jobs(verdict="skipped"),
        _jobs(gate="failure"),
        _jobs(gate="skipped"),
        _jobs(plan="skipped"),
        {"jobs": [{"name": _PLAN_NAME, "conclusion": "success"}]},
        {
            "jobs": [
                {"name": _PLAN_NAME, "conclusion": "success"},
                {"name": _INTEGRATION_NAME, "conclusion": "failure"},
                {"name": _VERDICT_NAME, "conclusion": "success"},
                {"name": _GATE_NAME, "conclusion": "success"},
            ]
        },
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
    # Automatic split runs through the trusted pull_request_target review job;
    # manual split_parts dispatches keep the split-plan path.
    part = job(doc, "split-part")
    assert set(part["needs"]) == {"split-plan", "review"}
    part_if = " ".join(str(part["if"]).split())
    assert "github.event_name == 'workflow_dispatch' && inputs.split_parts" in part_if
    assert "needs.review.outputs.split_selected == 'true'" in part_if


def test_a_part_cannot_post_or_approve() -> None:
    doc = load_workflow(_WORKFLOW)
    assert set(job(doc, "split-part")["permissions"].values()) == {"read"}
    steps = [
        step
        for step in job(doc, "split-part")["steps"]
        if isinstance(step.get("uses"), str) and step["uses"].startswith("alexhawat/mergeCraft@")
    ]
    assert len(steps) == 2
    for step in steps:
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
    for name in ("split-plan", "split-part", "split-integration"):
        permissions = job(doc, name)["permissions"]
        assert "write" not in permissions.values(), f"{name} gained a write scope: {permissions}"
        assert "id-token" not in permissions, f"{name} must not request OIDC: {permissions}"


def test_the_part_steps_use_the_pinned_action() -> None:
    pin = load_workflow(_WORKFLOW)["env"]["MERGECRAFT_ACTION_SHA"]
    steps = [
        step
        for step in job(load_workflow(_WORKFLOW), "split-part")["steps"]
        if isinstance(step.get("uses"), str) and step["uses"].startswith("alexhawat/mergeCraft@")
    ]
    assert len(steps) == 2
    assert all(step["uses"].endswith(f"@{pin}") for step in steps)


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
    steps = job(load_workflow(_WORKFLOW), "split-part")["steps"]
    actions = [step for step in steps if step.get("id") in {"review_part", "review_part_retry"}]
    assert len(actions) == 2
    for action in actions:
        assert action["env"]["MERGECRAFT_SPLIT_PART_RANGES"] == "${{ matrix.lines }}"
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


def test_self_review_plans_in_shadow_with_explicit_manual_carry() -> None:
    from mergecraft.analyzers.settings_pin import repo_settings_from_text

    path = REPO_ROOT / ".mergecraft/config.yaml"
    policy = repo_settings_from_text(path.read_text(encoding="utf-8")).review.split_review
    assert policy.mode == "shadow"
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


def test_an_oversized_multi_hunk_file_is_split_only_between_hunks() -> None:
    diff = _multi_hunk_added("big.py", count=80, hunks=3)
    parts = split_review.plan_parts(diff, 3)
    assert [part["part"] for part in parts] == [1, 2, 3]
    header_lines = set(split_review._diff_hunk_lines(diff))
    checked_parts = list(parts[1:])
    assert checked_parts
    assert all(part["first_line"] in header_lines for part in checked_parts)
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
    assert ("gone.py", 0, 0) in rows
    assert ("mixed.py", 12, 12) in rows
    assert split_review.plan_parts(diff, 2) == parts


def test_a_single_hunk_larger_than_the_part_cap_stays_whole() -> None:
    diff = _added("small.py", 20) + _added("huge.py", 250)
    parts = split_review.plan_parts(diff, 4)
    assert _owners_by_path(parts) == {"huge.py": [2], "small.py": [1]}
    assert [part["part"] for part in parts] == [1, 2]
    huge = parts[1]
    assert huge["rows"] == [["huge.py", 1, 250]]
    assert split_review.plan_parts(diff, 4) == parts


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
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    git("switch", "-qc", "head")
    (tmp_path / "huge.py").write_text(
        "".join(f"line {number}\n" for number in range(120)), encoding="utf-8"
    )
    (tmp_path / "other.py").write_text("x\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "head")
    head = git("rev-parse", "HEAD")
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
    checks = [row[0] != "ignored.py" for part in plan["parts"] for row in part["rows"]]
    assert checks
    assert all(checks)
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


def test_the_plan_counts_the_lines_the_checkout_shows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reviewed tree can't make the plan and the reviewer's diff disagree."""
    from mergecraft.mcp.checkout import _git_review_diff

    def git(*args: str) -> str:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
        return subprocess.run(
            ["git", *identity, *args], cwd=tmp_path, check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init", "-q", "-b", "base")
    (tmp_path / "lib").mkdir()
    (tmp_path / ".gitattributes").write_text("*.py binary\n", encoding="utf-8")
    (tmp_path / ".gitmodules").write_text(
        '[submodule "lib"]\n\tpath = lib\n\turl = ./lib\n\tignore = all\n', encoding="utf-8"
    )
    git("add", ".gitattributes", ".gitmodules")
    git("update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},lib")
    git("commit", "-qm", "base")
    git("switch", "-qc", "head")
    (tmp_path / "app.py").write_text("one = 1\ntwo = 2\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("note\n", encoding="utf-8")
    git("add", "app.py", "notes.txt")
    git("update-index", "--cacheinfo", f"160000,{'2' * 40},lib")
    git("commit", "-qm", "head")
    monkeypatch.chdir(tmp_path)

    plan = split_review.build_plan(base="base", head="HEAD", parts=2)
    planned = split_review._reviewed_diff(
        base=git("rev-parse", "base"), merge_base=plan["merge_base"], head=plan["head_sha"]
    )

    shown, unreadable = _git_review_diff(["--merge-base", "base", "HEAD"], cwd=str(tmp_path))
    assert planned.text == shown
    assert "+two = 2\n" in shown
    assert unreadable == []
    assert {row[0] for part in plan["parts"] for row in part["rows"]} == {
        "app.py",
        "lib",
        "notes.txt",
    }


def test_a_failed_plan_diff_is_a_split_review_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    monkeypatch.chdir(tmp_path)

    with pytest.raises(split_review.SplitReviewError, match="git diff failed"):
        split_review._reviewed_diff(
            base="missing", merge_base="missing", head="missing", review=RepoSettings().review
        )


# ── integration verdict: request, answers and record ─────────────────────────


def _answers_payload(plan: dict[str, Any], records: dict[int, Any]) -> dict[str, Any]:
    request = _api("integration_request")(plan, records)
    return {
        "schema_version": 1,
        "kind": getattr(
            split_review,
            "INTEGRATION_VERDICT_KIND",
            "mergecraft-split-integration-verdict",
        ),
        "change_id": plan["change_id"],
        "head_sha": plan["head_sha"],
        "manifest_id": request["manifest_id"],
        "request_digest": request["request_digest"],
        "verdict": "approve",
        "answers": [
            {"edge_id": edge["id"], "status": "ok", "finding": None}
            for edge in request["required_edges"]
        ],
        "unchanged_consumers": [
            {"path": row["path"], "symbol": row["symbol"], "status": "ok", "finding": None}
            for row in request["unchanged_consumers"]
        ],
        "unknown_files": [
            {"path": row["path"], "status": "ok", "finding": None}
            for row in request["unknown_files"]
        ],
    }


def _integration_from_payload(
    plan: dict[str, Any],
    records: dict[int, Any],
    payload: dict[str, Any],
    *,
    outcome: str = "success",
    packet: object = _DEFAULT_PACKET,
) -> dict[str, Any]:
    return _api("integration_record")(
        plan,
        records,
        outcome=outcome,
        result=json.dumps(payload),
        packet=_integration_packet(plan) if packet is _DEFAULT_PACKET else packet,
    )


def test_integration_request_pins_manifest_head_findings_and_crossing_checks() -> None:
    plan = _plan()
    records = _records(plan)
    part_finding = _finding(message="a part finding", path="a.py", start_line=2, end_line=2)
    records[1]["packet"]["findings"] = [part_finding]
    request_fn = _api("integration_request")
    digest_fn = _api("manifest_digest")
    schema_fn = _api("integration_output_schema")
    request = request_fn(plan, records)
    assert request["kind"] == "mergecraft-split-integration-request"
    assert request["change_id"] == _CHANGE
    assert request["head_sha"] == _HEAD
    assert request["manifest_id"] == digest_fn(plan["manifest"])
    assert request == request_fn(plan, records)
    assert request["findings"]
    assert request["findings"][0]["message"] == "a part finding"
    assert request["findings"][0]["path"] == "a.py"
    assert [edge["id"] for edge in request["required_edges"]] == ["edge-import", "edge-test"]
    assert request["required_edges"][0]["question"].startswith("Does b.py still match")
    assert [row["path"] for row in request["unchanged_consumers"]] == ["a.py"]
    assert request["unchanged_consumers"][0]["consumers"] == [{"path": "old_caller.py", "line": 2}]
    assert request["unknown_files"] == [{"path": "logo.bin", "parts": []}]
    assert request["additional_questions"] == ["Reviewer question: does mix.py still match c.py?"]
    changed = _records(plan)
    assert request["request_digest"] != request_fn(plan, changed)["request_digest"]
    schema = schema_fn(request)
    assert schema["additionalProperties"] is False
    assert schema["required"] == [
        "schema_version",
        "kind",
        "change_id",
        "head_sha",
        "manifest_id",
        "request_digest",
        "verdict",
        "answers",
        "unchanged_consumers",
        "unknown_files",
    ]
    properties = schema["properties"]
    assert properties["change_id"] == {"const": _CHANGE}
    assert properties["head_sha"] == {"const": _HEAD}
    assert properties["manifest_id"] == {"const": request["manifest_id"]}
    assert properties["request_digest"] == {"const": request["request_digest"]}
    answers = properties["answers"]["items"]
    assert answers["additionalProperties"] is False
    assert answers["properties"]["edge_id"]["enum"] == ["edge-import", "edge-test"]
    assert set(answers["properties"]["status"]["enum"]) == {"ok", "problem", "cannot_tell"}


def test_integration_checks_accept_ok_problem_cannot_tell_and_reject_bad_answers() -> None:
    plan = _plan()
    records = _records(plan)
    check_fn = _api("check_integration")
    clean = check_fn(plan, records, _clean_integration(plan, records))
    assert clean.incomplete == []
    assert clean.objections == []
    assert clean.findings == []
    assert {row["status"] for row in clean.checks} == {"ok"}
    assert {row["kind"] for row in clean.checks} == {
        "edge",
        "unchanged_consumer",
        "unknown_file",
    }

    payload = _answers_payload(plan, records)
    minor = _finding(message="small cross-part issue", path="a.py", start_line=2, end_line=2)
    payload["answers"][0]["status"] = "problem"
    payload["answers"][0]["finding"] = minor
    checked = check_fn(plan, records, _integration_from_payload(plan, records, payload))
    assert checked.incomplete == []
    assert checked.objections == []
    assert [row["severity"] for row in checked.findings] == ["Minor"]
    assert checked.findings[0]["message"] == "small cross-part issue"

    payload = _answers_payload(plan, records)
    blocker = _finding(
        severity="Major", message="cross-part break", path="a.py", start_line=2, end_line=2
    )
    payload["answers"][0].update(status="problem", finding=blocker)
    checked = check_fn(plan, records, _integration_from_payload(plan, records, payload))
    assert checked.incomplete == []
    assert checked.objections
    assert "edge-import" in " ".join(checked.objections)

    payload = _answers_payload(plan, records)
    payload["answers"][0]["status"] = "cannot_tell"
    checked = check_fn(plan, records, _integration_from_payload(plan, records, payload))
    assert checked.incomplete
    assert "cannot tell" in " ".join(checked.incomplete).lower()
    assert "edge-import" in " ".join(checked.incomplete)

    payload = _answers_payload(plan, records)
    payload["answers"] = payload["answers"][1:]
    checked = check_fn(plan, records, _integration_from_payload(plan, records, payload))
    assert checked.incomplete
    assert "edge-import" in " ".join(checked.incomplete)

    payload = _answers_payload(plan, records)
    payload["answers"].append(dict(payload["answers"][0]))
    checked = check_fn(plan, records, _integration_from_payload(plan, records, payload))
    assert checked.incomplete
    assert "duplicate" in " ".join(checked.incomplete).lower()

    payload = _answers_payload(plan, records)
    payload["answers"].append({"edge_id": "foreign-edge", "status": "ok", "finding": None})
    checked = check_fn(plan, records, _integration_from_payload(plan, records, payload))
    assert checked.incomplete
    assert "foreign-edge" in " ".join(checked.incomplete)

    payload = _answers_payload(plan, records)
    payload["answers"][0]["status"] = "maybe"
    checked = check_fn(plan, records, _integration_from_payload(plan, records, payload))
    assert checked.incomplete
    assert "malformed" in " ".join(checked.incomplete).lower()

    payload = _answers_payload(plan, records)
    payload["answers"][0].update(status="problem", finding=None)
    checked = check_fn(plan, records, _integration_from_payload(plan, records, payload))
    assert checked.incomplete
    assert "malformed" in " ".join(checked.incomplete).lower()

    payload = _answers_payload(plan, records)
    payload["head_sha"] = _OTHER
    checked = check_fn(plan, records, _integration_from_payload(plan, records, payload))
    assert checked.incomplete
    assert "head" in " ".join(checked.incomplete).lower()

    payload = _answers_payload(plan, records)
    payload["manifest_id"] = "0" * 64
    checked = check_fn(plan, records, _integration_from_payload(plan, records, payload))
    assert checked.incomplete
    assert "manifest" in " ".join(checked.incomplete).lower()

    payload = _answers_payload(plan, records)
    payload["request_digest"] = "0" * 64
    checked = check_fn(plan, records, _integration_from_payload(plan, records, payload))
    assert checked.incomplete
    assert "request" in " ".join(checked.incomplete).lower()

    payload = _answers_payload(plan, records)
    payload.pop("request_digest")
    checked = check_fn(plan, records, _integration_from_payload(plan, records, payload))
    assert checked.incomplete
    assert "malformed" in " ".join(checked.incomplete).lower()

    record = _clean_integration(plan, records)
    record["head_sha"] = _OTHER
    checked = check_fn(plan, records, record)
    assert checked.incomplete
    assert "head" in " ".join(checked.incomplete).lower()

    payload = _answers_payload(plan, records)
    payload["verdict"] = "request_changes"
    checked = check_fn(plan, records, _integration_from_payload(plan, records, payload))
    assert checked.incomplete == []
    assert checked.objections

    payload = _answers_payload(plan, records)
    payload["unknown_files"] = []
    checked = check_fn(plan, records, _integration_from_payload(plan, records, payload))
    assert checked.incomplete
    assert "logo.bin" in " ".join(checked.incomplete)

    payload = _answers_payload(plan, records)
    payload["unchanged_consumers"] = []
    checked = check_fn(plan, records, _integration_from_payload(plan, records, payload))
    assert checked.incomplete
    assert "old_caller.py" in " ".join(checked.incomplete)

    stale = _clean_integration(plan, records)
    request = _api("integration_request")(plan, records)
    assert stale["manifest_id"] == request["manifest_id"]
    assert stale["head_sha"] == plan["head_sha"]
    records[1]["packet"]["findings"] = [_finding(message="changed after integration")]
    checked = check_fn(plan, records, stale)
    assert checked.incomplete
    assert "another request" in " ".join(checked.incomplete).lower()

    failed = _api("integration_record")(
        plan,
        records,
        outcome="failure",
        result=json.dumps({"outcome": "infra_error", "error": {"message": "provider down"}}),
        packet=None,
    )
    checked = check_fn(plan, records, failed)
    assert checked.incomplete
    checked = check_fn(plan, records, None)
    assert checked.incomplete
    assert "integration" in " ".join(checked.incomplete).lower()

    clean_packet = _integration_packet(plan)
    packet_cases: list[tuple[str, object]] = [
        ("missing", None),
        ("malformed", ["not", "a", "mapping"]),
        ("stale", _integration_packet(plan, change_id="o/r#999")),
        ("wrong-head", _integration_packet(plan, reviewed_head_sha=_OTHER)),
        (
            "terminal-verdict",
            _integration_packet(plan, agent_terminal_verdict="approve"),
        ),
        ("decision-success", _integration_packet(plan, decision={"verdict": "success"})),
        ("decision-failure", _integration_packet(plan, decision={"verdict": "failure"})),
        ("draft-notes", _integration_packet(plan, draft_notes=[_finding()])),
        (
            "no-set-output",
            _integration_packet(plan, trajectory={"tool_calls": [{"tool": "shell", "ok": True}]}),
        ),
        (
            "failed-set-output",
            _integration_packet(
                plan,
                trajectory={"tool_calls": [{"tool": "set_output", "ok": False, "error": "bad"}]},
            ),
        ),
        (
            "set-output-then-failed",
            _integration_packet(
                plan,
                trajectory={
                    "tool_calls": [
                        {"tool": "set_output", "ok": True},
                        {"tool": "set_output", "ok": False, "error": "bad"},
                    ]
                },
            ),
        ),
        (
            "no-trajectory",
            {key: value for key, value in clean_packet.items() if key != "trajectory"},
        ),
    ]
    checked_cases: list[tuple[str, Any]] = []
    for name, packet in packet_cases:
        record = _integration_from_payload(
            plan, records, _answers_payload(plan, records), packet=packet
        )
        checked_cases.append((name, check_fn(plan, records, record)))
    assert checked_cases
    assert all(checked.incomplete for _name, checked in checked_cases)
    assert all(
        "packet" in " ".join(checked.incomplete).lower()
        or "integration" in " ".join(checked.incomplete).lower()
        for _name, checked in checked_cases
    )

    record = _api("integration_record")(
        plan,
        records,
        outcome="success",
        result=json.dumps(
            {
                "outcome": "infra_error",
                "error": {"code": "infra_error", "message": "provider down"},
            }
        ),
        packet=clean_packet,
    )
    checked = check_fn(plan, records, record)
    assert checked.incomplete
    assert "malformed" in " ".join(checked.incomplete).lower()


def test_integration_record_cli_binds_request_and_keeps_structured_result(
    tmp_path: Path,
) -> None:
    plan = _plan()
    records = _records(plan)
    payload = _answers_payload(plan, records)
    packet = _integration_packet(plan)
    (tmp_path / "split-plan.json").write_text(json.dumps(plan), encoding="utf-8")
    for number, record in records.items():
        (tmp_path / f"part-{number}.json").write_text(json.dumps(record), encoding="utf-8")
    (tmp_path / "packet.json").write_text(json.dumps(packet), encoding="utf-8")
    output = tmp_path / "output"
    output.touch()
    done = _cli(
        *("record-integration", "--plan", "split-plan.json", "--records", "."),
        *("--head", _HEAD, "--packet", "packet.json", "--out", "integration.json"),
        cwd=tmp_path,
        env={
            "GITHUB_OUTPUT": str(output),
            "INTEGRATION_OUTCOME": "success",
            "INTEGRATION_RESULT": json.dumps(payload),
        },
    )
    assert done.returncode == 0, done.stderr
    record = json.loads((tmp_path / "integration.json").read_text(encoding="utf-8"))
    request = _api("integration_request")(plan, records)
    assert record["change_id"] == _CHANGE
    assert record["head_sha"] == _HEAD
    assert record["manifest_id"] == request["manifest_id"]
    assert record["request_digest"] == request["request_digest"]
    assert record["outcome"] == "success"
    assert json.loads(record["result"]) == payload
    assert record["packet"] == packet
    checked = _api("check_integration")(plan, records, record)
    assert checked.incomplete == []
    assert checked.objections == []

    oversized_output = tmp_path / "oversized-output"
    oversized_output.touch()
    done = _cli(
        *("record-integration", "--plan", "split-plan.json", "--records", "."),
        *("--head", _HEAD, "--packet", "packet.json", "--out", "too-big.json"),
        cwd=tmp_path,
        env={
            "GITHUB_OUTPUT": str(oversized_output),
            "INTEGRATION_OUTCOME": "success",
            "INTEGRATION_RESULT": "x"
            * (getattr(split_review, "MAX_INTEGRATION_RESULT_BYTES", 0) + 1),
        },
    )
    assert done.returncode == 0, done.stderr
    record = json.loads((tmp_path / "too-big.json").read_text(encoding="utf-8"))
    assert record["outcome"] != "success"
    assert record["result"] == ""
    checked = _api("check_integration")(plan, records, record)
    assert checked.incomplete
    assert "integration" in " ".join(checked.incomplete).lower()


def test_integration_job_is_read_only_staged_and_uses_the_pinned_action() -> None:
    doc = load_workflow(_WORKFLOW)
    integration = job(doc, "split-integration")
    assert set(integration["needs"]) == {"split-plan", "split-part", "review"}
    assert integration["permissions"] == {
        "contents": "read",
        "actions": "read",
        "pull-requests": "read",
        "issues": "read",
    }
    assert "write" not in integration["permissions"].values()
    assert "id-token" not in integration["permissions"]
    pin = doc["env"]["MERGECRAFT_ACTION_SHA"]
    action = _step("split-integration", uses="alexhawat/mergeCraft@")
    assert action["uses"].endswith(f"@{pin}")
    assert action["continue-on-error"] is True
    assert action["with"]["token"] == "${{ github.token }}"
    assert action["with"]["status_checks"] == "disabled"
    assert action["with"]["model_pin"] == "enabled"
    assert action["with"]["prompt"] == "${{ steps.integration.outputs.payload }}"
    assert action["with"]["output_schema"] == "${{ steps.integration.outputs.schema }}"
    prepare = _step("split-integration", name="Stage the plan and prepare the integration request")
    assert '"${RESERVATION_PYTHON}" -I' in prepare["run"]
    assert "RESERVATION_PYTHON" in prepare["env"]
    assert "integration-input" in prepare["run"]
    assert "integration-payload" in prepare["run"]
    record = _step("split-integration", name="Record the integration result")
    assert record["env"]["INTEGRATION_RESULT"].endswith(".outputs.result }}")
    assert record["env"]["INTEGRATION_OUTCOME"].endswith(".outcome }}")
    assert record["env"]["EMITTED_PACKET"].endswith(".outputs.evidence_packet != '' }}")
    assert "record-integration" in record["run"]
    upload = _step("split-integration", uses="actions/upload-artifact@")
    assert upload["with"]["name"] == "mergecraft-split-review-integration"
    assert "integration.json" in upload["with"]["path"]
    assert "split-integration" in job(doc, "split-verdict")["needs"]
    assert "!inputs.split_only" in job(doc, "split-integration")["if"]
    checked_steps = list(integration["steps"])
    assert checked_steps
    assert all("${{" not in str(step.get("run", "")) for step in checked_steps), (
        "untrusted expressions must stay out of run"
    )
    combine = _step("split-verdict", name="Combine the parts and publish one review")
    assert combine["env"]["INTEGRATION_RESULT"] == "${{ needs.split-integration.result }}"
    assert '--integration-result "${INTEGRATION_RESULT}"' in combine["run"]


def test_integration_prompt_and_schema_are_bounded_and_built_as_data() -> None:
    plan = _plan()
    records = _records(plan)
    prepare = _api("integration_input")
    prepared = prepare(plan, records, head=_HEAD)
    assert prepared["request"]["change_id"] == _CHANGE
    assert prepared["request"]["head_sha"] == _HEAD
    prompt = prepared["prompt"]
    assert "select_mode" in prompt
    assert "Plan" in prompt
    assert "set_output" in prompt
    assert "Do not submit" in prompt or "not a pull request review" in prompt.lower()
    assert "edge-import" in prompt
    assert "old_caller.py" in prompt
    assert "logo.bin" in prompt
    assert "Reviewer question: does mix.py still match c.py?" in prompt
    schema_text = json.dumps(prepared["schema"], sort_keys=True, separators=(",", ":"))
    assert len(schema_text.encode("utf-8")) <= split_review.MAX_INTEGRATION_SCHEMA_BYTES
    assert len(prompt.encode("utf-8")) <= split_review.MAX_INTEGRATION_PROMPT_BYTES
    payload = json.loads(_api("integration_payload")(prompt, pr_number=7))
    assert payload["~mergecraft"] is True
    assert payload["prompt"] == prompt
    assert payload["event"]["issue_number"] == 7
    assert payload["event"]["is_pr"] is True
    assert payload["event"]["trigger"] == "workflow_dispatch"

    huge_prompt = _plan()
    huge_prompt["manifest"]["additional_questions"] = ["x" * 250_000]
    with pytest.raises(split_review.SplitReviewError, match="prompt"):
        prepare(huge_prompt, _records(huge_prompt), head=_HEAD)

    huge_schema = _plan()
    huge_schema["manifest"]["edges"] = [
        {
            "id": f"edge-{number:016x}",
            "kind": "python_import",
            "owners": [1, 2],
            "from": {"part": 1, "path": "a.py", "line": 1},
            "to": {"part": 2, "path": "b.py", "line": None},
            "question": "Does this crossing still hold?",
        }
        for number in range(3_000)
    ]
    with pytest.raises(split_review.SplitReviewError, match="schema"):
        prepare(huge_schema, _records(huge_schema), head=_HEAD)

    with pytest.raises(split_review.SplitReviewError, match="head"):
        prepare(plan, records, head=_OTHER)


@pytest.mark.asyncio
async def test_the_pinned_action_returns_set_output_without_posting_a_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The offline contract the integration run relies on: Plan mode + set_output."""
    from mergecraft.mcp.output import set_output_tool
    from mergecraft.mcp.rpc import dispatch_mcp_rpc
    from tests.support.publication import RecordingReviewGitHub, publication_ctx, run_ctx_for

    event = tmp_path / "event.json"
    event.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    github = RecordingReviewGitHub()
    ctx = publication_ctx(
        tmp_path,
        github=github,
        trust_tier="trusted",
        pr_approve_enabled=True,
        mode="Plan",
    )
    schema = {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "type": "object",
        "additionalProperties": False,
        "required": ["schema_version", "kind", "change_id", "head_sha", "manifest_id"],
        "properties": {
            "schema_version": {"const": 1},
            "kind": {"const": "mergecraft-split-integration-verdict"},
            "change_id": {"const": "acme/demo#7"},
            "head_sha": {"const": "abc123"},
            "manifest_id": {"const": "b" * 64},
        },
    }
    payload = {
        "schema_version": 1,
        "kind": "mergecraft-split-integration-verdict",
        "change_id": "acme/demo#7",
        "head_sha": "abc123",
        "manifest_id": "b" * 64,
    }
    tool = set_output_tool(ctx, schema)
    reply = await dispatch_mcp_rpc(
        77,
        "tools/call",
        {"name": "set_output", "arguments": payload},
        tools=[tool],
        by_name={"set_output": tool},
        tool_ctx=ctx,
        validators={},
    )
    assert "result" in reply
    assert "error" not in reply
    run = main_mod.RunContext(
        settings=RepoSettings(),
        tool_context=ctx,
        tool_state=ctx.tool_state,
        run_ctx=run_ctx_for(ctx),
        tmpdir=ctx.tmpdir,
    )
    finalized = await main_mod._finalize(run, AgentResult(success=True, output="model prose"))
    assert finalized.success is True
    assert finalized.outcome is not None
    assert finalized.outcome.value == "passed"
    assert finalized.result == json.dumps(payload)
    assert github.review_payloads == []
    assert github.review_updates == []
    assert finalized.evidence_packet_path is not None
    packet = json.loads(
        await asyncio.to_thread(Path(finalized.evidence_packet_path).read_text, "utf-8")
    )
    assert packet["change_id"] == "acme/demo#7"
    assert packet["reviewed_head_sha"] == "abc123"
    assert packet["agent_terminal_verdict"] is None
    assert packet["decision"]["verdict"] == "neutral"
    calls = packet["trajectory"]["tool_calls"]
    assert calls[-1]["tool"] == "set_output"
    assert calls[-1]["ok"] is True


def test_manual_split_reserves_the_integration_run_before_workers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def git(*args: str) -> str:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
        return subprocess.run(
            ["git", *identity, *args], cwd=tmp_path, check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init", "-q")
    config = tmp_path / ".mergecraft/config.yaml"
    config.parent.mkdir()
    config.write_text(
        "review:\n  splitReview:\n    mode: manual\n    maxParts: 4\n    maxRuns: 2\n",
        encoding="utf-8",
    )
    git("add", "-A")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(split_review.SplitReviewError, match="maxRuns"):
        split_review.require_manual_split(base, parts=2, carry=False)
    config.write_text(
        "review:\n  splitReview:\n    mode: manual\n    maxParts: 4\n    maxRuns: 3\n",
        encoding="utf-8",
    )
    git("add", "-A")
    git("commit", "-qm", "raise")
    split_review.require_manual_split(git("rev-parse", "HEAD"), parts=2, carry=False)


# ── combine, reuse and publication with the integration verdict ──────────────


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("unanswered-edge", "edge-import"),
        ("cannot-tell", "cannot tell"),
        ("malformed", "malformed"),
        ("duplicate", "duplicate"),
        ("foreign", "foreign-edge"),
        ("wrong-record-head", "head"),
        ("wrong-answer-head", "head"),
        ("wrong-manifest", "manifest"),
        ("wrong-request-digest", "request"),
        ("failed-run", "integration"),
        ("missing-unknown", "logo.bin"),
        ("missing-consumer", "old_caller.py"),
        ("bad-kind", "malformed"),
        ("missing-packet", "packet"),
        ("stale-packet", "packet"),
        ("contradictory-packet", "packet"),
        ("partial-packet", "packet"),
        ("fallback-result", "malformed"),
        ("wrong-change", "pull request"),
    ],
)
def test_combine_returns_neutral_for_missing_stale_or_bad_integration(
    case: str, expected: str
) -> None:
    plan = _plan()
    records = _records(plan)
    payload = _answers_payload(plan, records)
    if case == "unanswered-edge":
        payload["answers"] = payload["answers"][1:]
        record = _integration_from_payload(plan, records, payload)
    elif case == "cannot-tell":
        payload["answers"][0]["status"] = "cannot_tell"
        record = _integration_from_payload(plan, records, payload)
    elif case == "malformed":
        payload["answers"][0]["status"] = "approved"
        record = _integration_from_payload(plan, records, payload)
    elif case == "duplicate":
        payload["answers"].append(dict(payload["answers"][0]))
        record = _integration_from_payload(plan, records, payload)
    elif case == "foreign":
        payload["answers"].append({"edge_id": "foreign-edge", "status": "ok", "finding": None})
        record = _integration_from_payload(plan, records, payload)
    elif case == "wrong-record-head":
        record = _clean_integration(plan, records)
        record["head_sha"] = _OTHER
    elif case == "wrong-answer-head":
        payload["head_sha"] = _OTHER
        record = _integration_from_payload(plan, records, payload)
    elif case == "wrong-manifest":
        payload["manifest_id"] = "0" * 64
        record = _integration_from_payload(plan, records, payload)
    elif case == "wrong-request-digest":
        payload["request_digest"] = "0" * 64
        record = _integration_from_payload(plan, records, payload)
    elif case == "wrong-change":
        payload["change_id"] = "o/r#999"
        record = _integration_from_payload(plan, records, payload)
    elif case == "failed-run":
        record = _api("integration_record")(
            plan,
            records,
            outcome="failure",
            result=json.dumps({"outcome": "infra_error", "error": {"message": "down"}}),
            packet=None,
        )
    elif case == "missing-packet":
        record = _integration_from_payload(plan, records, payload, packet=None)
    elif case == "stale-packet":
        record = _integration_from_payload(
            plan, records, payload, packet=_integration_packet(plan, change_id="o/r#999")
        )
    elif case == "contradictory-packet":
        record = _integration_from_payload(
            plan,
            records,
            payload,
            packet=_integration_packet(plan, agent_terminal_verdict="approve"),
        )
    elif case == "partial-packet":
        record = _integration_from_payload(
            plan,
            records,
            payload,
            packet=_integration_packet(plan, trajectory={"tool_calls": []}),
        )
    elif case == "fallback-result":
        record = _api("integration_record")(
            plan,
            records,
            outcome="success",
            result=json.dumps(
                {"outcome": "infra_error", "error": {"code": "infra_error", "message": "down"}}
            ),
            packet=_integration_packet(plan),
        )
    elif case == "missing-unknown":
        payload["unknown_files"] = []
        record = _integration_from_payload(plan, records, payload)
    elif case == "missing-consumer":
        payload["unchanged_consumers"] = []
        record = _integration_from_payload(plan, records, payload)
    else:
        payload["kind"] = "other"
        record = _integration_from_payload(plan, records, payload)
    verdict, reasons = _verdict(plan, records, integration=record)
    assert verdict == "neutral"
    assert expected in reasons.lower()


def test_combine_requires_an_integration_verdict_and_a_matching_request() -> None:
    plan = _plan()
    records = _records(plan)
    verdict, reasons = _verdict(plan, records, integration=None)
    assert verdict == "neutral"
    assert "integration" in reasons.lower()
    stale = _clean_integration(plan, records)
    request = _api("integration_request")(plan, records)
    assert stale["manifest_id"] == request["manifest_id"]
    assert stale["head_sha"] == plan["head_sha"]
    records[1]["packet"]["findings"] = [_finding(message="after integration")]
    verdict, reasons = _verdict(plan, records, integration=stale)
    assert verdict == "neutral"
    assert "another request" in reasons.lower()


def test_integration_reads_cannot_fill_a_part_read_gap_or_reverse_an_objection() -> None:
    assert "integration" in inspect.signature(split_review.combine).parameters, (
        "combine does not yet consume the integration verdict"
    )
    plan = _plan()
    records = _records(plan)
    part = plan["parts"][0]
    final = max(
        line
        for entry in parse_diff_toc(_DIFF)
        for line, _ in entry.line_map
        if part["first_line"] <= line <= part["last_line"]
    )
    records[part["part"]] = _record(part, last=final - 1)
    integration = _clean_integration(plan, records)
    integration["packet"] = _integration_packet(
        plan,
        coverage={
            "complete": True,
            "uncovered": [],
            "hunks_total": plan["hunks_total"],
            "added_lines_total": plan["added_lines_total"],
            "hunks_covered": plan["hunks_total"],
            "lines_covered": 0,
            "lines_total": 0,
        },
    )
    verdict, reasons = _verdict(plan, records, integration=integration)
    assert verdict == "neutral"
    assert "not read" in reasons or "unread" in reasons

    records = _records(plan)
    records[2]["packet"]["agent_terminal_verdict"] = "request_changes"
    verdict, reasons = _verdict(plan, records)
    assert verdict == "failure"
    assert "requested changes" in reasons


def test_integration_blocking_problem_fails_and_a_minor_problem_does_not() -> None:
    plan = _plan()
    records = _records(plan)
    payload = _answers_payload(plan, records)
    payload["answers"][0].update(
        status="problem",
        finding=_finding(
            severity="Major",
            message="cross-part blocker",
            path="a.py",
            start_line=2,
            end_line=2,
        ),
    )
    blocking = _integration_from_payload(plan, records, payload)
    verdict, reasons = _verdict(plan, records, integration=blocking)
    assert verdict == "failure"
    assert "blocking" in reasons.lower() or "problem" in reasons.lower()

    payload = _answers_payload(plan, records)
    payload["answers"][0].update(
        status="problem",
        finding=_finding(
            severity="Minor",
            message="small cross-part issue",
            path="a.py",
            start_line=2,
            end_line=2,
        ),
    )
    minor = _integration_from_payload(plan, records, payload)
    verdict, reasons = _verdict(plan, records, integration=minor)
    assert (verdict, reasons) == ("success", "")

    payload = _answers_payload(plan, records)
    payload["verdict"] = "request_changes"
    objected = _integration_from_payload(plan, records, payload)
    verdict, reasons = _verdict(plan, records, integration=objected)
    assert verdict == "failure"
    assert "requested changes" in reasons


def test_clean_and_carried_controls_are_accepted_with_clean_crossing_answers() -> None:
    plan = _plan()
    records = _records(plan)
    assert _verdict(plan, records) == ("success", "")
    carried = _carried_plan()
    carried_records = {
        part["part"]: _record(part, ranges=part["ranges"]) for part in carried["parts"]
    }
    assert _verdict(carried, carried_records) == ("success", "")
    # A generated-only exclusion is not a read gap.
    generated = _records(plan)
    generated[1]["packet"]["coverage"]["uncovered"].append(
        {"path": "a.py", "start_line": 99, "end_line": 99, "cause": "excluded_generated"}
    )
    assert _verdict(plan, generated) == ("success", "")


def test_duplicate_integration_and_part_findings_merge_and_keep_blockers() -> None:
    plan = _plan()
    records = _records(plan)
    records[1]["packet"]["findings"] = [
        _finding(severity="Major", message="same defect", path="a.py", start_line=5, end_line=5)
    ]
    payload = _answers_payload(plan, records)
    payload["answers"][0].update(
        status="problem",
        finding=_finding(
            severity="Critical", message="same defect", path="a.py", start_line=5, end_line=5
        ),
    )
    payload["answers"][1].update(
        status="problem",
        finding=_finding(
            severity="Major", message="other defect", path="b.py", start_line=5, end_line=5
        ),
    )
    record = _integration_from_payload(plan, records, payload)
    verdict, reasons = _verdict(plan, records, integration=record)
    assert verdict == "failure"
    review = _render(
        plan,
        [records[number]["packet"] for number in sorted(records)],
        verdict,
        reasons,
        records=records,
        integration=record,
    )
    assert len(review["comments"]) == 2
    by_path = {comment["path"]: comment for comment in review["comments"]}
    assert set(by_path) == {"a.py", "b.py"}
    assert "**Critical**" in by_path["a.py"]["body"]
    assert "same defect" in by_path["a.py"]["body"]
    assert "**Major**" in by_path["b.py"]["body"]
    assert "2 finding(s), 2 of them commented inline" in review["body"]


def test_published_review_lists_coverage_carry_edges_answers_runs_and_cost(
    tmp_path: Path,
) -> None:
    plan = _carried_plan()
    records = {part["part"]: _record(part, ranges=part["ranges"]) for part in plan["parts"]}
    for record in records.values():
        record["packet"]["run_metrics"] = {
            "recorded_cost_usd": 0.1,
            "cost_availability": "available",
        }
    payload = _answers_payload(plan, records)
    payload["answers"][0].update(
        status="problem",
        finding=_finding(
            severity="Major", message="cross-part blocker", path="a.py", start_line=2, end_line=2
        ),
    )
    integration = _integration_from_payload(
        plan,
        records,
        payload,
        packet=_integration_packet(
            plan,
            run_metrics={"recorded_cost_usd": 0.05, "cost_availability": "available"},
            coverage={"complete": True, "uncovered": []},
        ),
    )
    code, output, posted = _run_verdict(tmp_path, records, integration=integration, plan=plan)
    assert (code, len(posted)) == (1, 1)
    assert "approval_verdict=failure" in output
    body = posted[0]["body"]
    assert "**Coverage by part**" in body
    checked_parts = list(plan["parts"])
    assert checked_parts
    assert all(f"Part {part['part']}:" in body for part in checked_parts)
    assert "**1 of 5 files were not reviewed again.**" in body
    assert "**Crossing checks**" in body
    checked_edges = list(plan["manifest"]["edges"])
    assert checked_edges
    assert all(edge["id"] in body and edge["question"] in body for edge in checked_edges)
    assert "ok" in body
    assert "problem" in body
    expected_cost = round(0.1 * len(plan["parts"]) + 0.05, 2)
    assert f"${expected_cost:.2f} USD" in body
    assert f"Runs: {len(plan['parts']) + 1} of {plan['max_runs']}" in body
    assert "Reviewer question: does mix.py still match c.py?" in body


def test_unresolved_checks_and_missing_answers_are_listed_in_the_review() -> None:
    plan = _plan()
    records = _records(plan)
    payload = _answers_payload(plan, records)
    payload["answers"] = payload["answers"][1:]
    payload["answers"][0]["status"] = "cannot_tell"
    payload["unknown_files"] = []
    record = _integration_from_payload(plan, records, payload)
    verdict, reasons = _verdict(plan, records, integration=record)
    assert verdict == "neutral"
    review = _render(
        plan,
        [records[number]["packet"] for number in sorted(records)],
        verdict,
        reasons,
        records=records,
        integration=record,
    )
    body = review["body"]
    assert "**Crossing checks**" in body
    assert "unanswered" in body
    assert "cannot_tell" in body
    assert "**Unresolved checks**" in body
    assert "edge-import" in body
    assert "logo.bin" in body


def test_verdict_rechecks_the_pull_request_head_before_publication(tmp_path: Path) -> None:
    records = _records(_plan())
    code, output, posted = _run_verdict(tmp_path, records, current_head=_OTHER)
    assert (code, posted) == (1, [])
    assert "approval_verdict=neutral" in output


def test_carry_is_invalidated_when_a_required_edge_connects_a_changed_neighbor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert "integration" in inspect.signature(split_review.combine).parameters, (
        "combine does not yet consume the rebuilt plan's integration verdict"
    )

    def git(*args: str) -> str:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
        return subprocess.run(
            ["git", *identity, *args], cwd=tmp_path, check=True, capture_output=True, text=True
        ).stdout.strip()

    def commit(files: dict[str, str]) -> str:
        for name, text in files.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", "change")
        return git("rev-parse", "HEAD").strip()

    def body(prefix: str, count: int) -> str:
        return "".join(f"{prefix} {number}\n" for number in range(count))

    git("init", "-q", "-b", "base")
    (tmp_path / ".mergecraft").mkdir()
    (tmp_path / ".mergecraft/config.yaml").write_text(
        "review:\n  splitReview:\n    mode: manual\n    maxParts: 10\n"
        "    maxRuns: 24\n    carry: unchangedFiles\n",
        encoding="utf-8",
    )
    commit(
        {
            "dep.py": "def helper():\n    return 1\n",
            "user.py": "from dep import helper\n\nprint(helper())\n",
            "other.py": body("other", 5),
            "stable.py": body("stable", 5),
        }
    )
    git("switch", "-qc", "head")
    old_head = commit(
        {
            "dep.py": "def helper():\n    return 1\n" + body("dep head one", 60),
            "user.py": "from dep import helper\n\nprint(helper())\n" + body("user", 60),
            "other.py": body("other", 5) + body("other head one", 60),
            "stable.py": body("stable", 5) + body("stable head one", 60),
        }
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    out = str(tmp_path / ".git" / "plan.json")

    def plan_again(*extra: str) -> dict[str, Any]:
        command = ["plan", "--base", "base", "--head", "HEAD", "--parts", "4"]
        assert split_review.main([*command, "--change-id", _CHANGE, "--out", out, *extra]) == 0, (
            capsys.readouterr().err
        )
        return json.loads(Path(out).read_text(encoding="utf-8"))

    old = plan_again()
    assert old["carried"] == []
    assert any(edge["kind"] == "python_import" for edge in old["manifest"]["edges"])
    diff = git("diff", old["merge_base"], old_head)
    folder = tmp_path / ".git" / "earlier"
    folder.mkdir()
    (folder / "split-plan.json").write_text(json.dumps(old), encoding="utf-8")
    for part in old["parts"]:
        record = _record(part, diff=diff)
        record["packet"]["change_id"] = _CHANGE
        record["packet"]["reviewed_head_sha"] = old_head
        (folder / f"part-{part['part']}.json").write_text(json.dumps(record), encoding="utf-8")
    commit({"dep.py": (tmp_path / "dep.py").read_text(encoding="utf-8") + "dep head two\n"})
    new = plan_again(
        "--carry-from",
        str(folder),
        "--carry-run",
        "77",
        "--carry-head",
        old_head,
    )
    assert [row["path"] for row in new["carried"]] == ["other.py", "stable.py"]
    owners = {
        path: sorted(
            {part["part"] for part in new["parts"] for row in part["rows"] if row[0] == path}
        )
        for path in ("dep.py", "user.py")
    }
    assert owners["dep.py"]
    assert owners["user.py"]
    assert set(owners["dep.py"]).isdisjoint(owners["user.py"])
    edges = new["manifest"]["edges"]
    import_edges = [edge for edge in edges if edge["kind"] == "python_import"]
    assert import_edges
    assert all(
        {edge["from"]["part"], edge["to"]["part"]} == set(owners["dep.py"] + owners["user.py"])
        for edge in import_edges
    )
    assert edges
    assert all(edge["from"]["part"] != 0 and edge["to"]["part"] != 0 for edge in edges)


@pytest.mark.parametrize("job_result", ["failure", "skipped", "cancelled", ""])
def test_verdict_requires_the_current_integration_job_to_have_succeeded(
    tmp_path: Path, job_result: str
) -> None:
    code, output, posted = _run_verdict(tmp_path, _records(_plan()), integration_result=job_result)
    assert (code, posted) == (1, [])
    assert "approval_verdict=neutral" in output


def test_verdict_rejects_stale_integration_artifact_after_part_findings_change(
    tmp_path: Path,
) -> None:
    plan = _plan()
    records = _records(plan)
    integration = _clean_integration(plan, records)
    records[2]["packet"]["findings"] = [
        _finding(message="changed after integration", path="a.py", start_line=2, end_line=2)
    ]
    code, output, posted = _run_verdict(tmp_path, records, integration=integration, plan=plan)
    assert (code, posted) == (1, [])
    assert "approval_verdict=neutral" in output


def test_integration_input_cli_writes_bounded_serialized_files_and_payload(
    tmp_path: Path,
) -> None:
    plan = _plan()
    records = _records(plan)
    (tmp_path / "split-plan.json").write_text(json.dumps(plan), encoding="utf-8")
    for number, record in records.items():
        (tmp_path / f"part-{number}.json").write_text(json.dumps(record), encoding="utf-8")
    done = _cli(
        *("integration-input", "--plan", "split-plan.json", "--records", "."),
        *("--head", _HEAD, "--out", "request.json", "--schema-out", "schema.json"),
        *("--prompt-out", "prompt.txt"),
        cwd=tmp_path,
    )
    assert done.returncode == 0, done.stderr
    prepared = _api("integration_input")(plan, records, head=_HEAD)
    schema_bytes = (tmp_path / "schema.json").read_bytes()
    prompt_bytes = (tmp_path / "prompt.txt").read_bytes()
    assert len(schema_bytes) == prepared["schema_bytes"]
    assert len(schema_bytes) <= split_review.MAX_INTEGRATION_SCHEMA_BYTES
    assert len(prompt_bytes) == prepared["prompt_bytes"]
    assert len(prompt_bytes) <= split_review.MAX_INTEGRATION_PROMPT_BYTES
    request = json.loads((tmp_path / "request.json").read_text(encoding="utf-8"))
    schema = json.loads(schema_bytes)
    assert request == prepared["request"]
    assert schema == prepared["schema"]
    assert request["request_digest"] == schema["properties"]["request_digest"]["const"]
    payload_path = tmp_path / "payload.json"
    payload_done = _cli(
        "integration-payload",
        "--prompt",
        "prompt.txt",
        "--pr",
        "7",
        "--out",
        "payload.json",
        cwd=tmp_path,
    )
    assert payload_done.returncode == 0, payload_done.stderr
    payload = json.loads(payload_path.read_text(encoding="utf-8"))
    assert payload["prompt"] == prompt_bytes.decode("utf-8")
    assert payload["event"]["issue_number"] == 7


def _parse_github_output(text: str) -> dict[str, str]:
    lines = text.splitlines()
    values: dict[str, str] = {}
    index = 0
    while index < len(lines):
        line = lines[index]
        if "<<" in line:
            name, delimiter = line.split("<<", 1)
            if not delimiter or not name or line != f"{name}<<{delimiter}":
                pytest.fail(f"invalid GITHUB_OUTPUT heredoc header: {line!r}")
            index += 1
            body: list[str] = []
            while index < len(lines) and lines[index] != delimiter:
                body.append(lines[index])
                index += 1
            if index >= len(lines):
                pytest.fail(f"missing heredoc delimiter {delimiter!r}")
            values[name] = "\n".join(body)
            index += 1
        elif "=" in line:
            name, value = line.split("=", 1)
            if not name:
                pytest.fail(f"invalid GITHUB_OUTPUT key line: {line!r}")
            values[name] = value
            index += 1
        else:
            pytest.fail(f"invalid GITHUB_OUTPUT line: {line!r}")
    return values


def test_workflow_staging_shell_emits_standalone_delimiters_and_valid_json(
    tmp_path: Path,
) -> None:
    import shutil

    plan = _plan()
    records = _records(plan)
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy(_SCRIPT, repo / "scripts" / "split_review.py")
    runner_temp = tmp_path / "runner"
    (runner_temp / "split-plan").mkdir(parents=True)
    (runner_temp / "split-plan" / "split-plan.json").write_text(json.dumps(plan), encoding="utf-8")
    (runner_temp / "split-parts").mkdir()
    for number, record in records.items():
        (runner_temp / "split-parts" / f"part-{number}.json").write_text(
            json.dumps(record), encoding="utf-8"
        )
    output = tmp_path / "github-output"
    output.touch()
    step = _step("split-integration", name="Stage the plan and prepare the integration request")
    done = subprocess.run(
        ["bash", "-c", step["run"]],
        cwd=repo,
        env={
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(tmp_path / "home"),
            "RUNNER_TEMP": str(runner_temp),
            "GITHUB_RUN_ID": "424242",
            "GITHUB_SHA": _OTHER,
            "HEAD_SHA": _HEAD,
            "PR_NUMBER": "7",
            "RESERVATION_PYTHON": "python3",
            "GITHUB_OUTPUT": str(output),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    raw = output.read_text(encoding="utf-8")
    assert "}MERGECRAFT_SCHEMA_EOF" not in raw
    assert "}MERGECRAFT_PAYLOAD_EOF" not in raw
    parsed = _parse_github_output(raw)
    assert {"root", "sha256", "schema", "payload"} <= set(parsed)
    schema = json.loads(parsed["schema"])
    payload = json.loads(parsed["payload"])
    root = Path(parsed["root"])
    request = json.loads((root / "integration-request.json").read_text(encoding="utf-8"))
    assert schema["properties"]["request_digest"]["const"] == request["request_digest"]
    assert payload["event"]["issue_number"] == 7
    assert payload["event"]["is_pr"] is True
    assert payload["~mergecraft"] is True
    assert payload["prompt"].startswith("You are the integration reviewer")
    payload_limit = getattr(split_review, "MAX_INTEGRATION_PAYLOAD_BYTES", None)
    assert payload_limit is not None
    assert len(parsed["payload"].encode("utf-8")) <= payload_limit
    assert "split_review.py" in parsed["sha256"]


def test_integration_payload_bound_applies_after_json_wrapping() -> None:
    limit = getattr(split_review, "MAX_INTEGRATION_PAYLOAD_BYTES", None)
    assert limit is not None, "MAX_INTEGRATION_PAYLOAD_BYTES is not defined"
    plan = _plan()
    records = _records(plan)
    prepared = _api("integration_input")(plan, records, head=_HEAD)
    normal = _api("integration_payload")(prepared["prompt"], pr_number=7)
    assert len(normal.encode("utf-8")) <= limit
    assert json.loads(normal)["prompt"] == prepared["prompt"]
    escaped = "\\" * (limit // 2)
    assert len(escaped) < limit
    with pytest.raises(split_review.SplitReviewError, match="payload"):
        _api("integration_payload")(escaped, pr_number=7)


@pytest.mark.parametrize("bad_verdict", [[], {}, 7, None, ["approve"]])
def test_malformed_integration_verdict_types_stay_neutral(bad_verdict: object) -> None:
    plan = _plan()
    records = _records(plan)
    record = _clean_integration(plan, records)
    payload = json.loads(record["result"])
    payload["verdict"] = bad_verdict
    record["result"] = json.dumps(payload)
    checked = _api("check_integration")(plan, records, record)
    assert checked.incomplete
    assert "malformed" in " ".join(checked.incomplete).lower()
    verdict, reasons = _verdict(plan, records, integration=record)
    assert verdict == "neutral"
    assert reasons


def _rollout_module() -> Any:
    try:
        from evals.labeled_pr_accuracy import rollout
    except ImportError:
        return None
    return rollout


def test_split_rollout_boundary_corpus_crosses_enforced_cut() -> None:
    module = _rollout_module()
    assert module is not None, "evals.labeled_pr_accuracy.rollout is not implemented"
    corpus = module.load_boundary_corpus()
    problems: list[str] = []
    for case in corpus.cases:
        planned = split_review.plan_parts(case.diff, case.enforced_cut.parts)
        owners: dict[str, set[int]] = {}
        for part in planned:
            for path, _start, _end in part["rows"]:
                owners.setdefault(path, set()).add(int(part["part"]))
        seed_path = case.expected_findings[0].path
        seed_ok = owners.get(seed_path) == {case.enforced_cut.seed_part}
        neighbor_ok = owners.get(case.enforced_cut.neighbor_path) == {
            case.enforced_cut.neighbor_part
        }
        distinct = case.enforced_cut.seed_part != case.enforced_cut.neighbor_part
        if not (seed_ok and neighbor_ok and distinct):
            problems.append(case.id)
    assert not problems, f"boundary cases do not cross the enforced cut: {problems}"


def test_split_rollout_evaluator_offline_guard() -> None:  # honesty: allow text-only scan
    module = _rollout_module()
    assert module is not None, "evals.labeled_pr_accuracy.rollout is not implemented"
    root = REPO_ROOT / "evals" / "labeled_pr_accuracy"
    paths = sorted(root.glob("rollout*.py"))
    assert len(paths) == 4
    for path in paths:
        source = path.read_text(encoding="utf-8")
        for forbidden in (
            "subprocess",
            "os.system",
            "httpx",
            "requests.",
            "urllib.request",
            "workflow_dispatch",
            "git push",
            "gh workflow",
            "write_text",
        ):
            assert forbidden not in source, f"{path.name} must stay offline: {forbidden}"
