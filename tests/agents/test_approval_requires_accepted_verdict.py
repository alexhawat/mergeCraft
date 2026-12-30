"""Approval ``success`` requires an accepted review verdict for the reviewed commit.

The audit's §G1 observation: a trusted, cleanly exiting run with a non-empty,
non-blocking findings list read ``mergecraft-approval: success`` with no accepted
terminal verdict — under Plan mode, under no mode, for an incremental review that
only wrote a summary, and under the shadow verdict protocol.

The invariant this module pins, through the production path
(``publication_ctx`` → ``resolve_prepared_run_packet`` → ``report_status_checks``):

    ``mergecraft-approval`` is ``success`` only when an accepted ``approve`` is
    bound to the reviewed commit from the current attempt, the selected mode is a
    review mode, the verdict protocol is ``enforce``, the trust tier is
    ``trusted``, the run passed, and no Critical/Major finding exists.

Every other combination is ``neutral``; a blocker is ``failure``.
"""

from __future__ import annotations

import asyncio
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from tests.support.publication import (
    HEAD_SHA,
    RecordingReviewGitHub,
    publication_ctx,
    record_accepted,
)

from mergecraft.agents.shared import AgentResult
from mergecraft.analyzers.finding import make_finding
from mergecraft.config.settings import RepoSettings
from mergecraft.config.settings_snapshot import capture_run_scope_snapshot
from mergecraft.evidence.run_packet import resolve_prepared_run_packet
from mergecraft.mcp.review import create_pull_request_review_tool
from mergecraft.mcp.verdict import submit_review_verdict_tool
from mergecraft.review.outcome_resolution import OutcomeInputs, resolve_run_outcome
from mergecraft.run_outcome import RunOutcome, run_succeeded_for_outcome
from mergecraft.utils.status_checks import APPROVAL_CHECK, report_status_checks

if TYPE_CHECKING:
    from mergecraft.mcp.context import ToolContext

OTHER_SHA = "f" * 40
REVIEW_MODES = ("Review", "IncrementalReview")


class Recording(RecordingReviewGitHub):
    """A GitHub client that records the check-runs the publisher posts."""

    def __init__(self) -> None:
        super().__init__()
        self.posts: list[tuple[str, Any]] = []

    async def get_pull(self, owner: str, repo: str, pull_number: int) -> dict[str, Any]:
        del owner, repo, pull_number
        return {"head": {"sha": HEAD_SHA}}

    async def post(self, path: str, **kwargs: Any) -> Any:
        self.posts.append((path, kwargs.get("json")))
        return {}

    def check_runs(self) -> list[dict[str, Any]]:
        return [body for path, body in self.posts if path.endswith("/check-runs")]

    def approval(self) -> dict[str, Any]:
        matches = [row for row in self.check_runs() if row.get("name") == APPROVAL_CHECK]
        assert len(matches) == 1, f"expected exactly one {APPROVAL_CHECK} run, got {matches}"
        return matches[0]


@contextmanager
def _run_dir() -> Iterator[Path]:
    """Yield a temporary repo directory that no function-scoped fixture owns."""
    with tempfile.TemporaryDirectory() as tmp:
        yield Path(tmp)


def _shadow_settings() -> RepoSettings:
    return RepoSettings.model_validate({"gates": {"terminal_verdict": "shadow"}})


def _finding(severity: str) -> Any:
    return make_finding(
        tool="reviewer",
        rule_id="reviewer-note",
        category="Maintainability & Code Quality",
        severity=severity,
        confidence="likely",
        message=f"a {severity} change-scoped finding",
        path="src/app.py",
        start_line=12,
        end_line=12,
        source="agent",
        introduced_by_pr="true",
    )


_SHAPES: dict[str, list[Any]] = {
    "run_health_only": [],
    "minor": [_finding("Minor")],
    "major": [_finding("Major")],
}


def _verdict_shape(
    ctx: ToolContext,
    shape: str,
) -> None:
    """Apply one verdict draw to ``ctx``'s tool state."""
    if shape == "none":
        return
    if shape == "conflict":
        record_accepted(ctx, conflict=True)
        return
    if shape == "stale_attempt":
        record_accepted(ctx, attempt_id=ctx.tool_state.attempt_id - 1)
        return
    if shape == "other_sha":
        record_accepted(ctx, reviewed_sha=OTHER_SHA)
        return
    if shape == "unbound":
        record_accepted(ctx, reviewed_sha=None)
        return
    verdict = cast("Literal['approve', 'request_changes']", shape)
    record_accepted(ctx, verdict=verdict)


async def _publish(
    *,
    mode: str | None,
    protocol: Literal["enforce", "shadow"],
    tier: Literal["trusted", "untrusted"],
    outcome: RunOutcome,
    findings_shape: str,
    verdict_shape: str,
    final_summary_written: bool,
) -> dict[str, Any]:
    """Drive one run through the real publish path and return its posted checks."""
    with _run_dir() as tmp:
        recorder = Recording()
        ctx = publication_ctx(tmp, github=recorder, trust_tier=tier)
        ctx.authority_trust = tier
        ctx.payload.status_checks = True
        ctx.tool_state.final_summary_written = final_summary_written
        if protocol == "shadow":
            capture_run_scope_snapshot(ctx, root=tmp, settings=_shadow_settings())
        _verdict_shape(ctx, verdict_shape)
        # The drawn mode is applied after the verdict: the recording helper puts a
        # modeless context into Review, and the matrix needs both independently.
        ctx.tool_state.selected_mode = mode
        run_succeeded = run_succeeded_for_outcome(outcome)
        packet = resolve_prepared_run_packet(
            ctx,
            run_succeeded=run_succeeded,
            extra_findings=_SHAPES[findings_shape],
        )
        assert packet is not None
        await report_status_checks(
            ctx,
            run_succeeded=run_succeeded,
            packet=packet,
            conclusion=("success" if run_succeeded else "neutral"),
        )
        return recorder.approval()


def _expected(
    *,
    mode: str | None,
    protocol: str,
    tier: str,
    outcome: RunOutcome,
    findings_shape: str,
    verdict_shape: str,
) -> str:
    """The conclusion the invariant requires for one combination."""
    if findings_shape == "major":
        return "failure"
    accepted = (
        verdict_shape == "approve"
        and mode in REVIEW_MODES
        and protocol == "enforce"
        and tier == "trusted"
        and outcome is RunOutcome.passed
    )
    return "success" if accepted else "neutral"


@settings(
    max_examples=200,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(
    mode=st.sampled_from([None, "Plan", "Review", "IncrementalReview"]),
    protocol=st.sampled_from(["enforce", "shadow"]),
    tier=st.sampled_from(["trusted", "untrusted"]),
    outcome=st.sampled_from(list(RunOutcome)),
    findings_shape=st.sampled_from(list(_SHAPES)),
    verdict_shape=st.sampled_from(
        ["none", "approve", "request_changes", "other_sha", "stale_attempt", "unbound", "conflict"]
    ),
    final_summary_written=st.booleans(),
)
def test_no_accepted_verdict_never_succeeds(
    mode: str | None,
    protocol: Literal["enforce", "shadow"],
    tier: Literal["trusted", "untrusted"],
    outcome: RunOutcome,
    findings_shape: str,
    verdict_shape: str,
    final_summary_written: bool,
) -> None:
    """The §G1 invariant across mode, protocol, tier, outcome, findings and verdict."""
    posted = asyncio.run(
        _publish(
            mode=mode,
            protocol=protocol,
            tier=tier,
            outcome=outcome,
            findings_shape=findings_shape,
            verdict_shape=verdict_shape,
            final_summary_written=final_summary_written,
        )
    )
    expected = _expected(
        mode=mode,
        protocol=protocol,
        tier=tier,
        outcome=outcome,
        findings_shape=findings_shape,
        verdict_shape=verdict_shape,
    )
    assert posted["conclusion"] == expected, (
        f"mode={mode!r} protocol={protocol} tier={tier} outcome={outcome.value} "
        f"findings={findings_shape} verdict={verdict_shape} summary={final_summary_written} "
        f"-> {posted['conclusion']!r}, expected {expected!r}"
    )


@pytest.mark.parametrize(
    ("mode", "protocol", "final_summary_written", "label"),
    [
        (None, "enforce", False, "no selected mode"),
        ("Plan", "enforce", False, "Plan mode"),
        ("IncrementalReview", "enforce", True, "incremental review with a summary"),
        ("Review", "shadow", False, "shadow protocol"),
    ],
)
def test_the_four_audit_cases_end_neutral_with_the_missing_verdict_reason(
    mode: str | None,
    protocol: Literal["enforce", "shadow"],
    final_summary_written: bool,
    label: str,
) -> None:
    """One named example per §G1 case: run-health rows only, no accepted verdict."""
    with _run_dir() as tmp:
        recorder = Recording()
        ctx = publication_ctx(tmp, github=recorder, trust_tier="trusted")
        ctx.authority_trust = "trusted"
        ctx.payload.status_checks = True
        ctx.tool_state.selected_mode = mode
        ctx.tool_state.final_summary_written = final_summary_written
        if protocol == "shadow":
            capture_run_scope_snapshot(ctx, root=tmp, settings=_shadow_settings())
        outcome, _reason = resolve_run_outcome(
            OutcomeInputs(
                result=AgentResult(success=True, output="done"),
                mode=mode,
                verdict_protocol=protocol,
                final_summary_written=final_summary_written,
            )
        )
        run_succeeded = run_succeeded_for_outcome(outcome)
        packet = resolve_prepared_run_packet(ctx, run_succeeded=run_succeeded)
        assert packet is not None
        asyncio.run(
            report_status_checks(
                ctx, run_succeeded=run_succeeded, packet=packet, conclusion="neutral"
            )
        )
        posted = recorder.approval()
        assert posted["conclusion"] == "neutral", f"{label}: {posted}"
        assert packet.decision is not None
        assert "no accepted review verdict" in packet.decision.reason, (
            f"{label}: reason {packet.decision.reason!r} must name the missing verdict"
        )


def test_accepted_approve_on_reviewed_commit_succeeds() -> None:
    """A review-mode approve bound to the reviewed commit still grants approval."""
    with _run_dir() as tmp:
        recorder = Recording()
        ctx = publication_ctx(tmp, github=recorder, trust_tier="trusted")
        ctx.authority_trust = "trusted"
        ctx.payload.status_checks = True
        record_accepted(ctx, "approve")
        packet = resolve_prepared_run_packet(ctx, run_succeeded=True)
        assert packet is not None
        asyncio.run(
            report_status_checks(ctx, run_succeeded=True, packet=packet, conclusion="success")
        )
        assert recorder.approval()["conclusion"] == "success"


@pytest.mark.asyncio
async def test_modeless_accepted_approve_is_adopted_as_review_and_succeeds() -> None:
    """A verdict submitted with no mode selected is adopted as Review (#1021)."""
    with _run_dir() as tmp:
        recorder = Recording()
        ctx = publication_ctx(tmp, github=recorder, trust_tier="trusted")
        ctx.authority_trust = "trusted"
        ctx.payload.status_checks = True
        ctx.tool_state.selected_mode = None
        result = await submit_review_verdict_tool(ctx).execute(
            {"verdict": "approve", "summary": "No blocking issues.", "findings": []}
        )
        assert result.is_error is False, result.content[0]["text"]
        assert ctx.tool_state.selected_mode == "Review"
        packet = resolve_prepared_run_packet(ctx, run_succeeded=True)
        assert packet is not None
        await report_status_checks(ctx, run_succeeded=True, packet=packet, conclusion="success")
        assert recorder.approval()["conclusion"] == "success"


@pytest.mark.asyncio
async def test_modeless_approve_posted_directly_is_adopted_as_review_and_succeeds() -> None:
    """``create_pull_request_review`` records the same verdict, so it counts the same.

    An agent that skipped ``select_mode`` and posted its approval directly left
    the run modeless: GitHub showed the review, and the gate reported that no
    verdict was accepted.
    """
    with _run_dir() as tmp:
        recorder = Recording()
        ctx = publication_ctx(tmp, github=recorder, trust_tier="trusted")
        ctx.authority_trust = "trusted"
        ctx.payload.status_checks = True
        ctx.tool_state.selected_mode = None
        result = await create_pull_request_review_tool(ctx).execute(
            {"approved": True, "body": "No blocking issues."}
        )
        assert result.is_error is False, result.content[0]["text"]
        assert ctx.tool_state.selected_mode == "Review"
        packet = resolve_prepared_run_packet(ctx, run_succeeded=True)
        assert packet is not None
        await report_status_checks(ctx, run_succeeded=True, packet=packet, conclusion="success")
        assert recorder.approval()["conclusion"] == "success"


@pytest.mark.asyncio
async def test_modeless_request_changes_posted_directly_never_succeeds() -> None:
    """Adopting the mode lets a direct ``request_changes`` bind, never approve."""
    with _run_dir() as tmp:
        recorder = Recording()
        ctx = publication_ctx(tmp, github=recorder, trust_tier="trusted")
        ctx.authority_trust = "trusted"
        ctx.payload.status_checks = True
        ctx.tool_state.selected_mode = None
        result = await create_pull_request_review_tool(ctx).execute(
            {
                "request_changes": True,
                "body": "One problem.",
                "comments": [{"path": "a.py", "line": 1, "side": "RIGHT", "body": "Wrong value."}],
            }
        )
        assert result.is_error is False, result.content[0]["text"]
        assert ctx.tool_state.selected_mode == "Review"
        packet = resolve_prepared_run_packet(ctx, run_succeeded=True)
        assert packet is not None
        await report_status_checks(ctx, run_succeeded=True, packet=packet, conclusion="success")
        assert recorder.approval()["conclusion"] != "success"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "params",
    [
        pytest.param({"body": "Just a note."}, id="plain-comment"),
        pytest.param({"request_changes": True, "body": "No findings."}, id="rejected-verdict"),
    ],
)
async def test_a_direct_review_without_an_accepted_verdict_stays_modeless(
    params: dict[str, Any],
) -> None:
    """Only an accepted verdict makes the run a Review; a comment never approves."""
    with _run_dir() as tmp:
        recorder = Recording()
        ctx = publication_ctx(tmp, github=recorder, trust_tier="trusted")
        ctx.authority_trust = "trusted"
        ctx.payload.status_checks = True
        ctx.tool_state.selected_mode = None
        await create_pull_request_review_tool(ctx).execute(params)
        assert ctx.tool_state.terminal_submission is None
        assert ctx.tool_state.selected_mode is None
        packet = resolve_prepared_run_packet(ctx, run_succeeded=True)
        assert packet is not None
        await report_status_checks(ctx, run_succeeded=True, packet=packet, conclusion="success")
        assert recorder.approval()["conclusion"] == "neutral"


@pytest.mark.asyncio
async def test_request_changes_never_succeeds() -> None:
    """A recorded ``request_changes`` binds the conclusion downward (#619)."""
    with _run_dir() as tmp:
        recorder = Recording()
        ctx = publication_ctx(tmp, github=recorder, trust_tier="trusted")
        ctx.authority_trust = "trusted"
        ctx.payload.status_checks = True
        record_accepted(ctx, "request_changes")
        packet = resolve_prepared_run_packet(ctx, run_succeeded=True)
        assert packet is not None
        await report_status_checks(ctx, run_succeeded=True, packet=packet, conclusion="success")
        assert recorder.approval()["conclusion"] == "neutral"
        assert packet.decision is not None
        assert "request_changes" in packet.decision.reason, (
            "a run that requested changes did accept a verdict; the reason must say so "
            f"rather than claim none was accepted: {packet.decision.reason!r}"
        )


@pytest.mark.asyncio
async def test_untrusted_never_succeeds() -> None:
    """An untrusted tier can never read ``success``, whatever verdict was recorded."""
    with _run_dir() as tmp:
        recorder = Recording()
        ctx = publication_ctx(tmp, github=recorder, trust_tier="untrusted")
        ctx.authority_trust = "untrusted"
        ctx.payload.status_checks = True
        record_accepted(ctx, "approve")
        packet = resolve_prepared_run_packet(ctx, run_succeeded=True)
        assert packet is not None
        await report_status_checks(ctx, run_succeeded=True, packet=packet, conclusion="success")
        assert recorder.approval()["conclusion"] == "neutral"


def test_incremental_summary_only_run_outcome_is_passed() -> None:
    """An incremental review that only wrote its summary still passes as a run."""
    outcome, reason = resolve_run_outcome(
        OutcomeInputs(
            result=AgentResult(success=True, output="summary"),
            mode="IncrementalReview",
            final_summary_written=True,
        )
    )
    assert outcome is RunOutcome.passed
    assert reason is None


def test_reapproval_carry_over_still_succeeds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A carried-over trusted pass still approves without a verdict in this run (#1284)."""
    from tests.review.test_reapproval_gate import _EVENT, _STAMP, _record, _settings
    from tests.support.run_main_harness import run_main_for_test

    import mergecraft.reapproval as reapproval_mod
    from mergecraft.reapproval import ReapprovalOutcome

    async def _evaluate(*_args: Any, **_kwargs: Any) -> ReapprovalOutcome:
        record = _record()
        from mergecraft.classify.reapproval import ReapprovalVerdict

        return ReapprovalOutcome(verdict=ReapprovalVerdict(record, record.reason()), stamp=_STAMP)

    monkeypatch.setattr(reapproval_mod, "evaluate_reapproval", _evaluate)
    # The harness serves no pull request files listing; the policy step before
    # the carry-over is covered in tests/action/test_reapproval_policy.py.
    from tests.support.fast_path_policy import assume_policy_evaluated

    assume_policy_evaluated(monkeypatch)

    async def _drive() -> Any:
        return await run_main_for_test(
            monkeypatch=monkeypatch,
            tmp_path=tmp_path,
            settings=_settings(),
            event_name="pull_request_target",
            event_payload=_EVENT,
            capture_status_checks=True,
        )

    rec = asyncio.run(_drive())
    assert rec.raised is None, rec.raised
    by_name = {run["name"]: run for run in rec.status_check_runs}
    assert by_name["mergecraft-approval"]["conclusion"] == "success"


@pytest.mark.parametrize(
    ("run", "covered", "total"),
    [(48425756189, 0, 318), (49133215241, 1, 743), (48285282388, 58, 146)],
)
async def test_partial_codex_runs_cannot_pass_even_with_bound_approval(
    tmp_path: Path, run: int, covered: int, total: int
) -> None:
    """Replay the coverage shapes of #1700, #1622 and #1680 through the check publisher."""
    from tests.support.publication import unified_diff

    from mergecraft.evidence.trajectory import record_driver_read

    recorder = Recording()
    diff = "".join(unified_diff(f"src/f{i}.py", start=1, count=1) for i in range(total))
    ctx = publication_ctx(tmp_path, github=recorder, trust_tier="trusted", diff_text=diff)
    ctx.payload.status_checks = True
    record_accepted(ctx)
    ctx.tool_state.selected_mode = "IncrementalReview" if run == 48285282388 else "Review"
    ctx.tool_state.tool_calls.clear()
    ctx.tool_state.coverage.authoritative_diff = diff
    from mergecraft.mcp.tool_state import primary_repo_state

    diff_path = primary_repo_state(ctx.tool_state).diff_path
    # Each one-line fixture hunk starts after its four physical header lines.
    for i in range(covered):
        line = 5 * (i + 1)
        record_driver_read(ctx.tool_state, path=diff_path, span=(line, line), returned=["+added 1"])
    packet = resolve_prepared_run_packet(
        ctx, run_succeeded=True, extra_findings=[_finding("Minor")]
    )
    assert packet is not None
    assert packet.coverage is not None
    assert (packet.coverage.hunks_covered, packet.coverage.hunks_total) == (covered, total)
    await report_status_checks(ctx, run_succeeded=True, packet=packet, conclusion="success")
    assert recorder.approval()["conclusion"] == "neutral"
    # The cached re-finalization reaches the same decision.
    again = resolve_prepared_run_packet(ctx, run_succeeded=True, extra_findings=[_finding("Minor")])
    assert again is not None
    assert again.decision is not None
    assert again.decision.verdict == "neutral"


def test_missing_coverage_cannot_approve_a_fresh_review(tmp_path: Path) -> None:
    from mergecraft.agents.gates import AcceptedVerdict, decide_approval

    ctx = publication_ctx(tmp_path, github=Recording(), trust_tier="trusted")
    record_accepted(ctx)
    packet = resolve_prepared_run_packet(
        ctx, run_succeeded=True, extra_findings=[_finding("Minor")]
    )
    assert packet is not None
    assert packet.decision is not None
    assert packet.decision.verdict == "success"
    missing = packet.model_copy(update={"coverage": None})
    decision = decide_approval(
        missing,
        run_succeeded=True,
        tier="trusted",
        accepted_verdict=AcceptedVerdict(verdict="approve", commit_sha=HEAD_SHA),
    )
    assert decision.verdict == "neutral"
    assert "coverage" in decision.reason
