"""Reset the per-attempt half of ``ToolState`` when a model-chain attempt starts.

One chain attempt is one review attempt. A failed attempt's drafts, confirmations,
withdrawals, verification results, verdict, mode choice and secondary-reviewer
runs are that attempt's, and the next model must not inherit or publish them
(audit §H1, #1623). Run-level state — identity, trust, resolved settings, budgets
and usage, the ``tool_calls`` audit trail, analyzer results (except their
confirmations), checkout and repo state, and every record of a GitHub side
effect — belongs to the run and is kept.

:data:`RESET_ATTEMPT_FIELDS` names the per-attempt fields; every other
``ToolState`` field is run-level. ``tests/mcp/test_attempt_state_contract.py``
classifies each field into one of the two sets, so adding a field forces a
lifetime decision.
"""

from __future__ import annotations

from mergecraft.mcp.tool_state import ToolState

# Written by a tool the reviewer calls during an attempt and read by the
# evidence packet, the gate or publication. Everything else survives.
RESET_ATTEMPT_FIELDS: tuple[str, ...] = (
    "terminal_submission",
    "terminal_submission_conflict",
    "prepared_run_packet",
    "driver_reports_reads",
    "agent_findings",
    "confirmed_findings",
    "withdrawn_fingerprints",
    "verified_ids",
    "last_terminal_rejection",
    "output",
    "approval",
    "selected_mode",
    "review_phase",
    "final_summary_written",
    "diff_coverage_nudge_sent",
    "diff_coverage_nudge_count",
    "diff_coverage_unread_at_first_refusal",
    "review_depth_nudge_sent",
    "finding_ledger",
    "finding_ledger_loaded",
    "judge_verdicts",
    "pending_review_publication",
    "terminal_publication_failure",
    "reviewer_running_models",
    # Secondary reviewers dispatched by the attempt, their errors and the lenses
    # that ran: what a failed attempt's reviewers found is never published and
    # never satisfies a required-reviewer rule. Their spend is in
    # ``usage_entries``, which is run-level, so no accounting total depends on
    # these.
    "reviewer_dispatch_runs",
    "reviewer_dispatch_errors",
    "dispatched_lens_ids",
)


def reset_attempt_review_state(state: ToolState) -> None:
    """Return the per-attempt fields to the values a fresh ``ToolState`` holds.

    Analyzer evidence and the repo map are run-level and stay in place, but the
    verify/drop confirmations they carry are per attempt: both the merged
    ``analyzer_run`` and each retained segment lose their ``verified_ids``, while
    their findings are untouched. ``review_scope_tool_call_start`` moves to the
    end of the audit trail, so an earlier attempt's reads cannot prove that this
    one saw the diff.

    ``coverage`` is deliberately kept: ``checkout_pr`` establishes it from the
    delivered diff (including ``diff_truncated`` and the paths the files API
    could not deliver), and it is what makes a truncated change set fail closed.
    No checkout runs between attempts, so clearing it would let a fallback
    attempt account coverage against a smaller universe than the run's.

    ``static_checks`` and ``static_checks_ran`` are kept for the same reason: they
    are mechanical gate evidence about this revision, not about the attempt. The
    approve gate reads the rows, and an empty list passes, so clearing them would
    let a fallback attempt approve a review whose required check already failed.
    ``_persist_static_checks`` already retains an earlier failure until a rerun
    replaces that gate's row; the attempt boundary must not undo it.
    """
    fresh = ToolState(repos={}, primary_repo_key="")
    for name in RESET_ATTEMPT_FIELDS:
        setattr(state, name, getattr(fresh, name))
    analyzer_runs = [
        state.analyzer_run,
        *state.analyzer_evidence.values(),
    ]
    for run in analyzer_runs:
        if run is not None:
            run.verified_ids.clear()
    state.review_scope_tool_call_start = len(state.tool_calls)


__all__ = ["RESET_ATTEMPT_FIELDS", "reset_attempt_review_state"]
