"""Outcome-resolution helpers used by ``main.py``.

Extracted from ``main.py`` so the orchestrator stays under the 1k-line ceiling.
Both helpers carry over verbatim — the audit confirmed ``NO_ISSUES`` on the
``_classify_outcome`` resolver (D3/W5.2 + S1/D5/D10) and the
``_publish_span_attrs`` span-attr builder (#145).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, NamedTuple

from loguru import logger

from mergecraft.agents.shared import INFRA_REASON_KEY, UNUSABLE_WINNER_KEY
from mergecraft.run_outcome import RunOutcome
from mergecraft.run_outcome import is_incremental_review as _is_incremental_review
from mergecraft.run_outcome import is_review_mode as _is_review_mode
from mergecraft.tracing.event import trace_attrs_for_mode

if TYPE_CHECKING:
    from mergecraft.action.inputs import SetupFailurePolicy
    from mergecraft.agents.shared import AgentResult
    from mergecraft.config.settings import GateMode
    from mergecraft.evidence.shadow import VerdictProtocolPrediction
    from mergecraft.mcp.tool_state import ToolState
    from mergecraft.mcp.verdict import VerdictDiagnostic
    from mergecraft.modes import Mode


class VerdictProtocolPublish(NamedTuple):
    """What the publish seam needs from one verdict-protocol prediction.

    ``diagnostic`` is carried as the enum rather than re-read out of ``attrs``:
    the span attrs are a redacted, stringly-typed payload, so digging the code
    back out of them loses the closed vocabulary the predictor already resolved.
    """

    attrs: dict[str, Any]
    diagnostic: VerdictDiagnostic
    prediction: VerdictProtocolPrediction | None


_MISSING_TERMINAL_VERDICT_REASON = "no terminal review verdict was submitted for this attempt"
# #619 Task 3a — a distinct reason from the one above: the agent *did* record
# a terminal verdict, but the review that carries it never reached GitHub
# (every 422 recovery attempt failed; see
# ``mcp/review_publish.py::create_github_review_with_anchor_recovery``). #619 hit
# exactly this: ``create_pull_request_review`` 422'd three times and the run
# still reported ``RunOutcome.passed`` because nothing downstream of the
# publish call distinguished "never tried" from "tried and lost the review".
_UNPUBLISHED_TERMINAL_VERDICT_REASON = (
    "terminal review verdict was recorded but never published to GitHub"
)
# #1211 — the agent did call a terminal review tool, but validation refused
# every attempt, so no model verdict was accepted. Distinct from the missing
# reason above: it holds whatever mode the run selected (a modeless run that
# calls the terminal tool is still a review attempt), and under either verdict
# protocol, because a provider that exited 0 after a refused verdict did not
# complete a review.
_REJECTED_TERMINAL_VERDICT_REASON = (
    "the terminal review verdict was rejected and no model verdict was accepted"
)
# Distinct from both reasons above: a verdict was recorded and no POST failed,
# yet the run holds no receipt for it. Nothing reached GitHub (the publisher
# was never reached, or raised before posting). Fail closed, and say which.
_NO_RECEIPT_TERMINAL_VERDICT_REASON = (
    "terminal review verdict was recorded but the run holds no receipt that it was "
    "published to GitHub"
)
# Distinct again: GitHub does hold a review this run published on this head
# (recovered after its create response was lost), but its state is neither
# APPROVED nor CHANGES_REQUESTED, so it proves no verdict. It is not a receipt
# for the recorded verdict, and the reason says why rather than "no receipt".
_UNPROVEN_RECEIPT_TERMINAL_VERDICT_REASON = (
    "terminal review verdict was recorded, but the review this run published on this "
    "head shows neither an approval nor a change request, so it does not prove the "
    "recorded verdict reached GitHub"
)
_PUBLICATION_INCOMPLETE_TERMINAL_VERDICT_REASON = (
    "the published review is incomplete: recorded finding(s) are missing from its inline comments"
)


def _publication_incomplete_reason(fingerprints: tuple[str, ...]) -> str:
    return (
        f"{_PUBLICATION_INCOMPLETE_TERMINAL_VERDICT_REASON} "
        f"({len(fingerprints)} finding(s): {', '.join(fingerprints)})"
    )


def _publication_mismatch_reason(published: str, recorded: str) -> str:
    """Name both verdicts when GitHub shows a different one than the run recorded."""
    return (
        f"GitHub shows the {published} review this run published earlier on this head, "
        f"but the final recorded verdict is {recorded}; it was not published"
    )


def _publication_outcome_inputs(
    tool_state: ToolState,
    *,
    result: AgentResult,
    verdict_protocol: GateMode | None,
) -> tuple[bool | None, tuple[str, str] | None]:
    """Return ``(terminal_publication_receipt, terminal_publication_mismatch)``.

    Both are "not applicable" (``None``) unless this is a review-mode run under
    the enforce protocol whose final attempt's submission was accepted: only
    then does the run owe GitHub a review. The receipt counts only when it is
    bound to a verdict: the deterministic record's own diagnostic review (no
    sha, no verdict) is never a receipt, and neither is a review on this head
    that proves no verdict (see :func:`_publication_unproven`).
    """
    from mergecraft.review.terminal_publication import resolve_terminal_publication

    resolution = resolve_terminal_publication(
        tool_state,
        result=result,
        verdict_protocol=verdict_protocol,
        mode=tool_state.selected_mode,
    )
    return resolution.terminal_publication_receipt, resolution.terminal_publication_mismatch


def _publication_unproven(tool_state: ToolState) -> bool:
    """True when the run's receipt is a review on a head that proves no verdict.

    That is a review GitHub holds for this run (it has a ``reviewed_sha``) but
    whose receipt carries no verdict, e.g. one recovered after a lost create
    response whose state is ``COMMENTED``. The classifier uses it only to name
    the specific reason when ``terminal_publication_receipt`` is ``False``.
    """
    review = tool_state.review
    return review is not None and review.verdict is None and review.reviewed_sha is not None


def _publication_incomplete_fingerprints(
    tool_state: ToolState,
    *,
    result: AgentResult,
    verdict_protocol: GateMode | None,
) -> tuple[str, ...]:
    """Return recorded findings the published review does not show inline."""
    from mergecraft.review.terminal_publication import (
        TerminalPublicationState,
        resolve_terminal_publication,
    )

    resolution = resolve_terminal_publication(
        tool_state,
        result=result,
        verdict_protocol=verdict_protocol,
        mode=tool_state.selected_mode,
    )
    if resolution.state is TerminalPublicationState.published_incomplete:
        return resolution.publication_incomplete_fingerprints
    return ()


def _publish_span_attrs(outcome: RunOutcome, mode: Mode | None) -> dict[str, Any]:
    """Build the attrs dict the ``mergecraft.publish`` span emits.

    #145 contract: the selected mode's prompt version reaches the trace
    so a Logfire/OTel row carries the prompt name and version of the
    mode that actually ran, even when the prompt text changes later.
    """
    return {"run_succeeded": outcome is RunOutcome.passed} | (
        trace_attrs_for_mode(mode) if mode else {}
    )


def _classify_outcome(
    *,
    result: AgentResult,
    setup_reason: str,
    setup_policy: SetupFailurePolicy,
    prep_reason: str | None,
    mode: str | Mode | None = None,
    verdict_protocol: Literal["shadow", "enforce"] | None = None,
    final_summary_written: bool = False,
    terminal_publication_failed: bool = False,
    terminal_publication_receipt: bool | None = None,
    terminal_publication_mismatch: tuple[str, str] | None = None,
    terminal_publication_unproven: bool = False,
    publication_incomplete: tuple[str, ...] = (),
    coverage_incomplete_reason: str | None = None,
    diff_budget_reason: str | None = None,
    terminal_rejection: str | None = None,
) -> tuple[RunOutcome, str | None]:
    """Map the run's result + side-channels to a ``RunOutcome`` (D3/W5.2 + S1/D5/D10).

    Mirrors the inline resolver that lived at the bottom of :func:`main`.
    Returns ``(outcome, failure_reason)``. The branches are:
    ``result.success is False`` -> ``RunOutcome.infra_error`` when the driver
    named an infrastructure reason (``INFRA_REASON_KEY`` in its metadata, e.g.
    an expired reviewer credential), else ``RunOutcome.failed`` — unless the run
    accepted a terminal submission (``terminal_submission_received``), in which
    case the driver's exit is logged and the verdict classifies the run; trusted-tier
    ``setup_script`` failure under ``setup_failure_policy == "fail"`` ->
    ``RunOutcome.configuration_error``; same under
    ``setup_failure_policy == "inconclusive"`` -> ``RunOutcome.inconclusive``;
    review-relevant dependency-prep failure -> ``RunOutcome.inconclusive``;
    a review-mode run whose terminal submission never reached GitHub
    (``terminal_publication_failed``) -> ``RunOutcome.inconclusive`` (#619
    Task 3a — a *recorded* verdict that never published must not read as a
    clean run); a review-mode run with no terminal submission at all ->
    ``RunOutcome.inconclusive``; a received submission whose receipt shows a
    different published verdict (``terminal_publication_mismatch`` =
    ``(published, recorded)``) -> ``RunOutcome.inconclusive`` naming both; a
    received submission with no receipt (``terminal_publication_receipt`` is
    ``False``) -> ``RunOutcome.inconclusive``, with a distinct reason when
    ``terminal_publication_unproven`` says the run's review on this head proves
    no verdict. The publication inputs default
    to "not applicable" (``None``), so a caller that never publishes (the
    offline classifier) is unchanged, and neither applies under the shadow
    protocol. A review-mode run whose changed-line coverage is incomplete
    (``coverage_incomplete_reason``, set only when the pinned policy gates on it) ->
    ``RunOutcome.inconclusive`` naming the gap, even though the agent submitted a
    verdict. A run whose terminal attempt was refused
    (``terminal_rejection`` names the last rejection) and that accepted no
    submission -> ``RunOutcome.inconclusive`` naming the rejection, whatever
    the selected mode or verdict protocol (#1211). A roster slot skipped for missing credentials is not an input:
    a published verdict classifies by that verdict. Otherwise (the closed ``SetupFailurePolicy``
    value ``"warn"`` or no failure surface) -> ``RunOutcome.passed``. Each
    non-pass branch logs a warning here so the call site only needs the tuple.
    """
    if not result.success and result.terminal_submission_received:
        # #1132 — the reviewer's verdict was accepted and then its CLI exited
        # non-zero (a rejected earlier submission, a kill after the verdict).
        # The verdict is the review's result; the exit is noted, never promoted
        # over it. Publication is still proven by the branches below.
        logger.warning(
            "» agent exited unsuccessfully after an accepted verdict; the verdict stands: {}",
            result.error or "unknown error",
        )
    elif not result.success:
        # A driver that knows the failure is the reviewer's infrastructure (an
        # expired credential) says so; it reads as ``infra_error`` with its named
        # reason, not as a review that failed. Anything else is the old ``failed``.
        if (result.metadata or {}).get(INFRA_REASON_KEY):
            logger.warning("» agent failure mapped run to infra_error: {}", result.error)
            return RunOutcome.infra_error, result.error
        # A no-output watchdog stall is an environment/provider fault, not a
        # review that reached a wrong conclusion. The attempt still failed (so
        # the chain may advance), but the run outcome is ``infra_error`` rather
        # than ``failed``; the diagnostic travels in the packet and check
        # summary.
        if (result.metadata or {}).get("idle_timeout"):
            logger.warning("» agent idle watchdog stalled the attempt: {}", result.error)
            return RunOutcome.infra_error, result.error
        return RunOutcome.failed, result.error
    unusable_winner = (result.metadata or {}).get(UNUSABLE_WINNER_KEY)
    if isinstance(unusable_winner, str) and unusable_winner and not _is_review_mode(mode):
        # The chain tail returned an attempt that succeeded at the driver level
        # but never produced a usable review — a model that selected no mode, for
        # one. A successful exit is not a review; the run is inconclusive.
        reason = f"the model chain ended without a usable review ({unusable_winner})"
        logger.warning("» {}", reason)
        return RunOutcome.inconclusive, reason
    if setup_reason and setup_policy == "fail":
        # D10 ``fail`` — operator has declared the failure is unrecoverable.
        logger.warning(
            "» setup script failure mapped run to configuration_error (fail policy): {}",
            setup_reason,
        )
        return RunOutcome.configuration_error, setup_reason
    if setup_reason and setup_policy == "inconclusive":
        # D5 / D10 default — under-provisioned tree is no-verdict.
        logger.warning("» setup script failure mapped run to inconclusive: {}", setup_reason)
        return RunOutcome.inconclusive, setup_reason
    if prep_reason:
        logger.warning("» prep failure mapped run to inconclusive: {}", prep_reason)
        return RunOutcome.inconclusive, prep_reason
    if (
        terminal_rejection
        and not result.terminal_submission_received
        and not (_is_incremental_review(mode) and final_summary_written)
    ):
        reason = f"{_REJECTED_TERMINAL_VERDICT_REASON} ({terminal_rejection})"
        logger.warning("» {}", reason)
        return RunOutcome.inconclusive, reason
    if _is_review_mode(mode) and terminal_publication_failed and verdict_protocol != "shadow":
        logger.warning("» {}", _UNPUBLISHED_TERMINAL_VERDICT_REASON)
        return RunOutcome.inconclusive, _UNPUBLISHED_TERMINAL_VERDICT_REASON
    if (
        _is_review_mode(mode)
        and not result.terminal_submission_received
        and verdict_protocol != "shadow"
    ):
        if _is_incremental_review(mode) and final_summary_written:
            # A no-op incremental review need not re-read the full PR. Only
            # hard scope loss overrides that progress-only completion path.
            if diff_budget_reason:
                logger.warning("» {}", diff_budget_reason)
                return RunOutcome.inconclusive, diff_budget_reason
            return RunOutcome.passed, None
        logger.warning("» {}", _MISSING_TERMINAL_VERDICT_REASON)
        return RunOutcome.inconclusive, _MISSING_TERMINAL_VERDICT_REASON
    if (
        _is_review_mode(mode)
        and verdict_protocol != "shadow"
        and result.terminal_submission_received
    ):
        if terminal_publication_mismatch is not None:
            reason = _publication_mismatch_reason(*terminal_publication_mismatch)
            logger.warning("» {}", reason)
            return RunOutcome.inconclusive, reason
        if terminal_publication_receipt is False:
            reason = (
                _UNPROVEN_RECEIPT_TERMINAL_VERDICT_REASON
                if terminal_publication_unproven
                else _NO_RECEIPT_TERMINAL_VERDICT_REASON
            )
            logger.warning("» {}", reason)
            return RunOutcome.inconclusive, reason
        if publication_incomplete:
            reason = _publication_incomplete_reason(publication_incomplete)
            logger.warning("» {}", reason)
            return RunOutcome.inconclusive, reason
    if coverage_incomplete_reason and (
        _is_review_mode(mode) or result.terminal_submission_received
    ):
        logger.warning("» {}", coverage_incomplete_reason)
        return RunOutcome.inconclusive, coverage_incomplete_reason
    # ``setup_policy`` is the closed ``SetupFailurePolicy`` vocabulary; any
    # value other than ``fail`` / ``inconclusive`` (i.e. ``warn``, or the
    # Pydantic default the action-input resolver accepted) means "proceed
    # even if the setup script reported a failure".
    return RunOutcome.passed, None


def _verdict_protocol_publish(
    *,
    result: AgentResult,
    mode: str | Mode | None,
    setup_reason: str,
    setup_policy: SetupFailurePolicy,
    prep_reason: str | None,
    final_summary_written: bool,
    terminal_verdict: str,
    terminal_publication_failed: bool = False,
    terminal_publication_receipt: bool | None = None,
    terminal_publication_mismatch: tuple[str, str] | None = None,
    terminal_rejection: str | None = None,
) -> VerdictProtocolPublish:
    """Predict the enforce-path verdict protocol and build publish span attrs.

    The prediction is always computed so the ``mergecraft.publish`` span
    carries a closed ``VerdictDiagnostic``. The shadow recorder only
    receives the prediction when ``terminal_verdict == "shadow"``.
    """
    from mergecraft.evidence.shadow import predict_verdict_protocol
    from mergecraft.mcp.verdict import VerdictDiagnostic, span_attrs_for_verdict_diagnostic

    mode_name = mode if isinstance(mode, str) else (mode.name if mode is not None else "")
    prediction = predict_verdict_protocol(
        result,
        mode=mode_name,
        setup_reason=setup_reason,
        setup_policy=str(setup_policy),
        prep_reason=prep_reason,
        final_summary_written=final_summary_written,
        terminal_publication_failed=terminal_publication_failed,
        terminal_publication_receipt=terminal_publication_receipt,
        terminal_publication_mismatch=terminal_publication_mismatch,
        terminal_rejection=terminal_rejection,
    )
    diagnostic = VerdictDiagnostic(prediction.diagnostic)
    attrs = span_attrs_for_verdict_diagnostic(diagnostic, summary=result.output or "")
    return VerdictProtocolPublish(
        attrs=attrs,
        diagnostic=diagnostic,
        prediction=prediction if terminal_verdict == "shadow" else None,
    )


__all__ = [
    "VerdictProtocolPublish",
    "_classify_outcome",
    "_is_review_mode",
    "_publication_outcome_inputs",
    "_publication_unproven",
    "_publish_span_attrs",
    "_verdict_protocol_publish",
]
