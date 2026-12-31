"""Terminal review verdict MCP tool (VP1) and semantic validation (VP2).

Records a typed terminal submission on ``ToolState`` without publishing to
GitHub. VP2 adds ``validate_submission`` and wires it into the tool so
schema-invalid and semantically-invalid payloads fail closed without setting
``terminal_submission``.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field, field_validator

from mergecraft.diff.sections import diff_lines, read_patch
from mergecraft.findings.agent_adapter import (
    coerce_agent_finding,
    normalize_agent_findings_via_pipeline,
)
from mergecraft.mcp.inline_anchors import valid_finding_line
from mergecraft.mcp.shared import ToolClass, ToolRefusedError, execute, tool
from mergecraft.mcp.tool_state import TerminalSubmission, ToolState, primary_repo_state
from mergecraft.modes._api_only_scope import API_ONLY_SCOPE
from mergecraft.review_taxonomy import FINDING_SEVERITIES
from mergecraft.tracing.redaction import redact_attrs

if TYPE_CHECKING:
    from collections.abc import Iterable

    from mergecraft.agents.shared import AgentRunContext
    from mergecraft.analyzers.finding import Finding
    from mergecraft.evidence.diff_coverage import DiffCoverageBreakdown
    from mergecraft.evidence.trajectory import ToolCallRecord
    from mergecraft.mcp.context import ToolContext
    from mergecraft.mcp.shared import ToolSpec

_ALLOWED_VERDICTS = frozenset({"approve", "request_changes"})
_ALLOWED_TOP_LEVEL_KEYS = frozenset({"verdict", "summary", "findings"})
_REQUIRED_TOP_LEVEL_KEYS = frozenset({"verdict", "summary"})
_REVIEW_MODES = frozenset({"Review", "IncrementalReview"})
# N3 / D10 — ``commit-info`` is deliberately absent. ``get_commit_info`` is a
# REPOSITORY_READ and may not register review scope, so no caller can name that
# provenance. The three remaining values are the paths that legitimately
# materialize a canonical review diff.
_SCOPE_PROVENANCE = frozenset({"api", "checkout", "local-diff"})
_UNIFIED_DIFF_MARKERS = ("diff --git", "--- a/", "+++ b/")

REJECTION_INVALID_VERDICT = "invalid_verdict"
REJECTION_UNKNOWN_FIELDS = "unknown_fields"
REJECTION_MISSING_REQUIRED_FIELDS = "missing_required_fields"
REJECTION_REQUEST_CHANGES_NO_FINDINGS = "request_changes_without_findings"
REJECTION_APPROVE_CONFIRMED_BLOCKER = "approve_with_confirmed_blocker"
REJECTION_APPROVE_FAILED_GATE = "approve_with_failed_required_gate"
REJECTION_CONFLICTING_SUBMISSION = "conflicting_submission"
REJECTION_SCOPE_UNAVAILABLE = "scope_unavailable"

_TERMINAL_TOOL_NAMES = frozenset({"submit_review_verdict", "create_pull_request_review"})


class ReviewPhase(StrEnum):
    """Closed review-phase vocabulary (D10 / VP4)."""

    INIT = "INIT"
    ESTABLISH_SCOPE = "ESTABLISH_SCOPE"
    COLLECT_EVIDENCE = "COLLECT_EVIDENCE"
    REVIEW = "REVIEW"
    NORMALIZE = "NORMALIZE"
    VERIFY_BLOCKERS = "VERIFY_BLOCKERS"
    SUBMIT = "SUBMIT"
    POLICY = "POLICY"
    PUBLISH = "PUBLISH"
    COMPLETE = "COMPLETE"


class VerdictDiagnostic(StrEnum):
    """Closed vocabulary for terminal-verdict shadow diagnostics (VP3)."""

    provider_failure = "provider_failure"
    provider_success_without_submission = "provider_success_without_submission"
    schema_invalid = "schema_invalid"
    semantic_invalid = "semantic_invalid"
    policy_rejection = "policy_rejection"
    agent_approved_but_blocked = "agent_approved_but_blocked"
    approved = "approved"
    fallback_triggered = "fallback_triggered"
    # #619 Task 3b — the terminal submission was recorded but the review that
    # carries it never published to GitHub (every 422 recovery attempt,
    # including the last-resort COMMENT retry, failed). Distinct from
    # ``provider_success_without_submission``: here a verdict *was* recorded,
    # it just never reached the Reviews tab.
    terminal_submission_unpublished = "terminal_submission_unpublished"


def span_attrs_for_verdict_diagnostic(
    diagnostic: VerdictDiagnostic,
    *,
    summary: str,
) -> dict[str, Any]:
    """Build redacted span attrs carrying a closed ``VerdictDiagnostic`` code."""
    return redact_attrs(
        {
            "verdict.diagnostic": diagnostic.value,
            "summary": summary,
        }
    )


def stamp_review_phase_on_active_span(phase: ReviewPhase) -> None:
    """Stamp ``review.phase`` on the active span when one is open (D10).

    OB4 / O9 — the same transition seam also emits a ``mergecraft.phase``
    point span via the active span's tracer, so the trace shows the
    lifecycle as it advances and a run that dies early visibly stops before
    the terminal phases. Best-effort: a span-emission failure must never
    break the transition itself (convention 3).
    """
    from mergecraft.tracing import Span
    from mergecraft.tracing.tracer import _ACTIVE_SPAN

    active = _ACTIVE_SPAN.get()
    if isinstance(active, Span):
        active.set_attribute("review.phase", phase.value)
        active.set_attribute("mergecraft.review.phase", phase.value)
        try:
            from mergecraft.tracing.signals import emit_phase

            emit_phase(active.tracer, phase=phase)
        except Exception:
            logger.debug("phase span emission skipped for {}", phase.value)


def _current_review_phase(tool_state: ToolState) -> ReviewPhase:
    raw = tool_state.review_phase
    if not raw:
        return ReviewPhase.INIT
    return ReviewPhase(raw)


def _looks_like_unified_diff(text: str) -> bool:
    return any(line.startswith(_UNIFIED_DIFF_MARKERS) for line in diff_lines(text))


class TerminalSubmissionRejectedError(ToolRefusedError):
    """Terminal validation refused the verdict, so nothing was recorded (#1211).

    A refused verdict is not a completed review. Raising the typed refusal lets
    ``execute()`` tag the error result, so the trajectory records the terminal
    call as ``ok=False, failure_class="refused"`` naming the rejection, instead
    of an ``ok=True`` completion claim for a call that recorded nothing. The
    agent still receives the same tool error text. Subclasses ``ValueError``
    (through ``ToolRefusedError``) so existing callers and pins keep working.
    """


def _raise_terminal_rejection(tool_state: ToolState, rejection_reason: str | None) -> None:
    reason = rejection_reason or ""
    record_terminal_rejection(tool_state, reason)
    msg = f"terminal submission rejected: {reason}"
    raise TerminalSubmissionRejectedError(msg)


def record_terminal_rejection(tool_state: ToolState, rejection_reason: str) -> None:
    """Remember why the most recent terminal tool attempt was refused (W5)."""
    tool_state.last_terminal_rejection = rejection_reason


def terminal_tool_was_attempted(tool_state: ToolState) -> bool:
    """Return whether a terminal review tool was invoked this run."""
    for call in tool_state.tool_calls[tool_state.review_scope_tool_call_start :]:
        tool_name = getattr(call, "tool", None)
        if tool_name in _TERMINAL_TOOL_NAMES:
            return True
    return False


def scope_blocks_terminal(tool_state: ToolState) -> bool:
    """Return whether review scope is missing for a terminal tool in Review modes."""
    if tool_state.checkout_scope_invalidated:
        return True
    mode = tool_state.selected_mode
    if mode not in _REVIEW_MODES:
        return False
    if tool_state.review_phase != ReviewPhase.INIT.value:
        return False
    primary = primary_repo_state(tool_state)
    if primary.diff_path:
        return False
    return not (mode == "IncrementalReview" and primary.incremental_changed_paths)


def _has_unsubmitted_review(tool_state: ToolState) -> bool:
    """Return whether a Review-mode run still lacks a terminal submission."""
    mode = tool_state.selected_mode
    if mode == "Review":
        return tool_state.terminal_submission is None
    if mode == "IncrementalReview":
        return tool_state.terminal_submission is None and not tool_state.final_summary_written
    return False


def record_scope_rejection_if_blocked(tool_state: ToolState) -> None:
    """Record a scope-guard refusal when post-run classification needs one (W5)."""
    if tool_state.last_terminal_rejection is not None:
        return
    if not scope_blocks_terminal(tool_state):
        return
    if terminal_tool_was_attempted(tool_state):
        record_terminal_rejection(tool_state, REJECTION_SCOPE_UNAVAILABLE)
        return
    if tool_state.selected_mode not in _REVIEW_MODES:
        return
    if not _has_unsubmitted_review(tool_state):
        return
    record_terminal_rejection(tool_state, REJECTION_SCOPE_UNAVAILABLE)


def _scope_refusal_detail(tool_state: ToolState) -> str:
    primary = primary_repo_state(tool_state)
    if primary.diff_path:
        return "diff_path is set but review_phase is still INIT"
    if primary.incremental_changed_paths:
        return "incremental_changed_paths is set but diff_path is missing"
    return "no materialized diff has been recorded yet (review_phase is INIT)"


def _scope_read_breakdown(
    tool_state: ToolState,
) -> tuple[DiffCoverageBreakdown, list[ToolCallRecord], str] | None:
    """Return the review scope's read coverage, its calls and the diff path.

    Scope is the incremental diff when a re-review materialised one, otherwise
    the full PR diff — the same text the reviewer was instructed to read.
    """
    from pathlib import Path

    from mergecraft.evidence.diff_coverage import compute_diff_coverage
    from mergecraft.evidence.trajectory import ToolCallRecord

    repo = primary_repo_state(tool_state)
    for raw in (repo.incremental_diff_path, repo.diff_path):
        if not raw:
            continue
        path = Path(str(raw))
        if not path.is_file():
            continue
        try:
            diff_text = read_patch(path)
        except OSError:
            continue
        calls: list[ToolCallRecord] = []
        for row in tool_state.tool_calls[tool_state.review_scope_tool_call_start :]:
            try:
                calls.append(
                    row if isinstance(row, ToolCallRecord) else ToolCallRecord.model_validate(row)
                )
            except Exception:  # a malformed audit row must not block a verdict
                continue
        return compute_diff_coverage(diff_text, calls, diff_path=str(path)), calls, str(path)
    return None


def diff_coverage_nudge_for_state(tool_state: ToolState) -> str | None:
    """Return the unread-range nudge for this run, or ``None``.

    The nudge normally fires once: after it is returned, the flag is set so a
    second submission is accepted even if the agent chose not to read every
    range. It fires again, up to ``DIFF_COVERAGE_NUDGE_CAP`` times in all, only
    while a large share of the change, removed lines included, is still unread
    (#1516). It asks for what the coverage gate counts, which on a re-review is the
    whole pull request and not only the new commits: a verdict
    submitted with most of a large diff unread got one nudge, paged through the
    rest and resubmitted with nothing new. It stays guidance, never a gate: once
    the cap is reached the submission is accepted, and nothing here changes
    findings, verdicts, or approval.
    """
    from mergecraft.evidence.coverage import gate_read_breakdown
    from mergecraft.evidence.diff_coverage import (
        DIFF_COVERAGE_NUDGE_CAP,
        coverage_nudge,
        largely_unread,
    )

    if tool_state.diff_coverage_nudge_sent:
        return None
    repo = primary_repo_state(tool_state)
    gate_breakdown = gate_read_breakdown(
        tool_state, part_ranges=os.environ.get("MERGECRAFT_SPLIT_PART_RANGES", "")
    )
    if gate_breakdown is not None:
        breakdown, path = gate_breakdown, str(repo.diff_path)
    else:
        # No full diff on disk: fall back to the diff the reviewer was handed.
        scope = _scope_read_breakdown(tool_state)
        if scope is None:
            return None
        breakdown, _calls, path = scope
    credit = tool_state.coverage.promotion_credit
    if credit is not None and breakdown.observed:
        # The gate does not ask for these files, so neither does the nudge. A run that
        # opened nothing earns no credit and keeps the full list.
        breakdown = replace(
            breakdown, files=tuple(f for f in breakdown.files if not credit.covers(f.path))
        )
    # The pre-flight repeats only while a large share of the change is unread and
    # the cap is not reached; the refusal that will not repeat says so.
    final = (
        tool_state.diff_coverage_nudge_count + 1 >= DIFF_COVERAGE_NUDGE_CAP
        or not largely_unread(breakdown)
    )
    nudge = coverage_nudge(
        breakdown,
        diff_path=path,
        driver_reports_reads=tool_state.driver_reports_reads,
        final=final,
        re_review=gate_breakdown is not None and bool(repo.incremental_diff_path),
    )
    if nudge is None:
        return None
    if tool_state.diff_coverage_nudge_count == 0:
        tool_state.diff_coverage_unread_at_first_refusal = breakdown.unread_lines
    tool_state.diff_coverage_nudge_count += 1
    tool_state.diff_coverage_nudge_sent = final
    logger.info(
        "diff coverage nudge {}/{}: {} unread added and {} removed line(s) across {} file(s)",
        tool_state.diff_coverage_nudge_count,
        DIFF_COVERAGE_NUDGE_CAP,
        breakdown.unread_lines,
        sum(file.unread_removed_count for file in breakdown.files),
        len(breakdown.unread_files()),
    )
    return nudge


def review_depth_nudge_for_state(tool_state: ToolState) -> str | None:
    """Return the one-time read-past-the-diff nudge for this run, or ``None``.

    It applies to a change in the high blast-radius lane, or a large one, whose
    review opened almost no source beyond the diff. The lane is read from the
    run's risk classification when one was resolved before the verdict; a run
    without one (an offline review) is judged on size alone. Like the coverage
    pre-flight it is guidance, never a gate: it fires once and the next
    submission is accepted whatever the reviewer did with it.
    """
    from mergecraft.evidence.diff_coverage import depth_nudge

    if tool_state.review_depth_nudge_sent:
        return None
    scope = _scope_read_breakdown(tool_state)
    if scope is None:
        return None
    breakdown, calls, path = scope
    source_files = {
        name
        for call in calls
        if call.intent == "read" and call.ok and call.outcome_ok is not False
        for name in call.paths
        if name != path
    }
    classification = tool_state.risk_classification
    nudge = depth_nudge(
        breakdown,
        source_files_read=len(source_files),
        high_lane=classification is not None and classification.lane == "high",
    )
    if nudge is None:
        return None
    tool_state.review_depth_nudge_sent = True
    logger.info("review depth nudge: {} source file(s) opened beyond the diff", len(source_files))
    return nudge


def refuse_unread_verdict(tool_state: ToolState) -> None:
    """Send a verdict back while the pre-flights still have something to ask for.

    Every tool that can record a fresh terminal verdict calls this, so a review posted
    without ``submit_review_verdict`` meets the same questions. Both pre-flights are
    advisory and bounded: once they are spent, the next submission proceeds.

    Raises:
        ValueError: With the unread ranges, or the one-time depth guidance.
    """
    nudge = diff_coverage_nudge_for_state(tool_state)
    if nudge is None:
        # One-time and advisory, after the diff itself has been read.
        nudge = review_depth_nudge_for_state(tool_state)
    if nudge is not None:
        raise ValueError(nudge)


def register_review_scope(
    tool_state: ToolState,
    *,
    diff_path: str,
    provenance: Literal["api", "checkout", "local-diff"],
    review_scope: str | None = None,
) -> None:
    """Record evidence-backed review scope and advance past ``INIT`` (D4)."""
    if provenance not in _SCOPE_PROVENANCE:
        msg = f"invalid scope provenance: {provenance!r}"
        raise ValueError(msg)
    primary_repo_state(tool_state).diff_path = diff_path
    tool_state.scope_provenance = provenance
    tool_state.checkout_scope_invalidated = False
    tool_state.review_scope = (
        review_scope
        if review_scope is not None
        else (API_ONLY_SCOPE if provenance == "api" else None)
    )
    from mergecraft.mcp.review_phase_machine import advance_review_phase

    advance_review_phase(tool_state, ReviewPhase.ESTABLISH_SCOPE)


def establish_offline_review_scope(tool_state: ToolState, *, diff_path: str) -> None:
    """Advance an offline run past ``INIT`` once its diff scope is materialized.

    ``checkout_pr`` is how the Action path establishes review scope, but an
    offline run (``--base``/``--head``, ``--diff``, ``--cwd``) has no PR to
    check out — its scope comes from the materialized diff. Without this
    transition the run stays in ``INIT`` and every terminal tool is refused
    by :func:`ensure_review_scope_for_terminal`, so an offline review could
    never record a verdict (issue #470).
    """
    register_review_scope(tool_state, diff_path=diff_path, provenance="local-diff")
    tool_state.offline_review = True


async def _resolve_pr_head_sha(ctx: ToolContext, *, pull_number: int) -> str:
    pr = await ctx.scm.get_pull(ctx.repo.owner, ctx.repo.name, pull_number)
    head = pr.get("head") or {}
    return str(head.get("sha") or "").strip().lower()


def confine_diff_path(ctx: ToolContext, diff_path: str) -> Path:
    """Resolve ``diff_path`` and require it under a registered checkout or the run tmpdir.

    ``diff_path`` comes from the reviewing agent, so reading it unconfined would
    let a crafted path (``/etc/...``, ``../..``, a symlink) be read and echoed
    through the scope-evidence errors (#1257). Symlinks are followed before the
    containment check, mirroring ``run_analyzers``.

    Raises:
        ValueError: The path resolves outside every authorized root.
    """
    resolved = Path(diff_path).resolve()
    roots = [Path(repo.dir).resolve() for repo in ctx.tool_state.repos.values()]
    for temp in (os.environ.get("MERGECRAFT_TEMP_DIR"), ctx.tmpdir):
        if temp:
            roots.append(Path(temp).resolve())
    if not any(resolved.is_relative_to(root) for root in roots):
        msg = (
            f"diff_path {diff_path!r} resolves outside the authorized roots "
            "(a registered checkout dir or the run tmpdir)"
        )
        raise ValueError(msg)
    return resolved


async def validate_review_scope_evidence(
    ctx: ToolContext,
    *,
    diff_path: str,
    head_sha: str,
) -> str:
    """Validate diff evidence and PR-head binding before scope is recorded (D4).

    Returns the lower-case API head SHA the evidence was validated against, so a
    caller that records review scope can bind the run to the exact commit it
    checked instead of leaving the checkout unbound.
    """
    path = confine_diff_path(ctx, diff_path)
    if not path.is_file():
        msg = f"diff_path does not exist: {diff_path}"
        raise ValueError(msg)
    text = read_patch(path)
    if not _looks_like_unified_diff(text):
        msg = f"diff_path is empty or not a unified diff: {diff_path}"
        raise ValueError(msg)
    pull_number = ctx.tool_state.pr_number or primary_repo_state(ctx.tool_state).issue_number
    if pull_number is None:
        msg = "establish_review_scope requires a PR number on this run"
        raise ValueError(msg)
    api_head = await _resolve_pr_head_sha(ctx, pull_number=int(pull_number))
    if not api_head:
        msg = "could not resolve PR head sha from the API"
        raise ValueError(msg)
    if head_sha.strip().lower() != api_head:
        msg = f"head_sha {head_sha!r} does not match the PR head {api_head!r} from the API"
        raise ValueError(msg)
    return api_head


async def reject_diff_that_does_not_match_the_pr(
    ctx: ToolContext, *, diff_path: str, pull_number: int
) -> str:
    """Bind a caller-supplied diff to the PR GitHub actually reports (D4).

    The caller supplies ``diff_path`` and can read the real ``head_sha`` from the
    API, so shape plus a matching head SHA proved only that a file exists and
    looks like a diff. A reviewing agent holding a shell tool could write any
    file and satisfy the fail-closed scope gate without reading the change —
    which is the one thing that gate exists to prevent.

    The diff's paths must therefore cover every path GitHub reports for the PR,
    and introduce none it does not report. This binds scope to the real change
    set; it does not authenticate hunk contents, so a diff naming the right
    files with altered bodies is still out of reach of this check.
    """
    from mergecraft.diff import changed_paths_in_diff
    from mergecraft.mcp.checkout import pull_request_path_expectations

    text = read_patch(confine_diff_path(ctx, diff_path))
    renames: dict[str, str] = {}
    required, allowed = await pull_request_path_expectations(
        ctx, pull_number=pull_number, renames=renames
    )
    if not required:
        msg = "could not resolve the PR's changed files from the API"
        raise ValueError(msg)
    from mergecraft.review_policy.ignore_paths import ReviewIgnore

    ignore = ctx.tool_state.review_ignore
    if isinstance(ignore, ReviewIgnore) and ignore.active:
        # Files the operator's ignore_paths keep out of review need not be in the diff,
        # but a rename leaves scope only when its source is ignored too.
        changed = sorted(allowed)
        required = {
            path
            for path in required
            if not ignore.all_ignored(
                [path, renames[path]] if path in renames else [path], changed_paths=changed
            )
        }
    diff_paths = set(changed_paths_in_diff(text))
    if not diff_paths:
        msg = "diff_path names no files; it cannot describe the PR head"
        raise ValueError(msg)
    missing = sorted(required - diff_paths)
    unexpected = sorted(diff_paths - allowed)
    if missing or unexpected:
        detail: list[str] = []
        if missing:
            detail.append(f"missing {len(missing)} file(s) the PR changes: {missing[:5]}")
        if unexpected:
            detail.append(f"names {len(unexpected)} file(s) the PR does not: {unexpected[:5]}")
        msg = f"diff_path does not match the pull request — {'; '.join(detail)}"
        raise ValueError(msg)
    return text


async def check_terminal_scope(tool_state: ToolState, tool_name: str) -> None:
    """Bind both verdict entry points to the worktree that supplied source reads."""
    from mergecraft.mcp.checkout import CHECKOUT_CHANGED, checkout_matches
    from mergecraft.utils.blocking import run_blocking

    async with tool_state.checkout_operation_lock:
        ensure_review_scope_for_terminal(tool_state, tool_name)
        primary = primary_repo_state(tool_state)
        # A files-API diff may still have a real checkout. Only a successful
        # branch switch records push_dest. Offline reviews use a local diff.
        if tool_state.scope_provenance != "checkout" and primary.push_dest is None:
            return
        if tool_state.coverage.checkout_changed or not await run_blocking(
            checkout_matches, primary.dir, primary.checkout_sha
        ):
            tool_state.coverage.checkout_changed = True
            _raise_terminal_rejection(tool_state, CHECKOUT_CHANGED)


def ensure_review_scope_for_terminal(tool_state: ToolState, tool_name: str) -> None:
    """Raise when a Review-mode terminal tool runs before review scope exists (D10).

    Scope is evidence-backed (D4) and may be established by ``checkout_pr``,
    :func:`establish_review_scope`, or :func:`establish_offline_review_scope`.
    ``get_commit_info`` may not establish scope (N3 / D10) — it is a
    ``REPOSITORY_READ`` and its patch is an inspection artifact only.
    """
    mode = tool_state.selected_mode
    # A run with no selected mode is adopted as ``Review`` once its terminal
    # verdict is accepted (``adopt_review_mode_for_accepted_verdict``), so it
    # needs review scope exactly as a Review run does, whatever its phase.
    if (
        not tool_state.checkout_scope_invalidated
        and mode is not None
        and (mode not in _REVIEW_MODES or _current_review_phase(tool_state) != ReviewPhase.INIT)
    ):
        return
    if primary_repo_state(tool_state).diff_path:
        return
    if mode == "IncrementalReview":
        primary = primary_repo_state(tool_state)
        if primary.incremental_changed_paths:
            return
    detail = _scope_refusal_detail(tool_state)
    record_terminal_rejection(tool_state, REJECTION_SCOPE_UNAVAILABLE)
    routes = (
        "checkout_pr (fetch the PR branch or degrade to api-only with diffPath)",
        "establish_review_scope (diff_path + base_sha + head_sha matching the PR head)",
        "get_commit_info (when sha equals the PR head — writes commit-<sha>.diff)",
        "offline runs via --base/--head, --diff, or --cwd (establish_offline_review_scope)",
    )
    msg = (
        f"{tool_name} requires review scope before the terminal verdict can be "
        f"recorded. Establish scope via one of: {'; '.join(routes)}. "
        f"This run: {detail}."
    )
    # A typed refusal, like the validation rejections: the trajectory records
    # ``ok=False, failure_class="refused"`` instead of a completion claim (#1211).
    raise TerminalSubmissionRejectedError(msg)


def record_validated_terminal_submission(
    ctx: ToolContext,
    submission: dict[str, Any],
    *,
    findings: list[Any] | None = None,
) -> TerminalSubmission:
    """Validate and record a terminal submission on ``ToolState`` (VP4 delegate path)."""
    payload_hash = _canonical_payload_hash(_submission_dict_for_hash(submission))
    existing = ctx.tool_state.terminal_submission

    if existing is not None:
        if existing.payload_hash == payload_hash:
            if ctx.tool_state.terminal_submission_conflict:
                return existing
            validation = validate_submission(
                submission,
                state=validation_state_from_tool_context(ctx),
            )
            if not validation.accepted:
                _raise_terminal_rejection(ctx.tool_state, validation.rejection_reason)
            return existing
        # Draft backfill can uncover a blocker after an approval was banked.
        # Validate the correction below before replacing the original record.
        correcting_blocked_approval = (
            existing.attempt_id == ctx.tool_state.attempt_id
            and existing.verdict == "approve"
            and submission.get("verdict") == "request_changes"
            and not ctx.tool_state.terminal_submission_conflict
            and _blocks_approve(validation_state_from_tool_context(ctx))
        )
        if not correcting_blocked_approval:
            ctx.tool_state.terminal_submission_conflict = True
            msg = (
                "terminal submission conflict: a different verdict payload was already "
                "recorded for this run"
            )
            raise ValueError(msg)

    validation = validate_submission(
        submission,
        state=validation_state_from_tool_context(ctx),
    )
    if not validation.accepted:
        _raise_terminal_rejection(ctx.tool_state, validation.rejection_reason)

    verdict = submission["verdict"]
    summary = submission["summary"]
    resolved_findings = findings if findings is not None else list(submission.get("findings") or [])

    recorded = TerminalSubmission(
        id=uuid.uuid4().hex,
        verdict=verdict,
        summary=str(summary),
        findings=list(resolved_findings),
        payload_hash=payload_hash,
        submitted_at=datetime.now(UTC).isoformat(),
        attempt_id=ctx.tool_state.attempt_id,
        reviewed_sha=primary_repo_state(ctx.tool_state).checkout_sha,
    )
    ctx.tool_state.terminal_submission = recorded
    ctx.tool_state.terminal_submission_conflict = False
    return recorded


def verdict_satisfies_attempt(
    submission: TerminalSubmission,
    *,
    current_attempt_id: int,
) -> bool:
    """Return whether ``submission`` belongs to the active model-chain attempt (V7)."""
    return submission.attempt_id == current_attempt_id


def _canonical_payload_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _submission_dict_for_hash(submission: dict[str, Any]) -> dict[str, Any]:
    """Return a JSON-serializable submission dict for canonical hashing."""
    findings_raw = submission.get("findings") or []
    serializable_findings: list[Any] = []
    for item in findings_raw:
        if hasattr(item, "model_dump"):
            serializable_findings.append(item.model_dump())
        else:
            serializable_findings.append(item)
    return {
        "verdict": submission["verdict"],
        "summary": submission["summary"],
        "findings": serializable_findings,
    }


@dataclass(frozen=True, slots=True)
class SubmissionValidation:
    """Typed validator result (D5) — not a bare bool."""

    accepted: bool
    rejection_reason: str | None


def _finding_fingerprint(item: Any) -> str:
    if isinstance(item, dict):
        return str(item.get("fingerprint") or "")
    return str(getattr(item, "fingerprint", "") or "")


def _coerce_confirmed_finding(item: Any) -> Finding | None:
    from mergecraft.analyzers.finding import Finding, FindingValidationError, make_finding

    if isinstance(item, Finding):
        return item
    if not isinstance(item, dict):
        return None
    try:
        return Finding.model_validate(item)
    except (FindingValidationError, ValueError, TypeError):  # fmt: skip
        pass
    severity = item.get("severity")
    if not severity:
        return None
    from typing import cast

    from mergecraft.analyzers.finding import IntroducedByPr

    introduced_raw = str(item.get("introduced_by_pr") or "unknown")
    introduced = cast(
        "IntroducedByPr",
        introduced_raw if introduced_raw in {"true", "false", "unknown"} else "unknown",
    )
    # The fallback constructor validates too — a present-but-invalid category,
    # severity or confidence, or a non-numeric line, must return ``None`` like
    # any other unreadable row rather than raising out through the approve gate.
    try:
        return make_finding(
            tool=str(item.get("tool") or "agent"),
            rule_id=str(item.get("rule_id") or "agent:confirmed"),
            category=str(item.get("category") or "Functional Correctness"),
            severity=str(severity),
            confidence=str(item.get("confidence") or "likely"),
            message=str(item.get("message") or item.get("body") or ""),
            path=str(item.get("path") or ""),
            start_line=int(item.get("start_line") or item.get("line") or 1),
            end_line=int(item.get("end_line") or item.get("line") or 1),
            source="agent",
            fingerprint=str(item.get("fingerprint") or "") or None,
            introduced_by_pr=introduced,
        )
    except (FindingValidationError, ValueError, TypeError):  # fmt: skip
        return None


@dataclass(frozen=True, slots=True)
class ValidationState:
    """The graded consultation inputs ``validate_submission`` reads (D5, D12).

    Finding rows rejected as ungradable still block approve. Ledger lifecycle
    states (``findings.lifecycle``) are orthogonal and enforced at
    ``FindingLedger.record``. Advisory thread outcomes are classified separately
    by ``findings.outcomes.classify_thread_outcome``.

    Every analyzer and agent row this run knows about is graded exactly once,
    by ``build_validation_state``, into one of three populations. Producer and
    consumer therefore agree by construction instead of by ``getattr`` — the
    approve gate cannot silently read ``None`` for a renamed field.

    Attributes:
        terminal_submission: The verdict already recorded on this run, if any.
        terminal_submission_conflict: True once a conflicting payload arrived.
        confirmed_findings: Findings the agent itself asserted — verifier
            confirms and agent-authored rows. Withdrawn rows are already gone.
        unverified_findings: Analyzer rows nobody verified or withdrew.
        policy_findings: Rows the server computed from repository policy. This
            population is a fourth lane on purpose: the agent's ``drop`` valve
            retires its own claims, never a rule the repository wrote.
        ungradable_fingerprints: Rows no coercion could read. They block, since
            approving over a finding nobody could grade is the fail-open branch.
        static_checks: The last ``run_static_checks`` status rows.
        withdrawn_fingerprints: What a verifier ``drop`` retired this run.
    """

    terminal_submission: TerminalSubmission | None = None
    terminal_submission_conflict: bool = False
    confirmed_findings: tuple[Finding, ...] = ()
    unverified_findings: tuple[Finding, ...] = ()
    policy_findings: tuple[Finding, ...] = ()
    ungradable_fingerprints: tuple[str, ...] = ()
    static_checks: tuple[dict[str, str], ...] = ()
    withdrawn_fingerprints: frozenset[str] = frozenset()


def build_validation_state(
    *,
    terminal_submission: TerminalSubmission | None = None,
    terminal_submission_conflict: bool = False,
    asserted_findings: Iterable[Any] = (),
    analyzer_findings: Iterable[Any] = (),
    verified_fingerprints: Iterable[str] = (),
    static_checks: Iterable[Any] = (),
    withdrawn_fingerprints: Iterable[str] = (),
    policy_findings: Iterable[Any] = (),
) -> ValidationState:
    """Grade every known finding once and return the partitioned state.

    One pass, not two inverted ones: a row is withdrawn (dropped), asserted or
    verified (confirmed), readable but unverified, or ungradable. ``asserted``
    rows are graded first so a fingerprint the agent confirmed is never also
    counted as unverified.

    Policy rows are graded outside that walk: ``drop`` withdraws agent claims,
    so it may not filter a row the repository's own rules produced. An
    unreadable policy row still joins ``ungradable_fingerprints`` — approving
    over a policy row nobody could grade would be the fail-open branch.

    Args:
        terminal_submission (TerminalSubmission | None): Recorded verdict.
        terminal_submission_conflict (bool): Whether a conflict was recorded.
        asserted_findings (Iterable[Any]): Rows the agent asserted itself.
        analyzer_findings (Iterable[Any]): Rows the analyzer run produced.
        verified_fingerprints (Iterable[str]): Fingerprints a verifier confirmed.
        static_checks (Iterable[Any]): ``run_static_checks`` status rows.
        withdrawn_fingerprints (Iterable[str]): Fingerprints a ``drop`` retired.
        policy_findings (Iterable[Any]): Server-computed policy rows, never
            subject to withdrawal.

    Returns:
        ValidationState: The graded populations, ready for the gate.

    Examples:
        >>> state = build_validation_state()
        >>> state.confirmed_findings, state.unverified_findings
        ((), ())
    """
    withdrawn = frozenset(withdrawn_fingerprints)
    verified = frozenset(verified_fingerprints)

    confirmed: list[Finding] = []
    unverified: list[Finding] = []
    ungradable: list[str] = []
    seen: set[str] = set()

    def _grade(item: Any, *, asserted: bool) -> None:
        fingerprint = _finding_fingerprint(item)
        if fingerprint and (fingerprint in withdrawn or fingerprint in seen):
            return
        coerced = _coerce_confirmed_finding(item)
        if coerced is None:
            # An asserted row the agent wrote badly is its own problem; an
            # analyzer row nobody can read is a blocker. Either way the
            # fingerprint stays unspent: a malformed asserted row must not
            # claim the fingerprint of the analyzer row that carries the same
            # one, which would drop a real blocker out of both populations.
            if not asserted:
                ungradable.append(fingerprint or "<no fingerprint>")
            return
        if fingerprint:
            seen.add(fingerprint)
        if asserted or fingerprint in verified:
            confirmed.append(coerced)
        else:
            unverified.append(coerced)

    for item in asserted_findings:
        _grade(item, asserted=True)
    for item in analyzer_findings:
        _grade(item, asserted=False)

    policy: list[Finding] = []
    for item in policy_findings:
        coerced = _coerce_confirmed_finding(item)
        if coerced is None:
            ungradable.append(_finding_fingerprint(item) or "<no fingerprint>")
            continue
        policy.append(coerced)

    return ValidationState(
        terminal_submission=terminal_submission,
        terminal_submission_conflict=terminal_submission_conflict,
        confirmed_findings=tuple(confirmed),
        unverified_findings=tuple(unverified),
        policy_findings=tuple(policy),
        ungradable_fingerprints=tuple(ungradable),
        static_checks=tuple(dict(row) for row in static_checks if isinstance(row, dict)),
        withdrawn_fingerprints=withdrawn,
    )


def _blocks_approve(state: ValidationState) -> bool:
    """Whether any finding this run knows about must prevent an ``approve`` (D12, #263).

    One walk over both populations, because the rejection is the same either
    way: a blocking severity that survives the causality policy closes the
    approve path, whether a verifier confirmed the finding or nobody looked at
    it. Attribution is *not* a second condition — under the default
    ``base_comparison: "diff"`` no base run happens, so every diff-scoped
    finding stays ``introduced_by_pr: "unknown"`` and gating on ``"true"`` would
    exempt ruff, mypy, bandit and semgrep from the gate entirely. Where a base
    run *did* happen, a pre-existing finding is stamped ``"false"`` and the
    causality policy already downgrades it below the blocking threshold.

    The agent's valves are ``drop`` (the fingerprint leaves the state) and
    ``downgrade`` (the stored severity is rewritten), both applied before this
    runs — so approve stays reachable under a fail-closed gate. Neither valve
    reaches ``policy_findings``: those rows are computed from the repository's
    own rules and are not an agent claim to retire.

    Args:
        state (ValidationState): The graded populations for this run.

    Returns:
        bool: True when ``approve`` must be rejected.

    Examples:
        >>> _blocks_approve(build_validation_state())
        False
    """
    from mergecraft.agents.gates import blocking_findings

    if state.ungradable_fingerprints:
        logger.warning(
            "{} analyzer finding(s) could not be graded; blocking approve: {}",
            len(state.ungradable_fingerprints),
            ", ".join(state.ungradable_fingerprints),
        )
        return True
    return bool(
        blocking_findings(
            [
                *state.confirmed_findings,
                *state.unverified_findings,
                *state.policy_findings,
            ]
        )
    )


def withdrawn_fingerprints_for_state(tool_state: ToolState, *, tmpdir: str | None) -> set[str]:
    """Collect the fingerprints a verifier ``drop`` retired.

    ``ToolState.withdrawn_fingerprints`` is authoritative **within a run** —
    only canonical fingerprints survive the learnings round trip, so the live
    set is what makes the valve reliable here. The learnings file is the
    **cross-run** memory of the same decision, read through the parser analyzer
    suppression uses, and is unioned in so a drop recorded before this state was
    built (or by an earlier run) still counts. The default tmpdir path is
    resolved the way the writer resolves it, or a run that never set an explicit
    learnings path would not see its own file.
    """
    from mergecraft.analyzers.scope import withdrawn_fingerprints
    from mergecraft.utils.learnings import learnings_file_path

    candidates: list[str] = [
        raw for raw in (tool_state.learnings_file_path, tool_state.xrepo_learnings_file_path) if raw
    ]
    if not candidates and tmpdir:
        candidates.append(learnings_file_path(tmpdir))

    collected: set[str] = set(tool_state.withdrawn_fingerprints)
    for raw in candidates:
        path = Path(raw)
        if not path.is_file():
            continue
        collected |= set(withdrawn_fingerprints(path.read_text(encoding="utf-8")))
    return collected


def _policy_rows_from_state(tool_state: ToolState) -> tuple[Any, ...]:
    """Return the policy population this run computed, if it computed one."""
    from mergecraft.policy.review import PolicyEvaluation

    evaluation = tool_state.policy_evaluation
    if isinstance(evaluation, PolicyEvaluation):
        return evaluation.rows
    return ()


def validation_state_from_tool_state(
    tool_state: ToolState,
    *,
    tmpdir: str | None = None,
    policy_findings: Iterable[Any] | None = None,
) -> ValidationState:
    """Grade a live ``ToolState`` into the state ``validate_submission`` reads.

    ``policy_findings`` defaults to the population cached on the state, so a
    caller that already evaluated policy (or that has only a ``ToolState`` to
    hand) reads the same rows the terminal submission saw.

    The asserted population includes every finding a reviewer run recorded
    (:func:`reviewer_dispatch_finding_rows`), after the primary's confirmed
    rows, so the approve re-validation reads the same reviewers the packet does.
    """
    analyzer_run = tool_state.analyzer_run
    verified: set[str] = set(tool_state.verified_ids)
    if analyzer_run is not None:
        verified |= set(analyzer_run.verified_ids)
    return build_validation_state(
        terminal_submission=tool_state.terminal_submission,
        terminal_submission_conflict=tool_state.terminal_submission_conflict,
        asserted_findings=[
            *tool_state.confirmed_findings,
            *reviewer_dispatch_finding_rows(tool_state),
        ],
        analyzer_findings=analyzer_run.findings if analyzer_run is not None else (),
        verified_fingerprints=verified,
        static_checks=tool_state.static_checks,
        withdrawn_fingerprints=withdrawn_fingerprints_for_state(tool_state, tmpdir=tmpdir),
        policy_findings=(
            _policy_rows_from_state(tool_state) if policy_findings is None else policy_findings
        ),
    )


def validation_state_from_tool_context(ctx: ToolContext | AgentRunContext) -> ValidationState:
    """Build the consultation object from a live tool or agent-run context.

    Policy is evaluated first, so every caller of the approve gate sees the one
    population ``ensure_policy_evaluated`` cached — the terminal submission,
    ``validate_submission`` and the packet cannot disagree about it.

    The post-run revalidation holds an ``AgentRunContext`` rather than a
    ``ToolContext``; both carry the run's ``ToolState`` and ``tmpdir``, which is
    all this builder reads.
    """
    from mergecraft.policy.review import ensure_policy_evaluated

    return validation_state_from_tool_state(
        ctx.tool_state,
        tmpdir=ctx.tmpdir,
        policy_findings=ensure_policy_evaluated(ctx),
    )


def validate_submission(
    submission: dict[str, Any], *, state: ValidationState
) -> SubmissionValidation:
    """Pure semantic + structural validation for a terminal verdict payload (D5, D9)."""
    if state.terminal_submission_conflict:
        return SubmissionValidation(
            accepted=False,
            rejection_reason=REJECTION_CONFLICTING_SUBMISSION,
        )

    if not isinstance(submission, dict):
        return SubmissionValidation(
            accepted=False,
            rejection_reason=REJECTION_MISSING_REQUIRED_FIELDS,
        )

    unknown = set(submission.keys()) - _ALLOWED_TOP_LEVEL_KEYS
    if unknown:
        return SubmissionValidation(
            accepted=False,
            rejection_reason=REJECTION_UNKNOWN_FIELDS,
        )

    for key in _REQUIRED_TOP_LEVEL_KEYS:
        if key not in submission:
            return SubmissionValidation(
                accepted=False,
                rejection_reason=REJECTION_MISSING_REQUIRED_FIELDS,
            )

    verdict = submission["verdict"]
    if verdict not in _ALLOWED_VERDICTS:
        return SubmissionValidation(
            accepted=False,
            rejection_reason=REJECTION_INVALID_VERDICT,
        )

    findings_raw = submission.get("findings", [])
    if findings_raw is None:
        findings_raw = []
    if not isinstance(findings_raw, list):
        return SubmissionValidation(
            accepted=False,
            rejection_reason=REJECTION_MISSING_REQUIRED_FIELDS,
        )

    if verdict == "request_changes" and len(findings_raw) == 0:
        return SubmissionValidation(
            accepted=False,
            rejection_reason=REJECTION_REQUEST_CHANGES_NO_FINDINGS,
        )

    if verdict == "approve":
        from mergecraft.agents.gates import has_failed_required_static_check

        if _blocks_approve(state):
            return SubmissionValidation(
                accepted=False,
                rejection_reason=REJECTION_APPROVE_CONFIRMED_BLOCKER,
            )
        if has_failed_required_static_check(list(state.static_checks)):
            return SubmissionValidation(
                accepted=False,
                rejection_reason=REJECTION_APPROVE_FAILED_GATE,
            )

    return SubmissionValidation(accepted=True, rejection_reason=None)


_LINE_FIELD_KEYS: tuple[str, ...] = ("line", "start_line", "end_line")
_OPTIONAL_RANGE_KEYS: frozenset[str] = frozenset({"start_line", "end_line"})


def _line_field_error(index: int, key: str, value: object) -> str:
    return (
        f"findings[{index}]: {key} must be an integer >= 1, got {value!r}; "
        "omit line for a file-level finding"
    )


def _validate_finding_line_fields(item: object, index: int) -> None:
    """Refuse a present line field that is not an integer >= 1 (D9)."""
    if not isinstance(item, dict):
        return
    for key in _LINE_FIELD_KEYS:
        if key not in item:
            continue
        if item[key] is None and key in _OPTIONAL_RANGE_KEYS:
            # A recorded finding is dumped with every field, so a single-line
            # finding comes back with a null range bound. That is "no range",
            # not a malformed line.
            continue
        if valid_finding_line(item[key]) is None:
            msg = _line_field_error(index, key, item[key])
            raise ValueError(msg)


def _sanitize_submit_findings(raw: list[object]) -> list[Any]:
    """Drop malformed draft rows instead of failing the whole terminal submit."""
    from pydantic import ValidationError

    coerced: list[Any] = []
    for index, item in enumerate(raw):
        _validate_finding_line_fields(item, index)
        if isinstance(item, dict) and item.get("raised_by") is not None:
            msg = (
                f"findings[{index}]: raised_by is server-stamped and must not "
                "appear in submit_review_verdict payloads"
            )
            raise ValueError(msg)
        try:
            finding = coerce_agent_finding(item)
        except (ValidationError, ValueError, TypeError) as exc:
            if isinstance(item, dict):
                path = item.get("path")
                body = item.get("body")
                if path in (None, "") and body in (None, ""):
                    logger.warning(
                        "submit_review_verdict: dropped incomplete finding {}: {}",
                        index,
                        exc,
                    )
                    continue
            raise
        if finding.severity not in FINDING_SEVERITIES:
            msg = f"findings[{index}]: invalid severity {finding.severity!r}"
            raise ValueError(msg)
        coerced.append(finding)
    return coerced


def purge_malformed_agent_findings(tool_state: ToolState) -> int:
    """Drop incomplete agent drafts that would block terminal submit (not ``Finding`` rows)."""
    from pydantic import ValidationError

    kept: list[dict[str, Any]] = []
    removed = 0
    for row in tool_state.agent_findings:
        if not isinstance(row, dict):
            removed += 1
            continue
        if _coerce_confirmed_finding(row) is not None:
            kept.append(row)
            continue
        try:
            coerce_agent_finding(row)
        except (ValidationError, ValueError, TypeError):
            path = row.get("path")
            body = row.get("body")
            if path in (None, "") and body in (None, ""):
                removed += 1
                continue
        kept.append(row)
    tool_state.agent_findings = kept
    return removed


class SubmitReviewVerdictParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verdict: Literal["approve", "request_changes"]
    summary: str
    findings: list[Any] = Field(default_factory=list)

    @field_validator("findings", mode="before")
    @classmethod
    def _coerce_findings(cls, value: object) -> list[Any]:
        if not isinstance(value, list):
            msg = "findings must be a list"
            raise ValueError(msg)
        return _sanitize_submit_findings(list(value))


def recorded_submission_payload(submission: Any) -> dict[str, Any]:
    findings: list[Any] = []
    for item in submission.findings:
        if hasattr(item, "model_dump"):
            findings.append(item.model_dump(mode="json"))
        else:
            findings.append(item)
    return {
        "verdict": submission.verdict,
        "summary": submission.summary,
        "findings": findings,
    }


def _backfill_agent_findings_from_terminal_submission(
    tool_state: ToolState,
    findings: Iterable[Any],
    *,
    skip_fingerprints: frozenset[str] = frozenset(),
) -> list[str]:
    """Merge terminal-submission findings into ``agent_findings`` by fingerprint (#619).

    :func:`mergecraft.evidence.findings.load_run_findings` — the one loader the
    approval gate and the merge-evidence packet both call — reads only
    ``ToolState.agent_findings`` and ``ToolState.analyzer_run.findings``. It
    never reads ``TerminalSubmission.findings`` directly. Before this merge, a
    finding that reached ``submit_review_verdict`` — confirmed by a verifier,
    a blocking analyzer row, or newly authored by the agent — but was never
    drafted through ``verify_agent_findings`` (or was drafted with body text
    that no longer matches byte-for-byte, since ``AgentFinding.identity()``
    falls back to hashing ``path`` + ``body``) was simply invisible to
    ``decide_approval``: the run would auto-approve over a finding its own
    terminal payload carried. This is the #619 leak.

    A fingerprint already present in ``agent_findings`` is left untouched — a
    ``record_finding_verdict`` downgrade (or any other write) to that row
    must win over a stale draft the terminal payload happens to repeat, and
    this merge must never duplicate a row that already exists.

    A policy row is not an agent claim. It reaches the terminal payload as a
    draft the server appended, so back-filling it here would store a copy in
    ``agent_findings`` — where the agent's ``drop`` valve and the CI merge both
    treat it as an agent claim. ``skip_fingerprints`` names the policy
    population so the backfill leaves it alone.

    Args:
        tool_state (ToolState): The run's mutable tool state.
        findings (Iterable[Any]): Normalized terminal-submission findings —
            ``AgentFinding`` instances or dict rows.
        skip_fingerprints (frozenset[str], optional): Fingerprints that are
            server-computed and must not be stored as agent rows. Defaults to
            an empty set.

    Returns:
        list[str]: Fingerprints that had to be back-filled, in submission
        order. A non-empty result is the leak signal callers log.

    Examples:
        >>> from mergecraft.mcp.tool_state import init_tool_state
        >>> state = init_tool_state(owner="acme", name="demo", dir=".")
        >>> _backfill_agent_findings_from_terminal_submission(state, [])
        []
    """
    from mergecraft.analyzers.finding import normalize_agent_supplied_fingerprint
    from mergecraft.findings.agent_adapter import agent_finding_to_finding

    existing: set[str] = set()
    for row in tool_state.agent_findings:
        fingerprint = row.get("fingerprint") if isinstance(row, dict) else None
        if isinstance(fingerprint, str) and fingerprint:
            existing.add(fingerprint)

    backfilled: list[str] = []
    for item in findings:
        fingerprint = (
            str(item.identity()) if hasattr(item, "identity") else _finding_fingerprint(item)
        )
        if not fingerprint:
            continue
        # A model-supplied slug (``ci-static-llms-full-stale``) must become hex here,
        # as it does on every other way into the run: the short-id renderers reject
        # anything else, and the CLI then fails before printing the review.
        try:
            fingerprint = normalize_agent_supplied_fingerprint(fingerprint)
        except (TypeError, ValueError):
            continue
        if fingerprint in existing or fingerprint in skip_fingerprints:
            continue
        # Store the ``Finding``-shaped row ``load_run_findings`` can actually
        # parse — mirrors ``verify_agent_findings_tool``'s storage (VF1.mcp/
        # verification.py). A bare ``AgentFinding`` dump (``body``, no
        # ``tool``/``rule_id``/``message``) always fails
        # ``Finding.model_validate`` (``extra="forbid"``) and is silently
        # dropped by ``typed_findings_from_rows`` — that mismatch, not a
        # missing merge alone, is why a confirmed agent finding could vanish
        # from the packet even when this backfill runs (#619).
        if hasattr(item, "identity"):
            typed = agent_finding_to_finding(item, rule_id="agent:terminal")
            row = typed.model_dump(mode="json")
        elif hasattr(item, "model_dump"):
            row = item.model_dump(mode="json")
        else:
            row = dict(item)
        row["fingerprint"] = fingerprint
        tool_state.agent_findings.append(row)
        existing.add(fingerprint)
        backfilled.append(fingerprint)
    return backfilled


def _latest_agent_rows(tool_state: ToolState) -> dict[str, dict[str, Any]]:
    """Map fingerprint to the stored ``agent_findings`` row (downgrades live there)."""
    rows: dict[str, dict[str, Any]] = {}
    for row in tool_state.agent_findings:
        if isinstance(row, dict):
            fingerprint = row.get("fingerprint")
            if isinstance(fingerprint, str) and fingerprint:
                rows[fingerprint] = row
    return rows


def reviewer_dispatch_finding_rows(tool_state: ToolState) -> list[dict[str, Any]]:
    """Return every finding a server-side or subagent reviewer run recorded.

    Rows come from ``reviewer_dispatch_runs`` (secondary reviewers and file
    groups), each stamped with the reviewer that raised it. When the same
    fingerprint is stored in ``agent_findings``, that stored row wins, so a
    ``record_finding_verdict`` downgrade is honoured. Run-scoped rows (run
    health, never a change finding) are left out.

    Args:
        tool_state (ToolState): The run's tool state.

    Returns:
        list[dict[str, Any]]: The rows, in dispatch order.

    Examples:
        >>> from mergecraft.mcp.tool_state import init_tool_state
        >>> reviewer_dispatch_finding_rows(init_tool_state(owner="a", name="b", dir="."))
        []
    """
    latest = _latest_agent_rows(tool_state)
    rows: list[dict[str, Any]] = []
    for run in tool_state.reviewer_dispatch_runs:
        for raw in run.findings:
            if not isinstance(raw, dict):
                continue
            fingerprint = raw.get("fingerprint")
            stored = latest.get(fingerprint) if isinstance(fingerprint, str) else None
            row = dict(stored if stored is not None else raw)
            if row.get("scope") == "run":
                continue
            row.setdefault("raised_by", run.agent_id)
            if run.model_slug and not row.get("raised_by_model"):
                row["raised_by_model"] = run.model_slug
            rows.append(row)
    return rows


def _dispatch_row_as_agent_finding(row: dict[str, Any]) -> Any | None:
    """Coerce a dispatch-run row (``Finding`` or ``AgentFinding`` shaped) to a draft."""
    from mergecraft.agents.verifier import AgentFinding
    from mergecraft.analyzers.finding import Finding, FindingValidationError

    raised_by = row.get("raised_by")
    raised_by_model = row.get("raised_by_model")
    provenance: dict[str, Any] = {
        "raised_by": raised_by if isinstance(raised_by, (str, list)) else None,
        "raised_by_model": raised_by_model if isinstance(raised_by_model, str) else None,
    }
    try:
        typed = Finding.model_validate(
            {k: v for k, v in row.items() if k not in {"raised_by", "raised_by_model"}}
        )
    except (FindingValidationError, ValueError, TypeError):  # fmt: skip
        typed = None
    if typed is not None:
        return AgentFinding(
            path=typed.path,
            body=typed.message,
            severity=typed.severity,
            line=typed.start_line,
            fingerprint=typed.fingerprint,
            **provenance,
        )
    allowed = {
        "path",
        "body",
        "severity",
        "line",
        "start_line",
        "end_line",
        "fingerprint",
        "suggestion",
    }
    try:
        return AgentFinding.model_validate(
            {k: v for k, v in row.items() if k in allowed} | provenance
        )
    except (ValueError, TypeError):  # fmt: skip
        return None


def fold_reviewer_dispatch_findings_into_submission(ctx: ToolContext) -> list[str]:
    """Merge reviewer-run findings recorded after the verdict into the verdict.

    Server-side secondary reviewers and file groups run after the primary
    reviewer recorded its terminal verdict, so their findings reached only the
    evidence packet. This folds every such finding the recorded submission
    does not already carry into it, before publication: the published review
    shows them inline, and a blocking one turns an ``approve`` into
    ``request_changes`` (strictest wins, as for findings merged at submit
    time). Withdrawn fingerprints stay out. The rows are also back-filled into
    ``agent_findings`` so the packet and the approval gate read them.

    Args:
        ctx (ToolContext): The run's tool context.

    Returns:
        list[str]: Fingerprints that were added to the submission.
    """
    from mergecraft.findings.agent_adapter import blocking_agent_findings

    tool_state = ctx.tool_state
    submission = tool_state.terminal_submission
    if submission is None or not tool_state.reviewer_dispatch_runs:
        return []
    withdrawn = withdrawn_fingerprints_for_state(tool_state, tmpdir=ctx.tmpdir)
    present: set[str] = set()
    for item in submission.findings:
        fingerprint = str(item.identity()) if hasattr(item, "identity") else ""
        present.add(fingerprint or _finding_fingerprint(item))
    added: list[Any] = []
    for row in reviewer_dispatch_finding_rows(tool_state):
        draft = _dispatch_row_as_agent_finding(row)
        if draft is None:
            continue
        fingerprint = str(draft.identity())
        if not fingerprint or fingerprint in present or fingerprint in withdrawn:
            continue
        present.add(fingerprint)
        added.append(draft.model_copy(update={"fingerprint": fingerprint}))
    if not added:
        return []
    verdict = submission.verdict
    summary = (
        f"{submission.summary.rstrip()}\n\n"
        f"Other reviewers on this run raised {len(added)} more finding(s) after this "
        "verdict was recorded; they are part of this review."
    )
    if verdict == "approve" and blocking_agent_findings(added, rule_id="agent:terminal"):
        verdict = "request_changes"
        summary += " At least one is blocking, so the verdict is `request_changes`."
    findings = [*submission.findings, *added]
    payload_hash = _canonical_payload_hash(
        _submission_dict_for_hash({"verdict": verdict, "summary": summary, "findings": findings})
    )
    tool_state.terminal_submission = TerminalSubmission(
        id=submission.id,
        verdict=verdict,
        summary=summary,
        findings=findings,
        payload_hash=payload_hash,
        submitted_at=submission.submitted_at,
        attempt_id=submission.attempt_id,
        # The fold only rewrites the verdict and findings; the binding stays the
        # commit the verdict was originally recorded for.
        reviewed_sha=submission.reviewed_sha,
    )
    _backfill_agent_findings_from_terminal_submission(tool_state, added)
    fingerprints = [str(item.fingerprint) for item in added]
    logger.info(
        "» folded {} reviewer finding(s) into the recorded verdict ({}): {}",
        len(added),
        verdict,
        ", ".join(fingerprints),
    )
    return fingerprints


def revalidate_recorded_submission(ctx: ToolContext) -> None:
    """Reject a stored verdict that current evidence has made unusable."""
    submission = ctx.tool_state.terminal_submission
    if submission is None:
        return
    validation = validate_submission(
        recorded_submission_payload(submission),
        state=validation_state_from_tool_context(ctx),
    )
    if not validation.accepted:
        msg = f"terminal submission rejected: {validation.rejection_reason}"
        raise TerminalSubmissionRejectedError(msg)


def after_terminal_submission_recorded(
    ctx: ToolContext,
    recorded: TerminalSubmission,
    *,
    replayed: bool,
) -> None:
    """Run post-record hooks for a newly persisted terminal submission.

    The enterprise audit log was removed, so no file is written; the hook stays
    for callers that already invoke it after recording a verdict.
    """
    del ctx, recorded, replayed


def adopt_review_mode_for_accepted_verdict(ctx: ToolContext, tool_name: str) -> None:
    """Record a modeless run as ``Review`` once its terminal verdict is accepted.

    Some agents submit a verdict without ever calling ``select_mode``. Every
    Review-mode gate keys on ``selected_mode``, so such a run published neither
    its verdict nor its run record, and its progress went to a separate issue
    comment (PR #1021). An accepted verdict is a Review run, whether it came
    through ``submit_review_verdict`` or ``create_pull_request_review``; an
    explicitly selected mode is never overwritten.
    """
    if ctx.tool_state.selected_mode is not None:
        return
    if not any(mode.name == "Review" for mode in ctx.modes):
        return
    ctx.tool_state.selected_mode = "Review"
    logger.warning(
        "{}: no mode was selected; recording this run as Review so "
        "the run publishes the verdict and its run record",
        tool_name,
    )


def submit_review_verdict_tool(ctx: ToolContext) -> ToolSpec:
    async def _run(params: dict[str, Any]) -> dict[str, Any]:
        await check_terminal_scope(ctx.tool_state, "submit_review_verdict")
        refuse_unread_verdict(ctx.tool_state)
        dropped = purge_malformed_agent_findings(ctx.tool_state)
        if dropped:
            logger.warning(
                "submit_review_verdict: purged {} malformed row(s) from agent_findings",
                dropped,
            )
        validated = SubmitReviewVerdictParams.model_validate(params)
        repo_root = Path(primary_repo_state(ctx.tool_state).dir)
        from mergecraft.agents.registry import load_registry
        from mergecraft.agents.verifier import AgentFinding
        from mergecraft.config.settings_snapshot import repo_settings_from_context
        from mergecraft.findings.agent_adapter import finding_to_agent_draft
        from mergecraft.policy.review import ensure_policy_evaluated, policy_summary_block
        from mergecraft.review.terminal_submission import (
            append_degradation_to_summary,
            enforce_terminal_verdict_from_finalized_findings,
            prepare_terminal_submission,
            stamped_findings_for_terminal_submission,
        )

        raw_findings = [
            item.model_dump() if hasattr(item, "model_dump") else dict(item)
            for item in validated.findings
        ]
        settings = repo_settings_from_context(ctx)
        registry = load_registry(settings=settings, repo_root=repo_root)
        stamped_findings = stamped_findings_for_terminal_submission(
            registry=registry,
            terminal_findings=raw_findings,
            dispatch_runs=list(ctx.tool_state.reviewer_dispatch_runs),
            settings=settings,
        )
        requested_verdict = validated.verdict
        merged_raw, prepared_verdict = prepare_terminal_submission(
            registry=registry,
            findings=stamped_findings,
            verdict=validated.verdict,
            errors=ctx.tool_state.reviewer_dispatch_errors or None,
        )
        summary = append_degradation_to_summary(
            validated.summary,
            ctx.tool_state.reviewer_dispatch_errors or None,
        )
        merged_findings = [
            AgentFinding.model_validate(row if isinstance(row, dict) else dict(row))
            for row in merged_raw
        ]
        validated = validated.model_copy(update={"findings": merged_findings, "summary": summary})
        # Unknown or missing trust is untrusted: only an explicit "trusted" earns it.
        trust: Literal["trusted", "untrusted"] = (
            "trusted" if ctx.tool_state.trust_tier == "trusted" else "untrusted"
        )
        normalized_findings = normalize_agent_findings_via_pipeline(
            list(validated.findings),
            rule_id="agent:terminal",
            dedupe=True,
            repo_root=repo_root,
            trust_tier=trust,
            memory_root=ctx.tool_state.operator_inputs_root,
        )
        # Policy enters as findings, through the same predicate, after the
        # pipeline: its rubric and causality steps judge agent claims, and a
        # rule trigger is not a claim. One population serves this submission,
        # ``validate_submission`` and the packet.
        policy_findings = ensure_policy_evaluated(ctx)
        # The agent's ``drop`` valve retires its own claims. It cannot retire a
        # policy row from the gate — the validation population keeps every row —
        # but a row it withdrew is not re-appended to its own payload, so the
        # verdict it asked for is graded as it asked for it. The gate then
        # refuses that verdict; nothing is recorded and nothing is published.
        withdrawn = ctx.tool_state.withdrawn_fingerprints
        appended_policy = [
            finding for finding in policy_findings if finding.fingerprint not in withdrawn
        ]
        policy_drafts = [finding_to_agent_draft(finding) for finding in appended_policy]
        verdict_inputs = [*normalized_findings, *policy_drafts]
        # Policy never relaxes a verdict: take the stricter of the two answers
        # so appending a server row cannot turn a ``request_changes`` into an
        # ``approve``. With no policy rows the two answers are identical.
        enforced_without_policy = enforce_terminal_verdict_from_finalized_findings(
            requested=requested_verdict,
            findings=normalized_findings,
        )
        enforced_verdict = enforce_terminal_verdict_from_finalized_findings(
            requested=requested_verdict,
            findings=verdict_inputs,
        )
        if enforced_without_policy == "request_changes":
            enforced_verdict = "request_changes"
        # Preserve the existing fail-closed all-reviewers-degraded path. A
        # normal finding set, including one fully removed by normalization,
        # derives its verdict exclusively from finalized typed findings.
        if not merged_raw and prepared_verdict == "request_changes":
            enforced_verdict = "request_changes"
        policy_block = policy_summary_block(appended_policy)
        submission_summary = validated.summary
        if policy_block:
            submission_summary = (
                f"{submission_summary}\n\n{policy_block}"
                if submission_summary.strip()
                else policy_block
            )
        submission_dict = {
            "verdict": enforced_verdict,
            "summary": submission_summary,
            "findings": [
                item.model_dump() if hasattr(item, "model_dump") else item
                for item in verdict_inputs
            ],
        }
        backfilled = _backfill_agent_findings_from_terminal_submission(
            ctx.tool_state,
            verdict_inputs,
            skip_fingerprints=frozenset(finding.fingerprint for finding in policy_findings),
        )
        if backfilled:
            logger.warning(
                "submit_review_verdict: back-filled {} finding(s) into agent_findings "
                "that were missing from prior draft state — these would have been "
                "invisible to load_run_findings and decide_approval (fingerprints: {})",
                len(backfilled),
                ", ".join(backfilled),
            )
        existing = ctx.tool_state.terminal_submission
        existing_id = existing.id if existing is not None else None
        recorded = record_validated_terminal_submission(
            ctx,
            submission_dict,
            findings=verdict_inputs,
        )
        replayed = existing_id is not None and recorded.id == existing_id
        adopt_review_mode_for_accepted_verdict(ctx, "submit_review_verdict")
        after_terminal_submission_recorded(ctx, recorded, replayed=replayed)
        from mergecraft.mcp.review_phase_machine import advance_review_phase

        advance_review_phase(ctx.tool_state, ReviewPhase.SUBMIT)
        return {
            "recorded": True,
            "id": recorded.id,
            "verdict": recorded.verdict,
            "replayed": replayed,
        }

    return tool(
        name="submit_review_verdict",
        description=(
            "Record the terminal review verdict for this run: approve or request_changes, "
            "a summary, and structured findings. Identical re-submissions are idempotent; "
            "conflicting payloads are rejected. This records the verdict; the run publishes "
            "it to GitHub as one review, with the findings as inline comments, after you stop."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "verdict": {
                    "type": "string",
                    "enum": ["approve", "request_changes"],
                    "description": "Structural terminal verdict for this review run.",
                },
                "summary": {
                    "type": "string",
                    "description": "Short summary of the review outcome.",
                },
                "findings": {
                    "type": "array",
                    "description": "Structured findings backing a request_changes verdict.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "line": {
                                "type": "integer",
                                "minimum": 1,
                                "description": (
                                    "Line the finding is on; for a range, its last line. "
                                    "Omit for a file-level finding."
                                ),
                            },
                            "start_line": {
                                "type": "integer",
                                "minimum": 1,
                                "description": "First line of a multi-line range.",
                            },
                            "end_line": {
                                "type": "integer",
                                "minimum": 1,
                                "description": (
                                    "Last line of a range; another spelling of line. "
                                    "Must equal line when both are sent."
                                ),
                            },
                            "severity": {
                                "type": "string",
                                "enum": list(FINDING_SEVERITIES),
                            },
                            "body": {"type": "string"},
                            "suggestion": {
                                "type": "string",
                                "description": "Replacement text for the exact cited lines.",
                            },
                            "fingerprint": {"type": "string"},
                        },
                        "required": ["path", "body", "severity"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["verdict", "summary"],
            "additionalProperties": False,
        },
        mutates=False,
        tool_class=ToolClass.TERMINAL_PROTOCOL,
        execute=execute(_run, "submit_review_verdict"),
    )


def establish_review_scope_tool(ctx: ToolContext) -> ToolSpec:
    async def _run(params: dict[str, Any]) -> dict[str, Any]:
        diff_path = str(params["diff_path"])
        head_sha = str(params["head_sha"])
        api_head = await validate_review_scope_evidence(ctx, diff_path=diff_path, head_sha=head_sha)
        # Only this route takes the diff from the caller. ``get_commit_info``
        # builds its own from the commit API, so there is nothing to authenticate
        # there — re-checking it would demand a single commit cover every file in
        # the PR, which a commit diff legitimately does not.
        pull_number = ctx.tool_state.pr_number or primary_repo_state(ctx.tool_state).issue_number
        if pull_number is None:
            raise ValueError("establish_review_scope requires a PR number on this run")
        checked = await reject_diff_that_does_not_match_the_pr(
            ctx, diff_path=diff_path, pull_number=int(pull_number)
        )
        # Bind the head this route proved. A binding is valid for one head only:
        # proving a different head after an earlier binding is refused (naming
        # both short SHAs), and the earlier binding is cleared so publication
        # fails closed as unbound rather than posting on the superseded head. A
        # matching earlier binding is a no-op, as before.
        primary = primary_repo_state(ctx.tool_state)
        earlier = primary.checkout_sha
        if earlier and earlier.lower() != api_head:
            primary.checkout_sha = None
            msg = (
                f"review scope is already bound to {earlier[:12]} but this diff proves "
                f"{api_head[:12]}; a scope binding is valid for one head only"
            )
            raise ValueError(msg)
        if not earlier:
            primary.checkout_sha = api_head
        ctx.tool_state.coverage.delivered_diffs = {diff_path: checked}
        register_review_scope(ctx.tool_state, diff_path=diff_path, provenance="local-diff")
        return {
            "diffPath": diff_path,
            "headSha": head_sha,
            "baseSha": str(params.get("base_sha") or ""),
            "provenance": "local-diff",
            "reviewPhase": ReviewPhase.ESTABLISH_SCOPE.value,
        }

    return tool(
        name="establish_review_scope",
        tool_class=ToolClass.SCOPE,
        mutates=True,
        description=(
            "Establish review scope from an on-disk unified diff that describes the "
            "PR head. Validates that diff_path exists, is non-empty, and head_sha "
            "matches the PR head from the API."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "diff_path": {"type": "string"},
                "base_sha": {"type": "string"},
                "head_sha": {"type": "string"},
            },
            "required": ["diff_path", "base_sha", "head_sha"],
            "additionalProperties": False,
        },
        execute=execute(_run, "establish_review_scope"),
    )


__all__ = [
    "REJECTION_APPROVE_CONFIRMED_BLOCKER",
    "REJECTION_APPROVE_FAILED_GATE",
    "REJECTION_CONFLICTING_SUBMISSION",
    "REJECTION_INVALID_VERDICT",
    "REJECTION_MISSING_REQUIRED_FIELDS",
    "REJECTION_REQUEST_CHANGES_NO_FINDINGS",
    "REJECTION_SCOPE_UNAVAILABLE",
    "REJECTION_UNKNOWN_FIELDS",
    "ReviewPhase",
    "SubmissionValidation",
    "SubmitReviewVerdictParams",
    "TerminalSubmissionRejectedError",
    "ValidationState",
    "VerdictDiagnostic",
    "adopt_review_mode_for_accepted_verdict",
    "after_terminal_submission_recorded",
    "build_validation_state",
    "diff_coverage_nudge_for_state",
    "establish_offline_review_scope",
    "establish_review_scope_tool",
    "record_scope_rejection_if_blocked",
    "record_terminal_rejection",
    "record_validated_terminal_submission",
    "recorded_submission_payload",
    "refuse_unread_verdict",
    "register_review_scope",
    "revalidate_recorded_submission",
    "review_depth_nudge_for_state",
    "scope_blocks_terminal",
    "span_attrs_for_verdict_diagnostic",
    "stamp_review_phase_on_active_span",
    "submit_review_verdict_tool",
    "terminal_tool_was_attempted",
    "validate_submission",
    "validation_state_from_tool_context",
    "validation_state_from_tool_state",
    "verdict_satisfies_attempt",
    "withdrawn_fingerprints_for_state",
]
