"""Server-side dispatch for multi-reviewer rosters (D15).

The orchestrator harness still exposes secondary reviewers as subagents, but
mergeCraft also runs any configured secondary reviewer bindings itself so a
primary model that never spawns ``reviewer2`` cannot skip the second provider.

The same dispatch core runs the opt-in file-group fan-out
(:func:`run_file_group_reviewers`): one read-only reviewer per bounded group of
a large diff, recorded under ``file-group/<group-id>``.
"""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from loguru import logger

from mergecraft.agents.gates import subagent_denied_tool_names
from mergecraft.agents.registry import AgentBinding, AgentRole, Registry, load_registry
from mergecraft.agents.resolution.credentials import (
    SlotBinding,
    SlotCredentialError,
    bound_credential_env_names,
    build_missing_credential_degradation,
    credential_status_for_slug,
    format_credential_gap_message,
    slot_credential,
    slot_locks_for_registry,
    slot_status,
    slot_target,
)
from mergecraft.agents.resolution.runtime import (
    agent_binary_available,
    resolve_model,
    resolve_runtime_agent,
)
from mergecraft.agents.verifier import verifier_denied_tool_names
from mergecraft.diff.sections import read_patch
from mergecraft.mcp.tool_state import (
    record_reviewer_dispatch_error,
    record_reviewer_dispatch_run,
)
from mergecraft.review.file_group_fanout import (
    FanoutSummary,
    FileGroup,
    bind_active_file_group,
    dispatch_file_groups,
    file_group_agent_id,
    file_group_row_owner,
    is_file_group_agent_id,
    plan_file_groups,
)
from mergecraft.review.roster_dispatch import reviewer_dispatch_batches
from mergecraft.review.usage_charging import charge_reviewer_usage, observed_stream_usage
from mergecraft.utils.run_bounds import BudgetExhausted, StreamCharges
from mergecraft.utils.secrets import bound_credential_env_scope

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

    from mergecraft.agents.shared import AgentResult, AgentRunContext
    from mergecraft.config.settings import RepoSettings
    from mergecraft.mcp.context import ToolContext
    from mergecraft.mcp.tool_state import RepoToolState, ToolState
    from mergecraft.utils.instructions import ResolvedInstructions

_ROSTER_SUBMIT_INSTRUCTIONS = """
You are a secondary reviewer on this run. Review the diff and record your outcome
with `record_reviewer_dispatch_run` (pass your ``agent_id`` and structured findings).
If you find no issues, you must still record your outcome with an empty findings list.
Do **not** call `submit_review_verdict` — the primary reviewer owns the terminal verdict.
""".strip()


@dataclass(frozen=True, slots=True)
class RosterExecutionSummary:
    """Outcome of server-side secondary reviewer dispatch."""

    hard_error: str | None
    dispatched_agent_ids: tuple[str, ...]
    # The named infrastructure reason a failed secondary carried, when it had
    # one (an expired Codex subscription login, for instance). It travels with
    # ``hard_error`` so the run can end as ``infra_error`` rather than as a
    # failed review.
    infra_reason: str | None = None


ROSTER_FAILURE_KEY = "roster_failure"
"""``AgentResult.metadata`` key naming a required reviewer's dispatch failure.

The roster failure travels on its own key, apart from the driver's own exit
status, so an accepted primary verdict cannot hide it: the outcome resolver
reads it whatever the primary's ``terminal_submission_received`` says.
"""

ROSTER_INFRA_REASON_KEY = "roster_infra_reason"
"""``AgentResult.metadata`` key for the infrastructure reason of a roster failure."""


class _SecondaryOutcome(NamedTuple):
    """One secondary dispatch's hard error and its infrastructure reason, if any."""

    error: str | None
    infra_reason: str | None = None


def apply_roster_failure(
    result: AgentResult,
    summary: RosterExecutionSummary | None,
) -> AgentResult:
    """Fold a roster dispatch failure into the run's result (D15).

    A secondary reviewer that died of an infrastructure fault must read as
    ``infra_error``, not as a failed review. The primary result carries no reason
    of its own — the failure happened in another binding — so the roster's named
    reason is merged onto the result the primary produced, leaving whatever
    metadata the primary already carried intact.

    The failure is also stamped under :data:`ROSTER_FAILURE_KEY` (and
    :data:`ROSTER_INFRA_REASON_KEY`), because a primary verdict that was
    accepted outranks the driver's own exit status (#1132) but must not outrank
    a required reviewer that never finished.
    """
    if summary is None or not summary.hard_error:
        return result
    from mergecraft.agents.shared import INFRA_REASON_KEY

    metadata = dict(result.metadata or {})
    metadata[ROSTER_FAILURE_KEY] = summary.hard_error
    if summary.infra_reason:
        metadata[INFRA_REASON_KEY] = summary.infra_reason
        metadata[ROSTER_INFRA_REASON_KEY] = summary.infra_reason
    return replace(result, success=False, error=summary.hard_error, metadata=metadata)


def reviewer_is_required(settings: RepoSettings, agent_id: str) -> bool:
    """Whether a failure of secondary reviewer ``agent_id`` makes the run inconclusive.

    ``review.rosterRequired: all`` (the default) requires every configured
    reviewer. ``marked`` requires only the reviewers whose ``agents:`` entry
    sets ``required: true``.

    Args:
        settings (RepoSettings): The run-scope repo settings.
        agent_id (str): The secondary reviewer's registry agent id.

    Returns:
        bool: True when the reviewer is required.

    Examples:
        >>> from mergecraft.config.settings import RepoSettings
        >>> reviewer_is_required(RepoSettings(), "reviewer2")
        True
    """
    if settings.review.roster_required == "all":
        return True
    override = settings.agents.get(agent_id)
    return bool(override is not None and override.required)


def secondary_reviewer_agent_ids(registry: object) -> tuple[str, ...]:
    """Return non-primary reviewer ``agent_id`` values that must dispatch."""
    from mergecraft.agents.registry import Registry

    if not isinstance(registry, Registry):
        msg = "registry must be a Registry instance"
        raise TypeError(msg)
    reviewers = registry.resolve_roles(AgentRole.reviewer)
    if len(reviewers) <= 1:
        return ()
    primary_id = reviewers[0].agent_id
    return tuple(binding.agent_id for binding in reviewers if binding.agent_id != primary_id)


def roster_dispatch_gaps(
    registry: object,
    tool_state: ToolState,
    *,
    settings: RepoSettings | None = None,
) -> tuple[str, ...]:
    """Reviewer ids configured but neither recorded nor marked degraded.

    Only registry reviewer bindings can be gaps: ``file-group/<group-id>`` runs
    and errors from the file-group fan-out neither satisfy nor create one. With
    ``settings``, only reviewers :func:`reviewer_is_required` names count.
    """
    required = secondary_reviewer_agent_ids(registry)
    if settings is not None:
        required = tuple(
            agent_id for agent_id in required if reviewer_is_required(settings, agent_id)
        )
    if not required:
        return ()
    recorded = {run.agent_id for run in tool_state.reviewer_dispatch_runs}
    recorded.update(tool_state.reviewer_dispatch_errors)
    return tuple(agent_id for agent_id in required if agent_id not in recorded)


def roster_dispatch_failure_message(gaps: tuple[str, ...]) -> str:
    if not gaps:
        return ""
    joined = ", ".join(gaps)
    return (
        "secondary reviewer dispatch incomplete — the following reviewer binding(s) "
        f"never reached their provider: {joined}"
    )


def _agent_findings_snapshot(tool_state: ToolState) -> tuple[str, ...]:
    rows: list[str] = []
    for row in tool_state.agent_findings:
        if isinstance(row, dict):
            fp = row.get("fingerprint")
            if isinstance(fp, str) and fp:
                rows.append(fp)
    return tuple(rows)


def _findings_since(
    before: tuple[str, ...],
    tool_state: ToolState,
) -> list[dict[str, Any]]:
    seen = set(before)
    introduced: list[dict[str, Any]] = []
    for row in tool_state.agent_findings:
        if not isinstance(row, dict):
            continue
        fp = row.get("fingerprint")
        if not isinstance(fp, str) or not fp or fp in seen:
            continue
        introduced.append(dict(row))
        seen.add(fp)
    return introduced


def _binding_already_recorded(tool_state: ToolState, agent_id: str) -> bool:
    for run in tool_state.reviewer_dispatch_runs:
        if run.agent_id == agent_id:
            return True
    return agent_id in tool_state.reviewer_dispatch_errors


def _with_evidence_entry(row: dict[str, Any], entry: str) -> None:
    evidence = row.get("evidence")
    entries = [str(item) for item in evidence] if isinstance(evidence, list) else []
    if entry not in entries:
        entries.append(entry)
    row["evidence"] = entries


def _stamp_reviewer_evidence(
    tool_state: ToolState,
    findings: list[dict[str, Any]],
    *,
    entry: str,
) -> list[dict[str, Any]]:
    """Name the recording reviewer in the evidence of every claimed row.

    The stored rows are the ones the evidence packet loads, so the entry is
    written there (``agent_findings`` and ``confirmed_findings``) as well as on
    the copies the run keeps. Idempotent: an entry already present is not
    repeated.
    """
    claimed = {row.get("fingerprint") for row in findings if row.get("fingerprint")}
    for lane in (tool_state.agent_findings, tool_state.confirmed_findings):
        for stored in lane:
            if isinstance(stored, dict) and stored.get("fingerprint") in claimed:
                _with_evidence_entry(stored, entry)
    stamped: list[dict[str, Any]] = []
    for row in findings:
        copy = dict(row)
        _with_evidence_entry(copy, entry)
        stamped.append(copy)
    return stamped


def run_budget_exhaustion(tool_context: ToolContext) -> BudgetExhausted | None:
    """Return the run's recorded budget exhaustion, or ``None`` while budget remains.

    The tracker keeps the exhaustion wherever it was tripped — a streamed step,
    a final usage charge, or an MCP tool call whose handler already answered
    the caller — so this is the one check made before opening another paid
    provider dispatch.

    Args:
        tool_context: The run's tool context.

    Returns:
        The exhaustion the run's budget tracker recorded, if any.
    """
    tracker = getattr(tool_context, "budget_tracker", None)
    exhausted = getattr(tracker, "last_exhausted", None)
    return exhausted if isinstance(exhausted, BudgetExhausted) else None


def _charge_observed_partial_usage(
    *,
    tool_context: ToolContext,
    agent_name: str,
    model: str | None,
    streamed: StreamCharges,
) -> BudgetExhausted | None:
    """List a reviewer's observed spend once when it ended before reporting usage (#1588).

    A timed-out or raising dispatch returns no ``AgentResult.usage``, yet the
    steps it streamed were already charged. Their observed split is priced,
    listed and charged like any usage row, net of the stream's own charges, so
    the run pays for it once and the token summary attributes it. A stream that
    reported nothing lists nothing.

    Returns:
        The exhaustion raised by charging the row, if it crossed a ceiling.
    """
    partial = observed_stream_usage(streamed, agent=agent_name)
    if partial is None:
        return None
    try:
        charge_reviewer_usage(
            tool_state=tool_context.tool_state,
            budget_tracker=tool_context.budget_tracker,
            usage=partial,
            model=model,
            streamed=streamed,
        )
    except BudgetExhausted as exc:
        return exc
    return None


class _AttemptOutcome(NamedTuple):
    """One attempt's outcome, its raw result, and whether it timed out."""

    outcome: _SecondaryOutcome
    result: AgentResult | None
    timed_out: bool = False


@asynccontextmanager
async def _attempt_lock(lock: asyncio.Lock | None) -> AsyncIterator[None]:
    """Take one target's lock when the run created one; otherwise run directly."""
    if lock is None:
        yield
        return
    async with lock:
        yield


def _slot_locks(tool_context: ToolContext, registry: Registry) -> dict[str, asyncio.Lock]:
    """Return this run's per-target locks, creating them only when something is bound.

    The map lives on the run's tool state so peers of one run share it and a
    run with no bound reviewer never creates a lock.
    """
    locks = tool_context.tool_state.slot_credential_locks
    if locks:
        return locks
    locks.update(slot_locks_for_registry(registry))
    return locks


async def _dispatch_reviewer(
    *,
    binding: AgentBinding,
    record_as: str,
    label: str,
    base_ctx: AgentRunContext,
    tool_context: ToolContext,
    settings: RepoSettings,
    payload: dict[str, Any],
    repo_root: Path,
    timeout_s: float | None,
    submit_instructions: str = _ROSTER_SUBMIT_INSTRUCTIONS,
    owns_finding: Callable[[dict[str, Any]], bool] | None = None,
    stamp_reviewer_evidence: bool = False,
    require_recorded_run: bool = False,
    instructions_for: Callable[[str], ResolvedInstructions | None] | None = None,
) -> _SecondaryOutcome:
    """Dispatch one reviewer, walking a bound binding's positions in order.

    An unbound binding runs exactly one attempt, as before. A bound binding
    picks the first position whose variable is set and whose agent binary is
    available, runs it with its own key, and advances to the next position
    after an eligible failure under the reviewer's one deadline.
    """
    with bound_credential_env_scope(bound_credential_env_names(settings)):
        registry = load_registry(settings=settings, repo_root=repo_root)
        if binding.credential_env:
            # Fail closed before dispatch when a bound position has no API-key
            # target; the run path never starts a provider it cannot key.
            registry.validate()
        locks = _slot_locks(tool_context, registry)
        if not binding.credential_env:
            attempt = await _dispatch_attempt(
                binding=binding,
                record_as=record_as,
                label=label,
                base_ctx=base_ctx,
                tool_context=tool_context,
                settings=settings,
                payload=payload,
                repo_root=repo_root,
                timeout_s=timeout_s,
                submit_instructions=submit_instructions,
                owns_finding=owns_finding,
                stamp_reviewer_evidence=stamp_reviewer_evidence,
                require_recorded_run=require_recorded_run,
                instructions_for=instructions_for,
                locks=locks,
            )
            return attempt.outcome
        return await _dispatch_bound_reviewer(
            binding=binding,
            record_as=record_as,
            label=label,
            base_ctx=base_ctx,
            tool_context=tool_context,
            settings=settings,
            payload=payload,
            repo_root=repo_root,
            timeout_s=timeout_s,
            submit_instructions=submit_instructions,
            owns_finding=owns_finding,
            stamp_reviewer_evidence=stamp_reviewer_evidence,
            require_recorded_run=require_recorded_run,
            instructions_for=instructions_for,
            registry=registry,
            locks=locks,
        )


async def _dispatch_bound_reviewer(
    *,
    binding: AgentBinding,
    record_as: str,
    label: str,
    base_ctx: AgentRunContext,
    tool_context: ToolContext,
    settings: RepoSettings,
    payload: dict[str, Any],
    repo_root: Path,
    timeout_s: float | None,
    submit_instructions: str,
    owns_finding: Callable[[dict[str, Any]], bool] | None,
    stamp_reviewer_evidence: bool,
    require_recorded_run: bool,
    instructions_for: Callable[[str], ResolvedInstructions | None] | None,
    registry: Registry,
    locks: dict[str, asyncio.Lock],
) -> _SecondaryOutcome:
    """Run a bound reviewer's positions under one deadline, keyed by position index."""
    from mergecraft.agents.resolution.chain import may_advance_chain

    clock = asyncio.get_running_loop().time
    deadline = clock() + timeout_s if timeout_s is not None and timeout_s > 0 else None
    skipped: list[tuple[int, str, str]] = []
    last_outcome = _SecondaryOutcome(None)
    attempted = False
    chain = binding.model_chain
    sources = binding.credential_env
    for position, (slug, source) in enumerate(zip(chain, sources, strict=True)):
        slot = SlotBinding(slug=slug, source=source, agent_id=record_as)
        if not slot_status(slot, settings).available:
            skipped.append((position, source, "variable is unset"))
            logger.warning(
                "» bound reviewer {} slot p{} skipped: variable {} is unset",
                record_as,
                position,
                source,
            )
            continue
        if not agent_binary_available(slug):
            skipped.append((position, source, "agent binary is unavailable"))
            logger.warning(
                "» bound reviewer {} slot p{} skipped: agent binary for {} is unavailable",
                record_as,
                position,
                slug,
            )
            continue
        remaining = None
        if deadline is not None:
            remaining = deadline - clock()
            if remaining <= 0:
                reason = f"{label} {record_as!r} timed out after {timeout_s:.1f}s"
                return _abnormal_outcome(
                    tool_context,
                    record_as=record_as,
                    reason=reason,
                    agent_name=label,
                    model=slug,
                    streamed=None,
                )
        before_findings = _agent_findings_snapshot(tool_context.tool_state)
        attempted = True
        attempt = await _dispatch_attempt(
            binding=binding,
            record_as=record_as,
            label=label,
            base_ctx=base_ctx,
            tool_context=tool_context,
            settings=settings,
            payload=payload,
            repo_root=repo_root,
            timeout_s=remaining,
            submit_instructions=submit_instructions,
            owns_finding=owns_finding,
            stamp_reviewer_evidence=stamp_reviewer_evidence,
            require_recorded_run=require_recorded_run,
            instructions_for=instructions_for,
            attempt_slug=slug,
            record_failure=False,
            locks=locks,
            slot=slot,
        )
        last_outcome = attempt.outcome
        if attempt.outcome.error is None:
            return attempt.outcome
        if attempt.timed_out:
            break
        if position >= len(chain) - 1:
            break
        if _binding_already_recorded(tool_context.tool_state, record_as):
            break
        if _findings_since(before_findings, tool_context.tool_state):
            break
        if run_budget_exhaustion(tool_context) is not None:
            break
        if attempt.result is None or not may_advance_chain(attempt.result):
            break

    if not attempted and skipped:
        position, source, _why = skipped[0]
        slot = SlotBinding(slug=chain[position], source=source)
        reason = build_missing_credential_degradation(
            agent_id=record_as,
            slot=f"p{position}",
            slug=chain[position],
            wired=True,
            settings=settings,
            cwd=repo_root,
            status=slot_status(slot, settings),
        )
        record_reviewer_dispatch_error(tool_context.tool_state, agent_id=record_as, reason=reason)
        return _SecondaryOutcome(reason)

    final_reason = last_outcome.error
    if final_reason is not None and skipped:
        detail = ", ".join(f"p{index} ({source}: {why})" for index, source, why in skipped)
        final_reason = f"{final_reason}; skipped bound position(s): {detail}"
    if final_reason is not None:
        if record_as not in final_reason:
            final_reason = f"{label} {record_as!r}: {final_reason}"
        record_reviewer_dispatch_error(
            tool_context.tool_state, agent_id=record_as, reason=final_reason
        )
        return _SecondaryOutcome(final_reason, last_outcome.infra_reason)
    return last_outcome


async def _dispatch_attempt(
    *,
    binding: AgentBinding,
    record_as: str,
    label: str,
    base_ctx: AgentRunContext,
    tool_context: ToolContext,
    settings: RepoSettings,
    payload: dict[str, Any],
    repo_root: Path,
    timeout_s: float | None,
    submit_instructions: str = _ROSTER_SUBMIT_INSTRUCTIONS,
    owns_finding: Callable[[dict[str, Any]], bool] | None = None,
    stamp_reviewer_evidence: bool = False,
    require_recorded_run: bool = False,
    instructions_for: Callable[[str], ResolvedInstructions | None] | None = None,
    attempt_slug: str | None = None,
    record_failure: bool = True,
    locks: dict[str, asyncio.Lock] | None = None,
    slot: SlotBinding | None = None,
) -> _AttemptOutcome:
    """Run one reviewer attempt server-side and record its outcome under ``record_as``.

    The shared core of the secondary roster and the file-group fan-out: resolve
    the binding's model, check its credential, render the reviewer instructions
    plus ``submit_instructions`` (the roster submit block by default), run
    the agent under ``timeout_s``, then record either the new findings
    (``record_reviewer_dispatch_run``) or the reason it produced none
    (``record_reviewer_dispatch_error``). A timeout or any other exception the
    agent runtime raises is recorded as this dispatch's error, never raised.

    Args:
        binding: The registry binding whose model reviews.
        record_as: The agent id the outcome is recorded under.
        label: Human name used in the timeout reason (``secondary reviewer``).
        base_ctx: The primary run context the dispatch is derived from.
        tool_context: The run's tool context; its ``agent_id`` is restored.
        settings: The run-scope repo settings.
        payload: The resolved run payload used to render instructions.
        repo_root: The checkout root.
        timeout_s: Seconds the agent may run; ``None`` or ``<= 0`` means no cap.
        submit_instructions: The block appended to the reviewer instructions.
        owns_finding: When given, only new finding rows it accepts are
            attributed to this dispatch's run.
        stamp_reviewer_evidence: Append ``reviewer: <record_as> (<model>)`` to
            the evidence of every row the run claims, in the run's findings and
            in the stored rows the evidence packet reads.
        require_recorded_run: Require an explicit outcome for every secondary
            reviewer: their shared finding snapshots cannot establish ownership,
            so a silent reviewer is never assumed to have reviewed.
        instructions_for: When given, maps the reviewer's harness name to the
            instructions resolved at run start; they are used instead of
            rendering new ones from ``repo_root``. A harness it has no entry
            for is recorded as this dispatch's error.

    Returns:
        The dispatch's hard error and infrastructure reason, both ``None`` on success.

    Raises:
        BudgetExhausted: The dispatch's usage crossed the run's budget ceiling. A
            dispatch error naming the budget is recorded first, so the reviewer is
            never silently reported as merely failed. A dispatch that timed out
            or raised keeps its own reason and is charged its observed partial
            usage; when that charge crosses the ceiling it raises too.
    """
    from mergecraft.agents.registry import resolve_agent_model as _resolve
    from mergecraft.modes import compute_modes
    from mergecraft.utils.instructions import resolve_instructions

    tool_state = tool_context.tool_state
    if attempt_slug is not None:
        slug = attempt_slug
    else:
        try:
            resolved = _resolve(binding, settings=settings)
        except RuntimeError as exc:
            if record_failure:
                record_reviewer_dispatch_error(tool_state, agent_id=record_as, reason=str(exc))
            return _AttemptOutcome(_SecondaryOutcome(str(exc)), None)

        slug = resolved.dispatched_model
    status = (
        slot_status(slot, settings)
        if slot is not None
        else credential_status_for_slug(
            slug,
            settings=settings,
            cwd=repo_root,
            wired=True,
        )
    )
    if not status.available:
        reason = format_credential_gap_message(slug=slug, status=status, wired=True)
        if record_failure:
            record_reviewer_dispatch_error(tool_state, agent_id=record_as, reason=reason)
        return _AttemptOutcome(_SecondaryOutcome(reason), None)

    attempt_model = resolve_model(slug=slug, respect_env_override=False)
    attempt_agent = resolve_runtime_agent(model=attempt_model, settings=settings)
    attempt_modes = compute_modes(
        attempt_agent.name,
        inline_budget=settings.analyzers.inline_budget,
    )
    from mergecraft.config.settings import RepoInfo

    if instructions_for is not None:
        run_start = instructions_for(attempt_agent.name)
        if run_start is None:
            reason = (
                f"{label} {record_as!r}: no instructions were resolved at run start for "
                f"harness {attempt_agent.name!r}"
            )
            if record_failure:
                record_reviewer_dispatch_error(tool_state, agent_id=record_as, reason=reason)
            return _AttemptOutcome(_SecondaryOutcome(reason), None)
        instructions = run_start
    else:
        instructions = resolve_instructions(
            payload=payload,
            repo=RepoInfo(owner=tool_context.repo.owner, name=tool_context.repo.name),
            modes=attempt_modes,
            agent_id=binding.agent_id,
            learnings_file_path=tool_state.learnings_file_path,
            learnings_headings=settings.learnings_headings,
            setup_hook_failure=tool_state.setup_hook_failure or "",
            setup_script_skip_reason=tool_state.setup_script_skip_reason or "",
            xrepo_brief=settings.xrepo_brief,
            xrepo_learnings_file_path=tool_state.xrepo_learnings_file_path,
            xrepo_learnings_headings=settings.xrepo_learnings_headings,
            repo_root=repo_root,
            local_review_cwd=Path(repo_root) if tool_context.local_review else None,
            trust_tier=str(tool_state.trust_tier or "untrusted"),
            review_mcp_names=list(tool_state.review_mcp_names),
            untrusted_paths=tool_state.pr_untrusted_instruction_paths,
        )
    tail = submit_instructions.strip()
    system = (instructions.system or "").strip()
    instructions = replace(
        instructions,
        system=f"{system}\n\n{tail}" if system else tail,
    )
    previous_agent_id = tool_context.agent_id
    tool_context.agent_id = attempt_agent.name
    try:
        denied = subagent_denied_tool_names(tool_context, None)
        verifier_denied = verifier_denied_tool_names(tool_context, None)
    finally:
        tool_context.agent_id = previous_agent_id
    run_ctx = replace(
        base_ctx,
        resolved_model=attempt_model,
        instructions=instructions,
        subagent_denied_tools=denied,
        verifier_denied_tools=verifier_denied,
        # Peers run concurrently on one tracker, so each counts its own stream.
        stream_charges=StreamCharges(),
    )
    before_findings = _agent_findings_snapshot(tool_state)
    logger.info(
        "» server roster dispatch agent={} model={}",
        record_as,
        slug,
    )

    async def _invoke() -> AgentResult:
        from mergecraft.tracing import get_tracer_from_settings
        from mergecraft.tracing.signals import agent_run_span

        with agent_run_span(
            get_tracer_from_settings(settings),
            agent_id=record_as,
            role="reviewer",
            executed_model=attempt_model,
        ):
            return await attempt_agent.run(run_ctx)

    try:
        target = slot_target(slug, settings)
    except SlotCredentialError:
        target = None
    lock = (locks or {}).get(target) if target is not None else None

    async def _invoke_under_slot() -> AgentResult:
        if slot is None:
            return await _invoke()
        with slot_credential(slot, settings):
            tool_state.reviewer_running_models[record_as] = slug
            try:
                return await _invoke()
            finally:
                tool_state.reviewer_running_models.pop(record_as, None)

    token = tool_context.reviewer_sessions.issue() if base_ctx.mcp_auth_token else ""
    run_ctx.mcp_auth_token = token
    lock_started = asyncio.get_running_loop().time() if lock is not None else None
    try:
        async with _attempt_lock(lock):
            if timeout_s is not None and timeout_s > 0:
                # Only a shared target lock adds wait time to this attempt's
                # deadline: a reviewer queued behind another bound attempt must
                # not get the full budget again once it finally holds the lock.
                # An unbound dispatch has no lock and keeps the exact budget.
                remaining = timeout_s
                if lock_started is not None:
                    remaining = timeout_s - (asyncio.get_running_loop().time() - lock_started)
                    if remaining <= 0:
                        raise TimeoutError
                result = await asyncio.wait_for(_invoke_under_slot(), timeout=remaining)
            else:
                result = await _invoke_under_slot()
    except TimeoutError:
        reason = f"{label} {record_as!r} timed out after {timeout_s:.1f}s"
        tool_state.agent_diagnostic = {"diagnostic": reason, "wall_clock_timeout": True}
        outcome = _abnormal_outcome(
            tool_context,
            record_as=record_as,
            reason=reason,
            agent_name=attempt_agent.name,
            model=attempt_model,
            streamed=run_ctx.stream_charges,
            record=record_failure,
        )
        return _AttemptOutcome(outcome, None, True)
    except Exception as exc:  # any runtime failure is this reviewer's outcome, not the run's
        reason = f"{label} {record_as!r} failed: {type(exc).__name__}: {exc}"
        outcome = _abnormal_outcome(
            tool_context,
            record_as=record_as,
            reason=reason,
            agent_name=attempt_agent.name,
            model=attempt_model,
            streamed=run_ctx.stream_charges,
            record=record_failure,
        )
        return _AttemptOutcome(outcome, None)
    finally:
        if token:
            tool_context.reviewer_sessions.revoke(token)

    # Every dispatched reviewer's usage is priced, listed and charged before its
    # result is judged, so a reviewer that failed after spending is still
    # accounted for. An overrun is not this reviewer's failure: record the reason
    # naming the budget, then let ``BudgetExhausted`` reach the run.
    try:
        charge_reviewer_usage(
            tool_state=tool_state,
            budget_tracker=tool_context.budget_tracker,
            usage=result.usage,
            model=attempt_model,
            streamed=run_ctx.stream_charges,
        )
    except BudgetExhausted as exc:
        record_reviewer_dispatch_error(
            tool_state,
            agent_id=record_as,
            reason=f"{label} {record_as!r} exceeded the run budget: {exc}",
        )
        raise

    if not result.success:
        from mergecraft.agents.shared import INFRA_REASON_KEY

        reason = result.error or f"{label} agent failed"
        infra_reason = (result.metadata or {}).get(INFRA_REASON_KEY)
        if record_failure:
            record_reviewer_dispatch_error(tool_state, agent_id=record_as, reason=reason)
        return _AttemptOutcome(
            _SecondaryOutcome(
                reason,
                infra_reason if isinstance(infra_reason, str) and infra_reason else None,
            ),
            result,
        )

    if recorded_error := tool_state.reviewer_dispatch_errors.get(record_as):
        return _AttemptOutcome(_SecondaryOutcome(recorded_error), result)
    if not _binding_already_recorded(tool_state, record_as):
        if require_recorded_run:
            reason = f"{label} {record_as!r} finished without recording its outcome"
            record_reviewer_dispatch_error(tool_state, agent_id=record_as, reason=reason)
            return _AttemptOutcome(_SecondaryOutcome(reason), result)
        findings = _findings_since(before_findings, tool_state)
        if owns_finding is not None:
            findings = [row for row in findings if owns_finding(row)]
        if stamp_reviewer_evidence:
            findings = _stamp_reviewer_evidence(
                tool_state, findings, entry=f"reviewer: {record_as} ({slug})"
            )
        record_reviewer_dispatch_run(
            tool_state,
            agent_id=record_as,
            findings=findings,
            model_slug=slug,
        )
    return _AttemptOutcome(_SecondaryOutcome(None), result)


def _abnormal_outcome(
    tool_context: ToolContext,
    *,
    record_as: str,
    reason: str,
    agent_name: str,
    model: str | None,
    streamed: StreamCharges | None,
    record: bool = True,
) -> _SecondaryOutcome:
    """Record a timed-out or raising dispatch: its observed usage, then its reason.

    The reason is what the reviewer's outcome names even when charging its
    partial usage crossed the run's budget; that exhaustion is then raised so
    it reaches the run, as for a dispatch that finished over budget.
    """
    exhausted = (
        _charge_observed_partial_usage(
            tool_context=tool_context, agent_name=agent_name, model=model, streamed=streamed
        )
        if streamed is not None
        else None
    )
    if record:
        record_reviewer_dispatch_error(tool_context.tool_state, agent_id=record_as, reason=reason)
    if exhausted is not None:
        raise exhausted
    return _SecondaryOutcome(reason)


async def _run_one_secondary_reviewer(
    *,
    binding: AgentBinding,
    base_ctx: AgentRunContext,
    tool_context: ToolContext,
    settings: RepoSettings,
    payload: dict[str, Any],
    repo_root: Path,
    timeout_s: float | None,
    require_recorded_run: bool = False,
    instructions_for: Callable[[str], ResolvedInstructions | None] | None = None,
) -> _SecondaryOutcome:
    """Dispatch one secondary reviewer; return its hard error, if any."""
    return await _dispatch_reviewer(
        binding=binding,
        record_as=binding.agent_id,
        label="secondary reviewer",
        base_ctx=base_ctx,
        tool_context=tool_context,
        settings=settings,
        payload=payload,
        repo_root=repo_root,
        timeout_s=timeout_s,
        submit_instructions=(
            f"{_ROSTER_SUBMIT_INSTRUCTIONS}\nYour reviewer agent_id is `{binding.agent_id}`."
        ),
        require_recorded_run=require_recorded_run,
        instructions_for=instructions_for,
    )


def _record_budget_skips(
    tool_context: ToolContext,
    batch: tuple[str, ...],
    *,
    primary_id: str,
    exhausted: BudgetExhausted,
    settings: RepoSettings,
) -> list[str]:
    """Record every pending reviewer of ``batch`` as not dispatched for want of budget.

    Returns:
        The reasons of the required reviewers among them.
    """
    required: list[str] = []
    for agent_id in batch:
        if agent_id == primary_id or _binding_already_recorded(tool_context.tool_state, agent_id):
            continue
        reason = (
            f"secondary reviewer {agent_id!r} was not dispatched: "
            f"the run budget is exhausted ({exhausted})"
        )
        record_reviewer_dispatch_error(tool_context.tool_state, agent_id=agent_id, reason=reason)
        if reviewer_is_required(settings, agent_id):
            required.append(reason)
    return required


_SECONDARY_TIMEOUT_CEILING_S = 900.0


def secondary_reviewer_timeout_s(
    binding: AgentBinding,
    *,
    per_reviewer_timeout_s: float | None = None,
) -> float:
    """Return the deadline one secondary reviewer runs under.

    Each secondary has its own budget — its binding's ``timeoutS``, at most
    900 s, optionally capped by the caller's ``per_reviewer_timeout_s`` — and
    never the remainder of the primary's deadline: a primary that used its
    whole deadline must not leave the second provider a one-second run.

    Args:
        binding (AgentBinding): The secondary reviewer's registry binding.
        per_reviewer_timeout_s (float | None, optional): An explicit caller cap.
            Defaults to None.

    Returns:
        float: Seconds the reviewer may run.

    Examples:
        >>> from mergecraft.agents.registry import AgentBinding, AgentRole
        >>> binding = AgentBinding(agent_id="reviewer2", role=AgentRole.reviewer,
        ...     model_chain=("m",), prompt_id="p", prompt_version="1",
        ...     tool_classes=frozenset(), budget=1, timeout_s=1200)
        >>> secondary_reviewer_timeout_s(binding)
        900.0
    """
    timeout = min(float(binding.timeout_s), _SECONDARY_TIMEOUT_CEILING_S)
    if per_reviewer_timeout_s is not None:
        timeout = min(timeout, per_reviewer_timeout_s)
    return timeout


async def run_pending_roster_reviewers(
    *,
    tool_context: ToolContext,
    base_run_ctx: AgentRunContext,
    settings: RepoSettings,
    payload: dict[str, Any],
    repo_root: Path | None = None,
    per_reviewer_timeout_s: float | None = None,
    instructions_for: Callable[[str], ResolvedInstructions | None] | None = None,
) -> RosterExecutionSummary:
    """Dispatch every secondary reviewer that has not yet recorded an outcome.

    Each reviewer runs under :func:`secondary_reviewer_timeout_s`. A required
    reviewer (:func:`reviewer_is_required`) that fails or times out is the
    summary's ``hard_error``; other reviewers still run. Peers within a dispatch
    level run concurrently, and the next level waits for every peer to finish
    or fail. Optional failures remain degradation notes. Concurrent reviewers
    must explicitly record their outcomes so shared findings are never claimed
    by the wrong reviewer.

    ``instructions_for`` maps a harness name to the instructions resolved at run
    start. When it is given, every reviewer uses those instead of rendering new
    ones from ``repo_root``, which may hold the reviewed head by now.

    Once the run's budget is exhausted, no further dispatch level starts:
    each reviewer left is recorded as not dispatched, naming the budget, and a
    required one is part of ``hard_error``.

    Raises:
        BudgetExhausted: A reviewer's own usage exhausted the run's budget.
    """
    from mergecraft.config.settings_snapshot import repo_settings_from_context

    root = repo_root or Path(primary_repo_state_dir(tool_context.tool_state))
    effective_settings = repo_settings_from_context(tool_context)
    registry = load_registry(settings=effective_settings, repo_root=root)
    batches = reviewer_dispatch_batches(registry)
    if not batches:
        return RosterExecutionSummary(hard_error=None, dispatched_agent_ids=())

    reviewers = registry.resolve_roles(AgentRole.reviewer)
    if len(reviewers) <= 1:
        return RosterExecutionSummary(hard_error=None, dispatched_agent_ids=())

    primary_id = reviewers[0].agent_id
    dispatched: list[str] = []
    hard_error: str | None = None
    infra_reason: str | None = None

    errors: list[str] = []
    for batch in batches:
        if (exhausted := run_budget_exhaustion(tool_context)) is not None:
            # The run's budget is spent: no further provider dispatch opens (#1584).
            # The tracker keeps the exhaustion, so the run still resolves to the
            # budget outcome; each reviewer left is recorded as never dispatched.
            errors.extend(
                _record_budget_skips(
                    tool_context,
                    batch,
                    primary_id=primary_id,
                    exhausted=exhausted,
                    settings=effective_settings,
                )
            )
            continue
        pending: list[AgentBinding] = []
        for agent_id in batch:
            if agent_id == primary_id:
                continue
            try:
                binding = registry.resolve_agent_ref(agent_id)
            except KeyError:
                reason = f"no registry binding for secondary reviewer {agent_id!r}"
                record_reviewer_dispatch_error(
                    tool_context.tool_state, agent_id=agent_id, reason=reason
                )
                if reviewer_is_required(effective_settings, agent_id):
                    errors.append(reason)
                continue
            if not _binding_already_recorded(tool_context.tool_state, binding.agent_id):
                pending.append(binding)

        # gather preserves registry order and lets every peer finish, including
        # when model/credential/instruction preparation raises before invocation.
        # Cancelling this parent still cancels and awaits all its children.
        outcomes = await asyncio.gather(
            *(
                _run_one_secondary_reviewer(
                    binding=binding,
                    base_ctx=base_run_ctx,
                    tool_context=tool_context,
                    settings=effective_settings,
                    payload=payload,
                    repo_root=root,
                    timeout_s=secondary_reviewer_timeout_s(
                        binding, per_reviewer_timeout_s=per_reviewer_timeout_s
                    ),
                    require_recorded_run=True,
                    instructions_for=instructions_for,
                )
                for binding in pending
            ),
            return_exceptions=True,
        )
        for binding, outcome in zip(pending, outcomes, strict=True):
            if isinstance(outcome, BudgetExhausted):
                # An overrun is the run's, never a degraded reviewer; the dispatch
                # already recorded why. Re-raise it past this gather so it reaches
                # the run instead of being recorded as this reviewer's failure.
                raise outcome
            if isinstance(outcome, BaseException):
                reason = (
                    f"secondary reviewer {binding.agent_id!r} failed: "
                    f"{type(outcome).__name__}: {outcome}"
                )
                record_reviewer_dispatch_error(
                    tool_context.tool_state, agent_id=binding.agent_id, reason=reason
                )
                outcome = _SecondaryOutcome(reason)
            if outcome.error:
                if reviewer_is_required(effective_settings, binding.agent_id):
                    errors.append(outcome.error)
                    infra_reason = infra_reason or outcome.infra_reason
                else:
                    logger.warning(
                        "» secondary reviewer {} is not required; recorded as degraded: {}",
                        binding.agent_id,
                        outcome.error,
                    )
            else:
                dispatched.append(binding.agent_id)

    hard_error = "; ".join(errors) or None
    gaps = roster_dispatch_gaps(registry, tool_context.tool_state, settings=effective_settings)
    if gaps and hard_error is None:
        hard_error = roster_dispatch_failure_message(gaps)
    return RosterExecutionSummary(
        hard_error=hard_error,
        dispatched_agent_ids=tuple(dispatched),
        infra_reason=infra_reason,
    )


def record_budget_skipped_reviewers(
    tool_context: ToolContext,
    *,
    exhausted: BudgetExhausted,
    repo_root: Path | None = None,
) -> RosterExecutionSummary:
    """Record every secondary reviewer not yet recorded as not dispatched; dispatch nothing.

    The skip-only half of :func:`run_pending_roster_reviewers`, for a caller that
    already knows the run's budget is spent: every dispatch level is walked and
    each reviewer without a recorded run or error is marked as never dispatched,
    naming the budget, the same way the roster marks the levels it skips itself.
    No reviewer is resolved or invoked, whatever the budget tracker holds.

    Args:
        tool_context: The run's tool context.
        exhausted: The exhaustion that stopped dispatch.
        repo_root: The checkout root; defaults to the primary checkout.

    Returns:
        A summary whose ``hard_error`` names the required reviewers left
        undispatched, and that dispatched no one.
    """
    from mergecraft.config.settings_snapshot import repo_settings_from_context

    root = repo_root or Path(primary_repo_state_dir(tool_context.tool_state))
    effective_settings = repo_settings_from_context(tool_context)
    registry = load_registry(settings=effective_settings, repo_root=root)
    reviewers = registry.resolve_roles(AgentRole.reviewer)
    if len(reviewers) <= 1:
        return RosterExecutionSummary(hard_error=None, dispatched_agent_ids=())
    primary_id = reviewers[0].agent_id
    errors: list[str] = []
    for batch in reviewer_dispatch_batches(registry):
        errors.extend(
            _record_budget_skips(
                tool_context,
                batch,
                primary_id=primary_id,
                exhausted=exhausted,
                settings=effective_settings,
            )
        )
    return RosterExecutionSummary(hard_error="; ".join(errors) or None, dispatched_agent_ids=())


class _FileGroupDispatchError(RuntimeError):
    """A file group produced no findings; its reason is already recorded."""


def _file_group_instructions(group: FileGroup, *, agent_id: str, diff_path: str) -> str:
    """Render the submit block of a file-group reviewer.

    It replaces the roster submit block: a group is not a roster reviewer, it
    records findings like any reviewer and mergeCraft records the group's
    outcome when it finishes. It names no recording or verdict tool.
    """
    paths = "\n".join(f"- `{path}`" for path in group.paths)
    return (
        f"## File group `{agent_id}`\n\n"
        "You are a read-only file-group reviewer on this run. The diff is split into "
        "bounded file groups and you review one of them: read the shared diff at "
        f"`{diff_path}` and review **only** the files listed below; other reviewers "
        "cover every other file. Record each finding for these files the way any "
        "reviewer does. mergeCraft records this group's outcome itself when you "
        "finish, and the primary reviewer owns the verdict.\n\n"
        f"Files in this group ({len(group.paths)}):\n{paths}"
    )


def _file_group_health_row(agent_id: str, reason: str) -> dict[str, Any]:
    """Return the run-scoped ``Minor`` row recording one failed file group.

    The row is ``Finding``-shaped so the packet loader validates it, and
    ``scope="run"`` keeps it on the run-health partition: it can tell a human
    that part of the diff went unreviewed by its group, never block a merge.
    """
    from mergecraft.analyzers.finding import make_finding

    finding = make_finding(
        tool="review",
        rule_id="file-group-dispatch-failed",
        category="Stability & Availability",
        severity="Minor",
        confidence="certain",
        message=f"file-group reviewer {agent_id} produced no findings: {reason}",
        path="",
        start_line=1,
        end_line=1,
        source="trajectory",
        scope="run",
        evidence=[f"agent_id={agent_id}"],
        remediation=(
            "The files in this group were still in the primary reviewer's scope; "
            "re-run the review, or check the group's provider and credential."
        ),
        introduced_by_pr="false",
    )
    return finding.model_dump(mode="json")


def _file_group_timeout_s(
    *,
    per_group_timeout_s: int,
    binding_timeout_s: int,
    budget_left_s: float | None,
) -> float:
    """Return the cap one group runs under; no bound can turn the cap off.

    The cap is the smallest of ``perGroupTimeoutS`` (always at least 1), the
    binding's ``timeoutS`` when it is positive, and what is left of the
    fan-out's budget. An exhausted budget returns zero; callers must skip
    dispatch rather than pass zero to the dispatcher's uncapped-timeout path.
    """
    bounds = [float(max(1, per_group_timeout_s))]
    if binding_timeout_s > 0:
        bounds.append(float(binding_timeout_s))
    if budget_left_s is not None:
        bounds.append(max(0.0, budget_left_s))
    return min(bounds)


def _fanout_budget_s(
    remaining_timeout_s: Callable[[], float | None] | None,
    *,
    share: float,
) -> float | None:
    """Return the fan-out's whole budget: ``share`` of the run budget left now.

    Measured once, when the fan-out starts, without a minimum duration; the
    secondary roster keeps the rest. ``None`` when the run has no budget.
    """
    if remaining_timeout_s is None:
        return None
    remaining = remaining_timeout_s()
    if remaining is None:
        return None
    return share * max(0.0, remaining)


def _fanout_diff_path(repo_state: RepoToolState, *, selected_mode: str | None) -> str | None:
    """Return the selected mode's diff, without widening an incremental review."""
    if selected_mode == "IncrementalReview":
        return repo_state.incremental_diff_path
    return repo_state.diff_path


def _claimed_by_file_group_runs(tool_state: ToolState) -> set[str]:
    """Fingerprints already claimed by a recorded file-group run."""
    claimed: set[str] = set()
    for run in tool_state.reviewer_dispatch_runs:
        if not is_file_group_agent_id(run.agent_id):
            continue
        for row in run.findings:
            fingerprint = row.get("fingerprint") if isinstance(row, dict) else None
            if isinstance(fingerprint, str) and fingerprint:
                claimed.add(fingerprint)
    return claimed


def _file_group_binding(
    registry: Registry,
    binding_ref: str | None,
) -> tuple[AgentBinding | None, str]:
    """Resolve the binding every group runs under, or the reason there is none."""
    if binding_ref:
        try:
            return registry.resolve_agent_ref(binding_ref), ""
        except KeyError:
            return None, (
                f"no registry binding {binding_ref!r} for the file-group fan-out "
                "(review.fileGroupFanout.binding)"
            )
    reviewers = registry.resolve_roles(AgentRole.reviewer)
    if not reviewers:
        return None, "no reviewer binding is configured for the file-group fan-out"
    return reviewers[0], ""


async def run_file_group_reviewers(
    *,
    tool_context: ToolContext,
    base_run_ctx: AgentRunContext,
    settings: RepoSettings,
    payload: dict[str, Any],
    repo_root: Path,
    remaining_timeout_s: Callable[[], float | None] | None = None,
    instructions_for: Callable[[str], ResolvedInstructions | None] | None = None,
) -> FanoutSummary:
    """Dispatch one read-only reviewer per file group of a large diff.

    Off unless ``review.fileGroupFanout.enabled``. The plan is built from the
    primary checkout's incremental diff in ``IncrementalReview`` mode, else
    its materialised PR diff; with no diff path, an unreadable or
    empty diff, or a diff below both size thresholds, nothing is dispatched and
    the summary is empty. The whole fan-out may spend ``budgetShare`` of the run
    budget left when it starts, without a minimum duration. Once that slice is
    exhausted, remaining groups are recorded as failures without dispatch, so
    the secondary roster keeps the rest. Each group runs through the same
    dispatch core as a secondary reviewer, under the agent id
    ``file-group/<group-id>``, with its own paths,
    the shared diff path and a file-group submit block (never the roster block)
    in the prompt. While a group runs, the roster recording tools refuse it.

    A successful group's run is recorded with ``record_reviewer_dispatch_run``
    and claims the rows that group raised: the group a finding tool recorded the
    row under (a per-task binding in process, or the only group in flight), or,
    for a row recorded without one, recording order. Every claimed row's
    evidence gains ``reviewer: file-group/<group-id> (<model>)``, which is what
    the evidence packet shows — the fan-out runs after the primary's submit, so
    the terminal ``raised_by`` stamp never sees a group. A failed group (missing
    binding or credential, timeout, failed result, raised exception) records a
    dispatch error plus one run-scoped ``Minor`` row in ``agent_findings``, and
    is never a hard error.

    The run's budget is shared by every group (#1583). Once it is exhausted —
    by a group's usage, or anywhere else the tracker records it — no queued
    group starts; groups already in flight finish and are charged. A group
    that never started is recorded as not dispatched, with no run-health row,
    and the exhaustion is raised to the run.

    Args:
        tool_context: The run's tool context; ``agent_id`` is restored after.
        base_run_ctx: The primary run context each group dispatch derives from.
        settings: The caller's settings; the run-scope snapshot read from
            ``tool_context`` is authoritative, as for the secondary roster.
        payload: The resolved run payload used to render instructions.
        repo_root: The checkout root.
        remaining_timeout_s: Optional callable returning the run budget left.
        instructions_for: Optional map from harness name to the instructions
            resolved at run start (see :func:`run_pending_roster_reviewers`).

    Returns:
        The fan-out summary; ``failures`` rows carry the bare group id.

    Raises:
        BudgetExhausted: The run's budget was exhausted before or during the
            fan-out.
    """
    from mergecraft.config.settings_snapshot import repo_settings_from_context
    from mergecraft.mcp.tool_state import primary_repo_state

    effective_settings = repo_settings_from_context(tool_context)
    fanout = effective_settings.review.file_group_fanout
    if not fanout.enabled:
        return FanoutSummary()
    tool_state = tool_context.tool_state
    # An incremental review fans out over what changed since the last review,
    # never the whole pull request; an empty incremental diff plans no groups.
    diff_path = _fanout_diff_path(
        primary_repo_state(tool_state), selected_mode=tool_state.selected_mode
    )
    if not diff_path:
        return FanoutSummary()
    try:
        diff_text = await asyncio.to_thread(read_patch, Path(diff_path))
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("file-group fan-out skipped: cannot read diff {}: {}", diff_path, exc)
        return FanoutSummary()
    plan = plan_file_groups(
        diff_text,
        max_groups=fanout.max_groups,
        min_diff_lines=fanout.min_diff_lines,
        min_files=fanout.min_files,
    )
    if not plan.groups:
        logger.debug("file-group fan-out not planned: {}", plan.reason)
        return FanoutSummary()
    logger.info("» file-group fan-out: {}", plan.reason)

    registry = load_registry(settings=effective_settings, repo_root=repo_root)
    binding, binding_gap = _file_group_binding(registry, fanout.binding)
    budget_s = _fanout_budget_s(remaining_timeout_s, share=fanout.budget_share)
    started = time.monotonic()

    async def _dispatch(group: FileGroup) -> str:
        agent_id = file_group_agent_id(group.group_id)
        if binding is None:
            record_reviewer_dispatch_error(tool_state, agent_id=agent_id, reason=binding_gap)
            raise _FileGroupDispatchError(binding_gap)
        timeout = _file_group_timeout_s(
            per_group_timeout_s=fanout.per_group_timeout_s,
            binding_timeout_s=binding.timeout_s,
            budget_left_s=None if budget_s is None else budget_s - (time.monotonic() - started),
        )
        if timeout <= 0:
            raise _FileGroupDispatchError("file-group fan-out budget exhausted before dispatch")

        def _owns(row: dict[str, Any]) -> bool:
            owner = file_group_row_owner(tool_state, row.get("fingerprint"))
            if owner is not None:
                return owner == agent_id
            # No recorded owner (a tool call that could not name its group):
            # recording order — the first group run recorded after the row claims it.
            return row.get("fingerprint") not in _claimed_by_file_group_runs(tool_state)

        try:
            with bind_active_file_group(tool_state, agent_id):
                outcome = await _dispatch_reviewer(
                    binding=binding,
                    record_as=agent_id,
                    label="file-group reviewer",
                    base_ctx=base_run_ctx,
                    tool_context=tool_context,
                    settings=effective_settings,
                    payload=payload,
                    repo_root=repo_root,
                    timeout_s=timeout,
                    submit_instructions=_file_group_instructions(
                        group, agent_id=agent_id, diff_path=str(diff_path)
                    ),
                    owns_finding=_owns,
                    stamp_reviewer_evidence=True,
                    instructions_for=instructions_for,
                )
        except BudgetExhausted:
            # The run's overrun, already recorded by the dispatch; never a group
            # failure. ``dispatch_file_groups`` halts on it: no queued group
            # starts, and the exhaustion is raised to the run below.
            raise
        except Exception as exc:
            reason = str(exc) or exc.__class__.__name__
            record_reviewer_dispatch_error(tool_state, agent_id=agent_id, reason=reason)
            raise _FileGroupDispatchError(reason) from exc
        if outcome.error:
            raise _FileGroupDispatchError(outcome.error)
        return agent_id

    def _record_failure(group_id: str, reason: str) -> None:
        agent_id = file_group_agent_id(group_id)
        if agent_id not in tool_state.reviewer_dispatch_errors:
            record_reviewer_dispatch_error(tool_state, agent_id=agent_id, reason=reason)
        tool_state.agent_findings.append(_file_group_health_row(agent_id, reason))

    summary = await dispatch_file_groups(
        plan,
        _dispatch,
        on_failure=_record_failure,
        concurrency=fanout.concurrency,
        halt_on=(BudgetExhausted,),
        halted=lambda: run_budget_exhaustion(tool_context),
    )
    if summary.halted is not None:
        # A group that never started produced nothing and failed nothing: it is
        # noted as not dispatched, never as a group that "produced no findings".
        for group_id in summary.skipped:
            record_reviewer_dispatch_error(
                tool_state,
                agent_id=file_group_agent_id(group_id),
                reason=f"not dispatched: the run budget is exhausted ({summary.halted})",
            )
        raise summary.halted
    return summary


def primary_repo_state_dir(tool_state: ToolState) -> str:
    from mergecraft.mcp.tool_state import primary_repo_state

    repo = primary_repo_state(tool_state)
    return repo.dir or str(Path.cwd())


__all__ = [
    "ROSTER_FAILURE_KEY",
    "ROSTER_INFRA_REASON_KEY",
    "RosterExecutionSummary",
    "apply_roster_failure",
    "record_budget_skipped_reviewers",
    "reviewer_is_required",
    "roster_dispatch_failure_message",
    "roster_dispatch_gaps",
    "run_budget_exhaustion",
    "run_file_group_reviewers",
    "run_pending_roster_reviewers",
    "secondary_reviewer_agent_ids",
    "secondary_reviewer_timeout_s",
]
