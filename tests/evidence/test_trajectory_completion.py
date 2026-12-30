"""A compliant Review run's trajectory has a completion step.

After publication moved to the orchestrator, a compliant Review run calls
``submit_review_verdict`` and never ``create_pull_request_review`` — which used
to be the only review-mode ``complete`` intent. Two things keep the trajectory
honest: ``submit_review_verdict`` maps to ``complete``, and the orchestrator's
publish records a synthetic call ``orchestrator.publish_review`` (intent
``complete``, ``ok`` = a receipt is present). A run whose review never reached
GitHub therefore carries no successful publish step.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from mergecraft.evidence.trajectory import (
    build_trajectory_record,
    classify_tool_intent,
    record_tool_call,
)
from tests.support.finalize_harness import run_finalize
from tests.support.publication import (
    RecordingReviewGitHub,
    finding,
    publication_ctx,
    submit_verdict,
)

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.mcp.context import ToolContext

_ORCHESTRATOR_PUBLISH = "orchestrator.publish_review"


async def _submit_like_the_agent(ctx: ToolContext) -> None:
    """Record the verdict and the mediated tool call the MCP server would log for it."""
    summary = "One finding stands."
    findings = [finding("Unchecked index.")]
    payload: dict[str, Any] = {
        "verdict": "request_changes",
        "summary": summary,
        "findings": findings,
    }
    await submit_verdict(ctx, "request_changes", findings, summary=summary)
    record_tool_call(ctx.tool_state, tool="submit_review_verdict", arguments=payload, ok=True)


def test_submit_review_verdict_is_a_completion_intent() -> None:
    assert classify_tool_intent("submit_review_verdict", {"verdict": "approve"}) == "complete"


def test_create_pull_request_review_is_still_a_completion_intent() -> None:
    """Green guard: the legacy publishing tool keeps its intent."""
    assert classify_tool_intent("create_pull_request_review", {}) == "complete"


def test_an_unknown_tool_is_never_counted_as_completion() -> None:
    """Green guard: the map is explicit; nothing falls into ``complete`` by accident."""
    assert classify_tool_intent("orchestrator.something_else", {}) == "other"


# ── #1074 — the in-flight terminal call is the completion signal ─────────────
#
# The run record renders *inside* the terminal ``create_pull_request_review``
# call, before ``mcp/rpc.py`` appends that call to the trajectory, so
# ``completion_claims`` is empty at audit time on a compliant self-published
# run. ``audit_trajectory`` takes the in-flight tool name and counts it.


def _worked_record_without_completion() -> Any:
    from mergecraft.evidence.trajectory import ToolCallRecord, TrajectoryRecord

    return TrajectoryRecord(
        tool_calls=[
            ToolCallRecord(
                sequence=1,
                tool="shell",
                signature="shell:cat",
                intent="read",
                ok=True,
                command="cat src/app.py",
                paths=["src/app.py"],
            )
        ],
        files_read=["src/app.py"],
        completion_claims=[],
        read_coverage=True,
    )


def test_missing_completion_fires_when_nothing_signalled() -> None:
    """Control: with no claim and no in-flight terminal call, the finding fires."""
    from mergecraft.evidence.trajectory_audit import audit_trajectory

    findings = audit_trajectory(_worked_record_without_completion())

    assert any(f.rule_id == "missing-completion-signal" for f in findings)


def test_missing_completion_stays_quiet_for_the_in_flight_terminal_call() -> None:
    """The record rendered inside ``create_pull_request_review`` is the signal."""
    from mergecraft.evidence.trajectory_audit import audit_trajectory

    findings = audit_trajectory(
        _worked_record_without_completion(),
        in_flight_tool="create_pull_request_review",
    )

    assert findings == []


def test_an_in_flight_non_terminal_tool_does_not_count_as_completion() -> None:
    """Green guard: only a ``complete``-intent in-flight call silences the check."""
    from mergecraft.evidence.trajectory_audit import audit_trajectory

    findings = audit_trajectory(
        _worked_record_without_completion(),
        in_flight_tool="shell",
    )

    assert any(f.rule_id == "missing-completion-signal" for f in findings)


@pytest.mark.asyncio
async def test_a_compliant_run_published_by_the_orchestrator_has_a_complete_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = RecordingReviewGitHub()
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted")
    await _submit_like_the_agent(ctx)

    await run_finalize(ctx, monkeypatch=monkeypatch)

    publish_rows = [
        call for call in ctx.tool_state.tool_calls if call.tool == _ORCHESTRATOR_PUBLISH
    ]
    assert len(publish_rows) == 1
    assert publish_rows[0].intent == "complete"
    assert publish_rows[0].ok is True
    record = build_trajectory_record(ctx.tool_state)
    assert _ORCHESTRATOR_PUBLISH in record.completion_claims
    assert "submit_review_verdict" in record.completion_claims
    assert "create_pull_request_review" not in [call.tool for call in record.tool_calls]


@pytest.mark.asyncio
async def test_a_run_with_no_receipt_has_no_successful_publish_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Error: GitHub refused the POST -> the publish step is recorded, not ok, not a claim."""
    github = RecordingReviewGitHub(create_failures=1)
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted")
    await _submit_like_the_agent(ctx)

    await run_finalize(ctx, monkeypatch=monkeypatch)

    assert ctx.tool_state.review is None
    publish_rows = [
        call for call in ctx.tool_state.tool_calls if call.tool == _ORCHESTRATOR_PUBLISH
    ]
    assert len(publish_rows) == 1
    assert publish_rows[0].intent == "complete"
    assert publish_rows[0].ok is False
    assert _ORCHESTRATOR_PUBLISH not in build_trajectory_record(ctx.tool_state).completion_claims


@pytest.mark.asyncio
async def test_a_run_that_never_submitted_records_no_publish_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Edge (green guard): nothing was recorded, so the orchestrator has nothing to publish."""
    github = RecordingReviewGitHub()
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted")

    await run_finalize(ctx, monkeypatch=monkeypatch)

    assert github.review_payloads == []
    checked_calls = list(ctx.tool_state.tool_calls)
    assert checked_calls
    assert all(call.tool != _ORCHESTRATOR_PUBLISH for call in checked_calls)
    assert build_trajectory_record(ctx.tool_state).completion_claims == []


# ── the publish step carries the receipt hash and the publication gap ────────
#
# The ``orchestrator.publish_review`` row is the durable place a reader finds
# what was published: ``payload_hash`` is the receipt's binding
# (``ReviewRecord.payload_hash``), and ``publication_incomplete`` lists the
# recorded findings GitHub's inline view lacks (sorted fingerprints, empty when
# nothing is missing). Both survive ``build_trajectory_record``, which is what
# the evidence packet serializes.


def _publish_row(ctx: ToolContext) -> Any:
    rows = [call for call in ctx.tool_state.tool_calls if call.tool == _ORCHESTRATOR_PUBLISH]
    assert len(rows) == 1
    return rows[0]


def _packet_publish_row(ctx: ToolContext) -> Any:
    record = build_trajectory_record(ctx.tool_state)
    rows = [call for call in record.tool_calls if call.tool == _ORCHESTRATOR_PUBLISH]
    assert len(rows) == 1
    return rows[0]


@pytest.mark.asyncio
async def test_the_publish_step_carries_the_receipt_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = RecordingReviewGitHub()
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted")
    await _submit_like_the_agent(ctx)

    await run_finalize(ctx, monkeypatch=monkeypatch)

    receipt = ctx.tool_state.review
    assert receipt is not None
    assert receipt.payload_hash
    assert _publish_row(ctx).payload_hash == receipt.payload_hash
    assert _packet_publish_row(ctx).payload_hash == receipt.payload_hash
    assert _publish_row(ctx).publication_incomplete == []


@pytest.mark.asyncio
async def test_the_publish_step_lists_findings_missing_from_the_inline_view(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same verdict re-recorded with an extra finding: the row lists what GitHub lacks."""
    from mergecraft.mcp.review import create_pull_request_review_tool
    from mergecraft.utils.agent_resolve import _prepare_chain_attempt
    from tests.support.publication import inline_fingerprints, submission_fingerprints

    github = RecordingReviewGitHub()
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted")
    await submit_verdict(ctx, "request_changes", [finding("Unchecked index.", line=12)])
    submission = ctx.tool_state.terminal_submission
    assert submission is not None
    published = await create_pull_request_review_tool(ctx).execute(
        {"pull_number": 7, "body": submission.summary, "request_changes": True}
    )
    assert published.is_error is False
    _prepare_chain_attempt(ctx.tool_state, 1)
    await submit_verdict(
        ctx,
        "request_changes",
        [finding("Unchecked index.", line=12), finding("Another one.", line=30)],
    )
    missing = sorted(submission_fingerprints(ctx) - inline_fingerprints(github.review_payloads[0]))
    assert missing

    await run_finalize(ctx, monkeypatch=monkeypatch)

    receipt = ctx.tool_state.review
    assert receipt is not None
    row = _publish_row(ctx)
    assert row.ok is True
    assert row.publication_incomplete == missing
    assert row.payload_hash == receipt.payload_hash
    assert _packet_publish_row(ctx).publication_incomplete == missing
