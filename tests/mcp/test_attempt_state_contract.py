"""Every ``ToolState`` field needs an explicit lifetime across chain attempts.

A model-fallback attempt starts inside the same run, in the same ``ToolState``,
so the fields a reviewer's tools wrote during the failed attempt are still there
unless something deliberately clears them. This contract names the split once:
the per-attempt fields that ``reset_attempt_review_state`` restores to their
fresh values, and the run-level fields (identity, trust, budgets, usage, the
audit trail, analyzer results and every GitHub side effect) that must survive.

``RETAINED_ATTEMPT_FIELDS`` is written out here rather than derived, so adding a
field to ``ToolState`` fails this test until someone classifies it. The same
shape as ``tests/mcp/test_checkout_state_contract.py``.

The module under test arrives with the implementation wave that wires the reset
into ``prepare_chain_attempt``; the import lives inside each test body so the
suite still collects while it does not exist.
"""

from __future__ import annotations

from dataclasses import fields
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path

from mergecraft.mcp.tool_state import (
    AnalyzerRunState,
    ApprovalRecord,
    CoverageRecord,
    ReviewRecord,
    TerminalSubmission,
    ToolState,
)

# Run-level state. Identity, trust, resolved settings, budgets and usage, the
# ``tool_calls`` audit trail, analyzer results (except their ``verified_ids``),
# checkout/repo state, and every record of a GitHub side effect.
#
# ``reviewer_dispatch_runs``, ``reviewer_dispatch_errors`` and
# ``dispatched_lens_ids`` are not here: they were once classified as run-level,
# but they record what the attempt's secondary reviewers produced, and keeping
# them let a failed attempt's findings be published and its reviewers satisfy a
# required-reviewer rule. Their spend lives in ``usage_entries``, which stays.
RETAINED_ATTEMPT_FIELDS = {
    "active_file_groups",
    "agent_deadline_s",
    "agent_diagnostic",
    "agent_sandbox_decision",
    "agent_started_monotonic",
    "analyzer_evidence",
    "analyzer_run",
    "attempt_id",
    "author",
    "approval_check_run_head",
    "approval_check_run_id",
    "author_association",
    "authority_trust",
    "autopromote_learnings",
    "background_processes",
    "blast_rule_set",
    "browser_daemon",
    "budget_exhausted",
    "budget_finalization_attempted",
    "budget_finalization_submitted",
    "capture_verdicts",
    "checkout_operation_lock",
    "checkout_scope_invalidated",
    "ci_evidence",
    "codex_login_source",
    "coverage",
    "credential_degradations",
    "dependency_installation",
    "diff_budget_reason",
    "evidence_run_id",
    "existing_plan_comment_id",
    "fallback_index",
    "fallback_occurred",
    "file_group_row_owners",
    "finalize_failure",
    "fix_labels",
    "git_show_cache",
    "had_progress_comment",
    "ignored_review_paths",
    "last_progress_body",
    "learnings_file_path",
    "learnings_persist_attempted",
    "learnings_review_delta",
    "learnings_seed",
    "lens_routing_decision",
    "linked_issues",
    "linked_repo_base_manifest",
    "linked_repo_review",
    "lite_review",
    "llm_review_timing",
    "model",
    "model_clamped",
    "modes",
    "offline_review",
    "on_finding",
    "operator_inputs_root",
    "oss",
    "phase_elapsed_s",
    "pinned_analyzer_settings",
    "policy_evaluation",
    "pr_number",
    "pr_untrusted_instruction_paths",
    # Gemini context-file guard: the running CLIs' trees, and a refusal that
    # must stick for the rest of the run.
    "gemini_tree_guards",
    "gemini_tree_refusal",
    "in_place_operations",
    "prepush_failure_count",
    "previous_plan_body",
    "primary_repo_key",
    "progress_comment",
    "publication_incomplete",
    "pull_request_labels",
    "pull_request_title",
    "reapproval",
    "red_green",
    "red_green_declaration",
    "repos",
    "requested_model",
    "review",
    "review_body_truncated",
    "review_comment_fallback_applied",
    "review_ignore",
    "review_inline_comments_demoted",
    "review_mcp_names",
    "review_mcp_servers",
    "review_publication_entrypoint",
    "review_publication_sticky_only",
    "review_replies",
    "review_round_cap_announced",
    "review_round_index",
    "review_scope",
    "review_scope_tool_call_start",
    "review_skill_paths",
    "review_skills_ledger",
    "review_stamp",
    "review_tree_baseline",
    "risk_classification",
    "risk_settings",
    "run_bound_progress_comment_id",
    "run_id",
    "run_manifest_trust",
    "scope_declaration",
    "scope_provenance",
    "setup_hook_failure",
    "setup_script_skip_reason",
    "sha_pinned",
    "skip_unbound",
    "slot_credential_locks",
    "static_checks",
    "static_checks_ran",
    "summary_file_path",
    "summary_persist_attempted",
    "summary_seed",
    "superseded_at_checkout",
    "terminal_publication_failed",
    "terminal_publication_mismatch",
    "todo_tracker",
    "tool_calls",
    "triage",
    "trust_self_review_level",
    "trust_tier",
    "unselected_proxy_default",
    "usage_entries",
    "was_updated",
    "xrepo_learnings_file_path",
    "xrepo_learnings_persist_attempted",
    "xrepo_learnings_seed",
}


def _attempt_state_module() -> Any:
    """Import the per-attempt reset unit; fail on an assertion while it is absent."""
    from importlib.util import find_spec

    assert find_spec("mergecraft.mcp.attempt_state") is not None, (
        "mergecraft.mcp.attempt_state is not implemented yet"
    )
    from mergecraft.mcp import attempt_state

    return attempt_state


def test_retained_attempt_fields_name_exactly_the_current_fields() -> None:
    """A field removed from ``ToolState`` must be removed from the retained set."""
    known = {field.name for field in fields(ToolState)}
    assert known >= RETAINED_ATTEMPT_FIELDS, sorted(RETAINED_ATTEMPT_FIELDS - known)


def test_every_tool_state_field_has_one_attempt_lifetime() -> None:
    """Per-attempt fields plus retained fields cover ``ToolState``, disjointly."""
    attempt_state = _attempt_state_module()
    reset = set(attempt_state.RESET_ATTEMPT_FIELDS)

    assert not reset & RETAINED_ATTEMPT_FIELDS, sorted(reset & RETAINED_ATTEMPT_FIELDS)
    assert reset | RETAINED_ATTEMPT_FIELDS == {field.name for field in fields(ToolState)}


def test_reset_restores_fresh_values() -> None:
    """Every reset field returns to what a fresh ``ToolState`` holds; usage survives."""
    attempt_state = _attempt_state_module()
    from mergecraft.findings.ledger_model import FindingLedger

    state = ToolState(repos={}, primary_repo_key="")
    state.terminal_submission = TerminalSubmission(
        id="sub-1",
        verdict="approve",
        summary="attempt one",
        findings=[],
        payload_hash="hash",
        submitted_at="2026-12-08T00:00:00Z",
        attempt_id=0,
    )
    state.terminal_submission_conflict = True
    state.prepared_run_packet = object()
    state.driver_reports_reads = True
    state.agent_findings = [{"fingerprint": "fp-agent"}]
    state.confirmed_findings = [{"fingerprint": "fp-confirmed"}]
    state.withdrawn_fingerprints = {"fp-dropped"}
    state.verified_ids = {"analyzer-hit"}
    state.last_terminal_rejection = "scope_unavailable"
    state.output = "the failed attempt's answer"
    state.approval = ApprovalRecord(would_approve=True, sha="deadbeef")
    state.selected_mode = "Review"
    state.final_summary_written = True
    coverage = CoverageRecord(
        authoritative_diff="diff --git a/x b/x", unreviewable_paths=["x"], diff_truncated=True
    )
    state.coverage = coverage
    state.diff_coverage_nudge_sent = True
    state.diff_coverage_nudge_count = 2
    state.diff_coverage_unread_at_first_refusal = 17
    state.review_depth_nudge_sent = True
    state.finding_ledger = FindingLedger()
    state.finding_ledger_loaded = True
    state.review_phase = "submit"
    state.judge_verdicts = [{"fingerprint": "fp-agent", "outcome": "keep"}]
    state.pending_review_publication = {"pull_number": 7, "body": "attempt one"}
    static_checks = [{"name": "mypy", "status": "failed"}]
    state.static_checks = static_checks
    state.static_checks_ran = True

    analyzer_run = AnalyzerRunState(ran=True, findings=[{"fingerprint": "fp-analyzer"}])
    analyzer_run.verified_ids = {"analyzer-hit"}
    state.analyzer_run = analyzer_run
    segmented = AnalyzerRunState(ran=True, findings=[{"fingerprint": "fp-segmented"}])
    segmented.verified_ids = {"analyzer-hit-segment"}
    state.analyzer_evidence = {None: segmented}
    usage = object()
    state.usage_entries = [usage]
    call = object()
    state.tool_calls = [call]
    receipt = ReviewRecord(id=1, node_id="n1", reviewed_sha="deadbeef", verdict="APPROVE")
    state.review = receipt

    attempt_state.reset_attempt_review_state(state)

    fresh = ToolState(repos={}, primary_repo_key="")
    mismatched = {
        name: getattr(state, name)
        for name in attempt_state.RESET_ATTEMPT_FIELDS
        if getattr(state, name) != getattr(fresh, name)
    }
    assert mismatched == {}, "these fields kept the failed attempt's value"

    assert state.static_checks is static_checks, "mechanical gate rows outlive the attempt"
    assert state.static_checks_ran is True, "a completed gate run is run-level evidence"
    assert state.coverage is coverage, "checkout-established coverage is run-level"
    assert state.coverage.authoritative_diff == "diff --git a/x b/x"
    assert state.coverage.diff_truncated is True, (
        "a truncated change set must still fail closed for the next attempt"
    )
    assert state.analyzer_run is analyzer_run, "the analyzer run itself is run-level"
    assert state.analyzer_run.verified_ids == set()
    assert state.analyzer_run.findings == [{"fingerprint": "fp-analyzer"}]
    assert state.analyzer_evidence is not None
    assert state.analyzer_evidence[None].verified_ids == set()
    assert state.analyzer_evidence[None].findings == [{"fingerprint": "fp-segmented"}]

    assert state.usage_entries == [usage]
    assert state.tool_calls == [call]
    assert state.review is receipt
    assert state.review_scope_tool_call_start == len(state.tool_calls)


def test_a_failed_required_gate_survives_a_fallback_attempt(tmp_path: Path) -> None:
    """A failed mechanical gate from a failed attempt still blocks the next approve.

    The approve gate reads ``static_checks`` only, and an empty list passes.
    Resetting the rows at the attempt boundary would let a fallback attempt
    approve a review whose required check already failed, which is the direction
    this project never relaxes.
    """
    from mergecraft.mcp.attempt_state import reset_attempt_review_state
    from mergecraft.mcp.tool_state import init_tool_state
    from mergecraft.mcp.verdict import (
        REJECTION_APPROVE_FAILED_GATE,
        build_validation_state,
        validate_submission,
    )

    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    state.static_checks = [{"name": "lint", "status": "failed"}]
    state.static_checks_ran = True

    reset_attempt_review_state(state)

    result = validate_submission(
        {"verdict": "approve", "summary": "no findings", "findings": []},
        state=build_validation_state(static_checks=list(state.static_checks)),
    )

    assert not result.accepted
    assert result.rejection_reason == REJECTION_APPROVE_FAILED_GATE


def test_a_rerun_clears_the_retained_failure(tmp_path: Path) -> None:
    """Guard: keeping the rows does not permanently block a later passing run."""
    from mergecraft.mcp.attempt_state import reset_attempt_review_state
    from mergecraft.mcp.tool_state import init_tool_state
    from mergecraft.mcp.verdict import build_validation_state, validate_submission

    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    state.static_checks = [{"name": "lint", "status": "failed"}]
    reset_attempt_review_state(state)
    # ``_persist_static_checks`` replaces a same-name row with the rerun's outcome.
    state.static_checks = [{"name": "lint", "status": "passed", "provenance": "declared"}]

    result = validate_submission(
        {"verdict": "approve", "summary": "no findings", "findings": []},
        state=build_validation_state(static_checks=list(state.static_checks)),
    )

    assert result.accepted, result.rejection_reason
