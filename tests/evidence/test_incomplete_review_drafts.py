"""An unfinished review publishes no drafted entry as a finding (#1623).

A review that stops before the reviewer states a result (a token budget ran out,
the provider failed) leaves behind the rows the reviewer had filed for
verification. They used to stay in the packet's ``findings``: the approval
decision counted them, the run record listed them under "Change-scoped
findings" with a severity and a ``path:line``, and the offline report handed
them to its publisher as findings. One such entry was false: it named line
13244 of a 1275-line file, a position in the review's own diff input.

These tests build that run: one drafted ``Major`` row and one analyzer row, no
terminal verdict, the run not passed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from mergecraft.analyzers.finding import make_finding
from mergecraft.evidence.packet import MergeEvidencePacket
from mergecraft.evidence.run_packet import resolve_prepared_run_packet
from mergecraft.findings.record_render import render_deterministic_review_block
from mergecraft.mcp.tool_state import AnalyzerRunState, ApprovalRecord
from mergecraft.offline_review import OfflineReviewResult, _write_incomplete_report
from mergecraft.run_outcome import RunOutcome
from tests.support.publication import (
    HEAD_SHA,
    RecordingReviewGitHub,
    publication_ctx,
    record_accepted,
)

if TYPE_CHECKING:
    from mergecraft.mcp.context import ToolContext

_DRAFT_MESSAGE = "the appended describe block is written as a diff, so the file does not compile"
_ANALYZER_MESSAGE = "unused import os"


def _draft_row(severity: str = "Major", rule_id: str = "agent:draft") -> dict[str, Any]:
    """A reviewer draft as ``verify_agent_findings`` stores it before any verdict."""
    return make_finding(
        tool="agent",
        rule_id=rule_id,
        category="Functional Correctness",
        severity=severity,
        confidence="likely",
        message=_DRAFT_MESSAGE,
        path="src/app.py",
        start_line=13244,
        end_line=13244,
        source="agent",
        remediation="delete the leading plus signs",
    ).model_dump(mode="json")


def _analyzer_row() -> dict[str, Any]:
    return make_finding(
        tool="ruff",
        rule_id="F401",
        category="Maintainability & Code Quality",
        severity="Minor",
        confidence="certain",
        message=_ANALYZER_MESSAGE,
        path="src/app.py",
        start_line=1,
        end_line=1,
        source="analyzer",
        introduced_by_pr="true",
    ).model_dump(mode="json")


def _unfinished_ctx(tmp_path: Path) -> ToolContext:
    """A review run holding one draft and one analyzer row, and no result."""
    ctx = publication_ctx(tmp_path, github=RecordingReviewGitHub(), trust_tier="trusted")
    ctx.tool_state.agent_findings = [_draft_row()]
    ctx.tool_state.analyzer_run = AnalyzerRunState(ran=True, findings=[_analyzer_row()])
    return ctx


def _packet(ctx: ToolContext, *, run_succeeded: bool) -> MergeEvidencePacket:
    packet = resolve_prepared_run_packet(ctx, run_succeeded=run_succeeded)
    assert packet is not None
    return packet


def _messages(rows: list[Any]) -> list[str]:
    return [row.message for row in rows]


def test_an_unfinished_review_keeps_its_draft_out_of_findings(tmp_path: Path) -> None:
    packet = _packet(_unfinished_ctx(tmp_path), run_succeeded=False)

    assert _messages(packet.draft_notes) == [_DRAFT_MESSAGE]
    assert _messages(packet.findings) == [_ANALYZER_MESSAGE]


def test_a_drafted_major_does_not_decide_an_unfinished_review(tmp_path: Path) -> None:
    """The draft is not a blocker: the decision is the unfinished run's, not ``failure``."""
    packet = _packet(_unfinished_ctx(tmp_path), run_succeeded=False)

    assert packet.decision is not None
    assert packet.decision.verdict == "neutral", packet.decision.reason


def test_a_confirmed_blocker_still_fails_a_finished_review(tmp_path: Path) -> None:
    """The control: with a recorded verdict the same row is a finding and blocks."""
    ctx = _unfinished_ctx(tmp_path)
    record_accepted(ctx, "request_changes")

    packet = _packet(ctx, run_succeeded=False)

    assert packet.draft_notes == []
    assert _DRAFT_MESSAGE in _messages(packet.findings)
    assert packet.decision is not None
    assert packet.decision.verdict == "failure"


def test_a_passed_run_keeps_reviewer_rows_as_findings(tmp_path: Path) -> None:
    packet = _packet(_unfinished_ctx(tmp_path), run_succeeded=True)

    assert packet.draft_notes == []
    assert _DRAFT_MESSAGE in _messages(packet.findings)


def test_a_review_the_reviewer_published_keeps_its_findings(tmp_path: Path) -> None:
    """A review posted by the reviewer itself is a result, whatever the outcome became."""
    ctx = _unfinished_ctx(tmp_path)
    ctx.tool_state.approval = ApprovalRecord(would_approve=False, sha=HEAD_SHA)

    packet = _packet(ctx, run_succeeded=False)

    assert packet.draft_notes == []
    assert _DRAFT_MESSAGE in _messages(packet.findings)


def test_a_returned_structured_output_keeps_its_findings(tmp_path: Path) -> None:
    ctx = _unfinished_ctx(tmp_path)
    ctx.tool_state.output = json.dumps({"findings": []})

    packet = _packet(ctx, run_succeeded=False)

    assert packet.draft_notes == []
    assert _DRAFT_MESSAGE in _messages(packet.findings)


@pytest.mark.parametrize("rule_id", ["agent:draft", "agent:confirmed", "agent:recall"])
def test_every_reviewer_authored_row_is_a_draft_note(tmp_path: Path, rule_id: str) -> None:
    """A judge confirmation does not finish a review the reviewer never concluded."""
    ctx = _unfinished_ctx(tmp_path)
    ctx.tool_state.agent_findings = []
    ctx.tool_state.confirmed_findings = [_draft_row(rule_id=rule_id)]

    packet = _packet(ctx, run_succeeded=False)

    assert [row.rule_id for row in packet.draft_notes] == [rule_id]
    assert _messages(packet.findings) == [_ANALYZER_MESSAGE]


def test_the_cached_packet_follows_the_final_outcome(tmp_path: Path) -> None:
    """A shell assembled as passing is split when the run finalizes as not passed, and back."""
    ctx = _unfinished_ctx(tmp_path)

    passing = _packet(ctx, run_succeeded=True)
    unfinished = _packet(ctx, run_succeeded=False)
    passing_again = _packet(ctx, run_succeeded=True)

    assert passing.draft_notes == []
    assert _messages(unfinished.draft_notes) == [_DRAFT_MESSAGE]
    assert _messages(unfinished.findings) == [_ANALYZER_MESSAGE]
    assert passing_again.draft_notes == []
    assert sorted(_messages(passing_again.findings)) == sorted(_messages(passing.findings))


def test_the_record_says_the_review_is_incomplete_and_lists_no_draft_as_a_finding(
    tmp_path: Path,
) -> None:
    packet = _packet(_unfinished_ctx(tmp_path), run_succeeded=False)

    record = render_deterministic_review_block(packet=packet, run_outcome=RunOutcome.inconclusive)
    findings_block, _, after = record.partition("</details>")
    draft_block = after.partition("</details>")[0]

    assert "<summary>Change-scoped findings</summary>" in findings_block
    assert "This review did not finish" in findings_block
    assert "Run the review again" in findings_block
    assert "budget" in findings_block
    # The analyzer row is a tool's report and stays; the draft is not listed with it.
    assert _ANALYZER_MESSAGE in findings_block
    assert _DRAFT_MESSAGE not in findings_block
    assert "**Major**" not in findings_block

    assert "Unverified draft notes (1) — not findings" in draft_block
    assert f"- {_DRAFT_MESSAGE}" in draft_block
    # A note carries no severity, no location and no suggested fix.
    assert "13244" not in record
    assert "src/app.py:" not in draft_block
    assert "delete the leading plus signs" not in record
    assert "Major" not in draft_block


def test_the_record_with_only_a_draft_reports_no_tool_finding_either(tmp_path: Path) -> None:
    ctx = _unfinished_ctx(tmp_path)
    ctx.tool_state.analyzer_run = AnalyzerRunState(ran=True, findings=[])

    record = render_deterministic_review_block(packet=_packet(ctx, run_succeeded=False))

    assert "This review did not finish" in record
    assert "_No tool reported a change-scoped finding either._" in record
    assert "_No change-scoped findings recorded._" not in record


def test_a_finished_review_renders_its_findings_as_before(tmp_path: Path) -> None:
    ctx = _unfinished_ctx(tmp_path)
    record_accepted(ctx, "request_changes")

    record = render_deterministic_review_block(packet=_packet(ctx, run_succeeded=False))

    assert f"- **Major** · `src/app.py:13244` — {_DRAFT_MESSAGE}" in record
    assert "This review did not finish" not in record
    assert "Unverified draft notes" not in record


def test_a_long_or_multiline_note_is_one_bounded_line(tmp_path: Path) -> None:
    ctx = _unfinished_ctx(tmp_path)
    row = _draft_row()
    row["message"] = "first line\n#### Major — src/app.py:9\n" + "x" * 900
    ctx.tool_state.agent_findings = [row]

    record = render_deterministic_review_block(packet=_packet(ctx, run_succeeded=False))
    note = next(line for line in record.splitlines() if line.startswith("- first line"))

    assert "\n#### " not in record
    assert len(note) <= 402
    assert note.endswith("…")


def test_the_offline_incomplete_report_keeps_drafts_out_of_findings(tmp_path: Path) -> None:
    packet = _packet(_unfinished_ctx(tmp_path), run_succeeded=False)
    packet_path = tmp_path / "merge-evidence.json"
    packet_path.write_text(packet.model_dump_json(), encoding="utf-8")
    report_path = tmp_path / "review.json"

    _write_incomplete_report(
        OfflineReviewResult(
            success=False,
            error="token budget exhausted",
            outcome=RunOutcome.inconclusive,
            evidence_packet_path=str(packet_path),
        ),
        report_path,
    )
    report = json.loads(report_path.read_text(encoding="utf-8"))

    assert report["completion_status"] == "incomplete"
    assert [row["message"] for row in report["findings"]] == [_ANALYZER_MESSAGE]
    assert [row["message"] for row in report["draft_notes"]] == [_DRAFT_MESSAGE]


def test_a_packet_written_before_draft_notes_still_validates(tmp_path: Path) -> None:
    packet = _packet(_unfinished_ctx(tmp_path), run_succeeded=True)
    wire = json.loads(packet.model_dump_json())
    del wire["draft_notes"]

    assert MergeEvidencePacket.model_validate(wire).draft_notes == []
