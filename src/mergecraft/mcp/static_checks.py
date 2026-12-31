"""run_static_checks tool — run the repo's own mechanical gates over a diff."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger

from mergecraft.analyzers.sandbox_failures import classify_unambiguous_sandbox_failure_detail
from mergecraft.ci.evidence import (
    declared_gate_findings,
    record_ci_findings,
    record_gate_substitutions,
    substitute_declared_gates,
)
from mergecraft.mcp.analyzers import API_ONLY_SKIP_REASON
from mergecraft.mcp.shared import ToolClass, execute, tool
from mergecraft.mcp.tool_state import primary_repo_state
from mergecraft.modes._api_only_scope import API_ONLY_SCOPE
from mergecraft.review_checks import declared_cannot_run_outcomes, plan_checks, run_checks
from mergecraft.utils.blocking import run_blocking, run_blocking_cleanup

if TYPE_CHECKING:
    from mergecraft.analyzers.sandbox import SandboxPlan
    from mergecraft.ci.evidence import GateSubstitution
    from mergecraft.mcp.context import ToolContext
    from mergecraft.mcp.shared import ToolSpec
    from mergecraft.review_checks import StaticCheck, StaticCheckOutcome


def _serialize(outcome: StaticCheckOutcome) -> dict[str, Any]:
    return {
        "name": outcome.name,
        "command": outcome.command,
        "status": outcome.status,
        "exitCode": outcome.exit_code,
        "output": outcome.output,
    }


def _persist_static_checks(ctx: ToolContext, outcomes: list[StaticCheckOutcome]) -> None:
    """Update ``ToolState.static_checks`` with this run's rows.

    Same-name outcomes replace prior rows. Prior ``failed`` rows whose gate was
    not in this plan stay — a suffix-filtered or partial rerun must not clear an
    earlier failure the session already recorded.
    """
    incoming = {
        outcome.name: {
            "name": outcome.name,
            "status": outcome.status,
            "provenance": "declared" if ctx.static_checks else "discovered",
        }
        for outcome in outcomes
    }
    retained_failed = [
        row
        for row in ctx.tool_state.static_checks
        if isinstance(row, dict)
        and row.get("status") == "failed"
        and row.get("name") not in incoming
    ]
    ctx.tool_state.static_checks = [*retained_failed, *incoming.values()]


def _report(
    ctx: ToolContext,
    outcomes: list[StaticCheckOutcome],
    substitutions: list[GateSubstitution],
    *,
    reason: str,
) -> dict[str, Any]:
    """Render the tool payload from whatever verdicts this run ended up with.

    ``ran`` asks whether any gate produced a verdict about the diff — a gate a
    declared CI check run proved counts, which is exactly how #36 removes the
    duplicate ``unavailable`` row without inventing a second reporting shape.
    """
    _persist_static_checks(ctx, outcomes)
    executed = [outcome for outcome in outcomes if outcome.ran]
    payload: dict[str, Any] = {"checks": [_serialize(o) for o in outcomes]}
    if substitutions:
        payload["ciEvidence"] = [substitution.as_row() for substitution in substitutions]
    if not executed:
        payload["ran"] = False
        payload["reason"] = reason
        return payload
    payload["ran"] = True
    payload["allPassed"] = all(outcome.passed for outcome in executed)
    return payload


async def _apply_ci_evidence(
    ctx: ToolContext,
    outcomes: list[StaticCheckOutcome],
) -> tuple[list[StaticCheckOutcome], list[GateSubstitution]]:
    """Let the consumer's finished CI speak for gates this environment cannot run.

    Best-effort and declared-only (#36 / D10):

    * no declared mapping ⇒ GitHub is never even asked;
    * no head SHA ⇒ nothing to read CI for;
    * an API error ⇒ the gate report is returned exactly as it was.

    Failing here must never degrade the honest ``unavailable`` report that
    already works, so every failure path returns the untouched outcomes.
    """
    mapping = ctx.ci_gate_checks
    if not mapping or not outcomes:
        return outcomes, []
    ref = primary_repo_state(ctx.tool_state).checkout_sha
    if not ref:
        logger.debug("ci evidence: no checkout SHA on this run — skipping gate substitution")
        return outcomes, []
    try:
        listed = await ctx.scm.list_check_runs_for_ref(ctx.repo.owner, ctx.repo.name, ref)
    except Exception as err:
        logger.warning("ci evidence: could not read check runs for {} — {}", ref, err)
        return outcomes, []

    if listed.incomplete:
        logger.warning(
            "ci evidence: check-run listing for {} incomplete — skipping gate substitution",
            ref,
        )
        return outcomes, []

    check_runs = listed.items
    if not check_runs:
        return outcomes, []

    findings = declared_gate_findings(outcomes, mapping=mapping, check_runs=check_runs)
    if findings:
        record_ci_findings(ctx.tool_state, findings)
    updated, substitutions = substitute_declared_gates(
        outcomes, mapping=mapping, check_runs=check_runs
    )
    if substitutions:
        record_gate_substitutions(ctx.tool_state, substitutions)
    return updated, substitutions


_UNAVAILABLE_REASON = (
    "every gate this repo declares is unavailable here — the "
    "executables are not installed in this environment. Report the "
    "Mechanical gates pre-merge check as skipped. This is not a "
    "finding about the diff, and it is not a reason to run a linter "
    "or interpreter of your own."
)


def _withheld_reason(ctx: ToolContext) -> str:
    """The declared-but-cannot-run wording for a withheld gate, keyed on provenance."""
    if ctx.static_checks:
        return (
            "staticChecks are configured but cannot run in this environment — "
            "sandbox isolation is unavailable for untrusted static checks"
        )
    return (
        "this repo declares no `staticChecks`; its mechanical gates were "
        "discovered from the Makefile, and they cannot run in this "
        "environment — sandbox isolation is unavailable for untrusted static "
        "checks, where the Makefile is itself part of the diff under review"
    )


def _cannot_isolate_reason(ctx: ToolContext, plan: SandboxPlan) -> str:
    """Wording for a gate withheld because the untrusted sandbox cannot run.

    Names the missing isolation from the sandbox plan (SX-D7). The ``shell``
    setting does not appear: an untrusted gate is PR-authored code, so an
    unavailable sandbox withholds it regardless of shell permission.
    """
    base = _withheld_reason(ctx)
    if plan.skip_reason:
        return f"{base} — {plan.skip_reason}"
    return base


def _sandbox_scratch_dir(ctx: ToolContext) -> Path:
    return Path(ctx.tmpdir) / "static-checks-scratch"


def _sandbox_scratch_env(scratch_dir: Path) -> dict[str, str]:
    """Writable scratch ``HOME``/``XDG_CACHE_HOME``/``TMPDIR`` for a sandboxed gate (SX-D7).

    A gate dropped to the agent user cannot write the runner-owned ``HOME`` it
    would otherwise inherit; pointing these at scratch keeps a cache write from
    reading as a finding (P-8).
    """
    home = scratch_dir / "home"
    cache = scratch_dir / "cache"
    tmp = scratch_dir / "tmp"
    for path in (home, cache, tmp):
        path.mkdir(parents=True, exist_ok=True)
    return {"HOME": str(home), "XDG_CACHE_HOME": str(cache), "TMPDIR": str(tmp)}


def _classify_sandbox_failures(outcomes: list[StaticCheckOutcome]) -> list[StaticCheckOutcome]:
    """Turn sandbox-caused failures into ``declared-but-cannot-run`` (SX-D7 / P-8).

    A non-zero exit whose output is *unambiguously* sandbox-caused produced no
    verdict about the diff, so it is not a finding. The matched line is kept
    beside the reason; a real diagnostic printed next to incidental sandbox
    noise keeps the gate's real result (P-8 inverse).
    """
    classified: list[StaticCheckOutcome] = []
    for outcome in outcomes:
        if outcome.status == "failed":
            detail = classify_unambiguous_sandbox_failure_detail(outcome.output)
            if detail is not None:
                logger.info(
                    "static check {} failed inside the sandbox: {}",
                    outcome.name,
                    detail.reason,
                )
                output = f"{detail.reason}: {detail.line}" if detail.line else detail.reason
                classified.append(replace(outcome, status="declared-but-cannot-run", output=output))
                continue
        classified.append(outcome)
    return classified


async def _run_untrusted_checks(
    ctx: ToolContext, *, checks: list[StaticCheck], root: Path
) -> tuple[list[StaticCheckOutcome], list[GateSubstitution], str]:
    """Run untrusted gates inside the untrusted sandbox, or withhold them (SX-D7).

    Returns ``(outcomes, substitutions, reason)``. When isolation is available
    the checkout is presented as a disposable copy-on-write view and
    sandbox-caused failures are classified. When it is **not** available the
    gates are withheld as declared-but-cannot-run — **regardless of ``shell``**.
    The shell permission is an execution opt-in, not a sandbox guarantee; an
    untrusted gate is PR-authored code, so it must never run bare on the real
    checkout (that would bypass the copy-on-write view, network isolation and
    the fail-closed policy the sandbox applies).
    """
    from mergecraft.analyzers.sandbox import plan_sandbox

    scratch_dir = _sandbox_scratch_dir(ctx)
    plan = await run_blocking(
        plan_sandbox,
        repo_root=root,
        scratch_dir=scratch_dir,
        tier="untrusted",
        copy_on_write_repo=True,
    )
    if plan.can_run and plan.context is not None:
        outcomes = await run_blocking(
            run_checks,
            checks,
            root=root,
            tier="untrusted",
            sandbox_context=plan.context,
            env_overrides=_sandbox_scratch_env(scratch_dir),
        )
        outcomes = _classify_sandbox_failures(outcomes)
        outcomes, substitutions = await _apply_ci_evidence(ctx, outcomes)
        executed = [o for o in outcomes if o.ran]
        logger.info(
            "static checks: {} executed in the untrusted sandbox, {} failing, {} unavailable",
            len(executed),
            sum(1 for o in executed if not o.passed),
            len(outcomes) - len(executed),
        )
        return outcomes, substitutions, _UNAVAILABLE_REASON

    # No isolation for an untrusted gate: fail closed. Every gate is withheld,
    # whatever the `shell` setting says, because shell permission is an
    # execution opt-in, not a sandbox guarantee (SX-D7).
    reason = _cannot_isolate_reason(ctx, plan)
    declared = declared_cannot_run_outcomes(checks, reason=reason)
    outcomes, substitutions = await _apply_ci_evidence(ctx, declared)
    logger.info(
        "static checks: no untrusted sandbox isolation (shell={}) — withheld {} gate(s)",
        ctx.payload.shell,
        len(outcomes),
    )
    return outcomes, substitutions, reason


def run_static_checks_tool(ctx: ToolContext) -> ToolSpec:
    async def _run_in_scope(params: dict[str, Any]) -> dict[str, Any]:
        # Recorded before the early returns: a repo that declares no gate still
        # completed the deterministic pass, and the D14 ordering gate asks
        # whether that pass happened, not whether it found anything.
        ctx.tool_state.static_checks_ran = True
        if ctx.tool_state.review_scope == API_ONLY_SCOPE:
            # The PR head was never materialized, so the gates would run over the
            # base or an earlier head. The attempt above still counts for D14.
            logger.info("static checks: skipped, {}", API_ONLY_SKIP_REASON)
            return {"ran": False, "reason": API_ONLY_SKIP_REASON, "checks": []}
        state = primary_repo_state(ctx.tool_state)
        root = Path(state.dir)
        changed = [str(f) for f in (params.get("changed_files") or [])]

        checks = plan_checks(
            root=root,
            configured=ctx.static_checks,
            changed_files=changed,
        )
        if not checks:
            return {
                "ran": False,
                "reason": (
                    "this repo declares no mechanical gate — no `staticChecks` in "
                    ".mergecraft/config.yaml and no lint/typecheck target in a Makefile. "
                    "Report the Mechanical gates pre-merge check as skipped; do not "
                    "substitute your own linter or interpreter."
                ),
                "checks": [],
            }

        # The withhold decision is about execution, not provenance: a gate
        # discovered from the repo's Makefile shell-executes exactly like a
        # declared one, and on an untrusted event that Makefile is part of the
        # diff under review. Both route through the untrusted sandbox, and both
        # are withheld when isolation is unavailable; only the wording differs
        # by provenance.
        tier = ctx.trust_tier
        # The Gemini reviewer's gates run in the untrusted sandbox's
        # copy-on-write view too, so nothing they write lands in its tree
        # (``mcp.gemini_tree_guard``). Other callers' gates run as usual.
        from mergecraft.mcp.gemini_tree_guard import (
            gemini_reads_only,
            in_place_operation,
        )

        if tier == "untrusted" or gemini_reads_only():
            outcomes, substitutions, reason = await _run_untrusted_checks(
                ctx, checks=checks, root=root
            )
            return _report(ctx, outcomes, substitutions, reason=reason)

        # Trusted gates run in place and may write build output into the checkout.
        # Re-pin the read-only integrity baseline around them, as ``checkout_pr``
        # does, after first checking the agent changed nothing before the call.
        # In place: registering ends a Gemini run on this tree (its tree may
        # now change), or makes a later Gemini run wait for the gates.
        with in_place_operation(ctx, root, "run_static_checks"):
            baseline = ctx.tool_state.review_tree_baseline
            if baseline is not None:
                await run_blocking(baseline.before_boundary, "run_static_checks")
            try:
                outcomes = await run_blocking(run_checks, checks, root=root, tier=tier)
            finally:
                if baseline is not None:
                    await run_blocking_cleanup(baseline.after_boundary)
        outcomes, substitutions = await _apply_ci_evidence(ctx, outcomes)
        executed = [o for o in outcomes if o.ran]
        logger.info(
            "static checks: {} executed, {} failing, {} unavailable",
            len(executed),
            sum(1 for o in executed if not o.passed),
            len(outcomes) - len(executed),
        )
        return _report(ctx, outcomes, substitutions, reason=_UNAVAILABLE_REASON)

    async def _run(params: dict[str, Any]) -> dict[str, Any]:
        from mergecraft.analyzers.sandbox import isolated_analyzer_run_root

        async with ctx.tool_state.checkout_operation_lock:
            with isolated_analyzer_run_root():
                return await _run_in_scope(params)

    return tool(
        name="run_static_checks",
        tool_class=ToolClass.ANALYSIS,
        timeout_ms=600_000,
        description=(
            "Run the reviewed repo's own mechanical gates (declared `staticChecks`, "
            "else discovered Makefile lint/typecheck targets) and return each gate's "
            "status and output. Use during review to turn a style observation into a "
            "named failing gate. Returns ran:false when the repo declares no gate, or "
            "when none of its gates can run here — they are not installed, or (for an "
            "untrusted change) the sandbox isolation the gates run under is unavailable; "
            "either way report the check as skipped rather than running a linter or "
            "interpreter of your own, whose version may not match the repo's. Per-gate "
            "status is "
            "passed, failed, timed_out, unavailable, declared-but-cannot-run, or "
            "satisfied-by-ci — only `failed` says anything about the diff. "
            "`satisfied-by-ci` means the repo declared a CI check run as proof of that "
            "gate and it passed; cite the check run from `ciEvidence` and report the "
            "gate as green, not skipped."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "changed_files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Repo-relative paths changed by the PR. Used to skip gates "
                        "whose declared suffixes match nothing in this diff."
                    ),
                }
            },
            "additionalProperties": False,
        },
        execute=execute(_run, "run_static_checks"),
    )


__all__ = ["run_static_checks_tool"]
