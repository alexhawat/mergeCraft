"""Opt-in commit-status check-runs (``mergecraft`` / ``mergecraft-approval``).

The approval check-run posts ``packet.decision.verdict`` (W8). When
``packet`` is None, post ``neutral`` without assembling a packet.
Narrative
(``ApprovalRecord.would_approve``, ``result.output``, anything the model
wrote) is recorded separately as an advisory input and is never the sole
positive input — see ``decide_approval`` in ``mergecraft.agents.gates`` for
the full contract (D12, D13, D14).

Wire-shape semantics:

- ``success`` — run completed, trust tier is trusted, no blockers in the finding
  list, and at least one finding attests the review ran.
- ``failure`` — at least one ``Critical`` or ``Major`` finding; the agent's
  narrative cannot outvote a blocker.
- ``neutral`` — run crashed / timed out / produced no findings / untrusted tier;
  the hardened enforce step treats this as blocking (#75, D13).

D3/W5.2 — the ``mergecraft`` completion check's conclusion is driven by the
caller's optional ``conclusion`` (the ``RunOutcome`` -> ``CompletionConclusion``
mapping in ``mergecraft.run_outcome.RUN_OUTCOME_CONCLUSION``) rather than the
bare ``run_succeeded`` boolean, so a timeout can report GitHub's literal
``timed_out`` conclusion instead of being flattened to ``failure``. Callers
that only have the boolean (pre-W5 call sites, tests) keep working unchanged —
``conclusion`` defaults to the old ``success``/``failure`` split.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Final, Literal

from loguru import logger

from mergecraft.run_outcome import CompletionConclusion
from mergecraft.utils import gha_log

if TYPE_CHECKING:
    from mergecraft.analyzers.finding import Finding
    from mergecraft.analyzers.manifest import TrustTier
    from mergecraft.evidence.packet import MergeEvidencePacket
    from mergecraft.mcp.context import ToolContext
    from mergecraft.mcp.tool_state import ApprovalRecord
    from mergecraft.scm.protocol import ScmProvider

COMPLETION_CHECK = "mergecraft"
APPROVAL_CHECK = "mergecraft-approval"
Conclusion = Literal["success", "failure", "neutral"]


def review_identity_error(checkout_sha: str | None, packet_sha: str | None) -> str | None:
    """Return why the approval check cannot claim a reviewed commit, or ``None``."""
    if checkout_sha and packet_sha and checkout_sha != packet_sha:
        return "The evidence packet and checkout identify different reviewed commits."
    if not (checkout_sha or packet_sha):
        return "No immutable reviewed commit was recorded for this run."
    return None


def approval_check_conclusion(
    packet: MergeEvidencePacket | None,
    *,
    identity_error: str | None = None,
) -> Conclusion:
    """Return the ``mergecraft-approval`` conclusion from the packet and identity."""
    if packet is None or packet.decision is None:
        return "neutral"
    conclusion: Conclusion = packet.decision.verdict
    if conclusion == "success" and identity_error:
        return "neutral"
    return conclusion


def github_run_url(ctx: ToolContext) -> str | None:
    """Return the Actions run URL, when the run has an ID."""
    if not ctx.run_id:
        return None
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com").rstrip("/")
    return f"{server}/{ctx.repo.owner}/{ctx.repo.name}/actions/runs/{ctx.run_id}"


# Preserve the previous helper name for existing imports.
_run_url = github_run_url


def _reviewed_sha(
    approval: ApprovalRecord | None,
    packet: MergeEvidencePacket | None,
) -> str | None:
    if approval and approval.sha:
        return approval.sha
    if packet is not None and packet.self_assessment is not None and packet.self_assessment.sha:
        return packet.self_assessment.sha
    return None


def _http_status_from_error(err: BaseException) -> int | None:
    response = getattr(err, "response", None)
    status = getattr(response, "status_code", None)
    return int(status) if isinstance(status, int) else None


def _log_check_post_failure(
    *,
    check_name: str,
    head_sha: str,
    err: BaseException,
) -> None:
    status = _http_status_from_error(err)
    status_text = f" HTTP {status}" if status is not None else ""
    message = f"status checks: {check_name} post failed on {head_sha[:7]}{status_text}: {err}"
    logger.warning(message)
    gha_log.warning(message)


def _change_findings(findings: list[Finding]) -> list[Finding]:
    return [finding for finding in findings if finding.scope != "run"]


def _run_health_findings(findings: list[Finding]) -> list[Finding]:
    return [finding for finding in findings if finding.scope == "run"]


def _finding_label(finding: Finding) -> str:
    return f"{finding.severity} · {finding.tool}/{finding.rule_id}"


def _append_run_metadata(
    lines: list[str],
    *,
    run_url: str | None,
    reviewed_sha: str | None,
) -> None:
    if run_url:
        lines.append(f"Run: {run_url}")
    if reviewed_sha:
        lines.append(f"Reviewed commit: {reviewed_sha}")


def _run_health_lines(findings: list[Finding]) -> list[str]:
    run_health = _run_health_findings(findings)
    if not run_health:
        return []
    lines = ["Run-health findings:"]
    lines.extend(f"- {_finding_label(finding)}: {finding.message}" for finding in run_health)
    return lines


def _coverage_line(ctx: ToolContext, packet: MergeEvidencePacket | None) -> str | None:
    """Return the changed-line coverage line for the checks, or ``None`` without a section."""
    if packet is None or packet.coverage is None:
        return None
    from mergecraft.evidence.coverage import coverage_policy, coverage_summary_line

    try:
        return coverage_summary_line(packet.coverage, on_incomplete=coverage_policy(ctx))
    except Exception as err:  # a summary line never fails a check
        logger.debug("status checks: coverage line skipped: {}", err)
        return None


def _triage_lines(packet: MergeEvidencePacket | None) -> list[str]:
    """Return the lines that state a ``skip`` or ``lite`` tier, so neither reads as a review."""
    triage = packet.triage if packet is not None else None
    if triage is None:
        return []
    if triage.tier == "lite":
        lines = [f"Tier: lite — single-call review, cap {triage.token_cap} tokens"]
        if triage.tokens_used is not None:
            estimated = " (estimated)" if triage.usage_estimated else ""
            over = " — over the cap" if triage.cap_hit else ""
            lines.append(f"Tokens used: {triage.tokens_used}{estimated}{over}")
        lines.append("Approval is left to a human.")
        return lines
    if triage.tier != "skip":
        return []
    if triage.reapproval is not None:
        return _reapproval_lines(triage.reapproval)
    lines = [f"Tier: skip ({triage.recognizer}) — no LLM review ran"]
    if triage.relied_on_checks:
        lines.append("Verified by: " + ", ".join(triage.relied_on_checks))
    lines.append("Approval is left to a human.")
    return lines


def _reapproval_lines(section: Any) -> list[str]:
    """The lines a re-approval (#1284) states: what was reused, compared, run and skipped."""
    from mergecraft.classify.reapproval import ReapprovalRecord

    record = ReapprovalRecord(
        prior_url=section.prior_url,
        prior_check_id=section.prior_check_id,
        prior_head_sha=section.prior_head_sha,
        head_sha=section.head_sha,
        prior_merge_base=section.prior_merge_base,
        merge_base=section.merge_base,
        qualifying_paths=tuple(section.qualifying_paths),
        preserved_paths=tuple(section.preserved_paths),
        inherited_paths=tuple(section.inherited_paths),
        skipped=tuple(section.skipped),
    )
    return record.summary_lines()


def _review_stamp_lines(ctx: ToolContext) -> list[str]:
    """The review stamp a later re-approval reads back from ``mergecraft-approval``."""
    from mergecraft.classify.reapproval import ReviewStamp

    stamp = getattr(ctx.tool_state, "review_stamp", None)
    return stamp.lines() if isinstance(stamp, ReviewStamp) else []


def _build_completion_summary(
    *,
    run_succeeded: bool,
    failure_reason: str | None,
    findings: list[Finding],
    catalog_banner: str | None,
    run_url: str | None,
    reviewed_sha: str | None,
    coverage_line: str | None = None,
    triage_lines: list[str] | None = None,
    conclusion: str | None = None,
) -> str:
    if run_succeeded and conclusion in {None, "success"}:
        lead = "The mergeCraft run finished successfully."
    elif run_succeeded:
        # The run completed but its check did not pass (a lite run is never a success);
        # the lead must not claim a success the conclusion denies.
        lead = failure_reason or "The mergeCraft run finished, but its check did not pass."
    else:
        lead = (
            failure_reason
            or "The mergeCraft run failed or timed out. See the run logs for details."
        )
    lines = [lead, *(triage_lines or []), *_run_health_lines(findings)]
    if coverage_line:
        lines.append(coverage_line)
    if catalog_banner:
        lines.append(catalog_banner)
    _append_run_metadata(lines, run_url=run_url, reviewed_sha=reviewed_sha)
    return "\n".join(lines)


def _build_approval_lead(
    approval_conclusion: Conclusion,
    findings: list[Finding],
    *,
    decision_reason: str | None,
) -> str:
    from mergecraft.agents.gates import blocking_findings

    if approval_conclusion == "success":
        return "mergeCraft approved this PR."
    if approval_conclusion == "failure":
        blockers = blocking_findings(findings)
        if blockers:
            names = ", ".join(_finding_label(finding) for finding in blockers)
            count = len(blockers)
            noun = "finding" if count == 1 else "findings"
            return f"mergeCraft found {count} blocking change {noun}: {names}."
        return "mergeCraft would not approve this PR."
    reason = decision_reason or "review did not complete"
    lead = f"The mergeCraft review did not complete: {reason}."
    run_health = _run_health_lines(findings)
    if run_health and not _change_findings(findings):
        return "\n".join([lead, *run_health])
    return lead


def _build_approval_summary(
    *,
    approval_conclusion: Conclusion,
    findings: list[Finding],
    decision_reason: str | None,
    decision_inputs: dict[str, object],
    catalog_banner: str | None,
    run_url: str | None,
    reviewed_sha: str | None,
    coverage_line: str | None = None,
    triage_lines: list[str] | None = None,
    stamp_lines: list[str] | None = None,
) -> str:
    from mergecraft.agents.gates import decision_summary_lines

    lines = [_build_approval_lead(approval_conclusion, findings, decision_reason=decision_reason)]
    lines.extend(triage_lines or [])
    if _change_findings(findings) and _run_health_lines(findings):
        lines.extend(_run_health_lines(findings))
    if coverage_line:
        lines.append(coverage_line)
    _append_run_metadata(lines, run_url=run_url, reviewed_sha=reviewed_sha)
    lines.extend(stamp_lines or [])
    lines.append("Decision inputs:")
    lines.extend(decision_summary_lines(decision_inputs))
    if catalog_banner:
        lines.append(catalog_banner)
    return "\n".join(lines)


CHECK_SUMMARY_MAX_CHARS: Final[int] = 65_000
_CHECK_SUMMARY_TRUNCATION_TEMPLATE = (
    "… truncated: {dropped} more lines — the full list is in the evidence packet"
)


def truncate_check_summary(summary: str, *, run_url: str | None = None) -> str:
    """Cap a check-run summary at GitHub's limit, keeping whole lines.

    GitHub refuses a check-run whose summary exceeds 65,535 characters, which
    would lose the whole check. Whole lines are kept while they fit; the last
    line names how many lines were dropped and where the full list lives (the
    run URL when the caller has one). A short summary is returned unchanged.
    """
    if len(summary) <= CHECK_SUMMARY_MAX_CHARS:
        return summary
    lines = summary.splitlines()
    kept_count = len(lines)
    kept = lines
    for _ in range(3):
        marker = _CHECK_SUMMARY_TRUNCATION_TEMPLATE.format(dropped=len(lines) - kept_count)
        if run_url:
            marker = f"{marker} ({run_url})"
        budget = CHECK_SUMMARY_MAX_CHARS - len(marker) - 1
        kept = []
        used = 0
        for line in lines:
            cost = len(line) + (1 if kept else 0)
            if used + cost > budget:
                break
            kept.append(line)
            used += cost
        if len(kept) == kept_count:
            break
        kept_count = len(kept)
    if not kept:
        # The first line alone is over the budget (a summary that lists hundreds
        # of findings on one line). Keep its beginning so the check still says
        # what it is about, and mark the character truncation explicitly.
        template = (
            "… truncated: {dropped} more characters — the full list is in the evidence packet"
        )
        marker = template.format(dropped=len(lines[0]))
        if run_url:
            marker = f"{marker} ({run_url})"
        budget = CHECK_SUMMARY_MAX_CHARS - len(marker) - 2
        if budget <= 0:
            return marker[:CHECK_SUMMARY_MAX_CHARS]
        return lines[0][:budget].rstrip() + "…\n" + marker
    marker = _CHECK_SUMMARY_TRUNCATION_TEMPLATE.format(dropped=len(lines) - len(kept))
    if run_url:
        marker = f"{marker} ({run_url})"
    return "\n".join([*kept, marker])


async def create_check_run(
    scm: ScmProvider,
    *,
    owner: str,
    repo: str,
    run_id: int | str | None,
    name: str,
    head_sha: str,
    conclusion: CompletionConclusion,
    title: str,
    summary: str,
) -> None:
    body = _check_run_body(
        owner=owner,
        repo=repo,
        run_id=run_id,
        name=name,
        head_sha=head_sha,
        status="completed",
        conclusion=conclusion,
        title=title,
        summary=summary,
    )
    await scm.post(f"/repos/{owner}/{repo}/check-runs", json=body)
    logger.info(
        "» posted {} check ({}) on {}",
        name,
        conclusion,
        head_sha[:7],
    )


def _response_check_run_id(response: Any) -> int | None:
    """Return the integer ``id`` in a check-run create response, when present."""
    if not isinstance(response, Mapping):
        return None
    raw = response.get("id")
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and raw.isdigit():
        return int(raw)
    return None


async def create_in_progress_check_run(
    scm: ScmProvider,
    *,
    owner: str,
    repo: str,
    run_id: int | str | None,
    name: str,
    head_sha: str,
    title: str,
    summary: str,
) -> int | None:
    """Post a pending (``status: in_progress``) check-run and return its id."""
    body = _check_run_body(
        owner=owner,
        repo=repo,
        run_id=run_id,
        name=name,
        head_sha=head_sha,
        status="in_progress",
        conclusion=None,
        title=title,
        summary=summary,
    )
    response = await scm.post(f"/repos/{owner}/{repo}/check-runs", json=body)
    check_run_id = _response_check_run_id(response)
    logger.info("» posted {} check (in_progress, id={}) on {}", name, check_run_id, head_sha[:7])
    return check_run_id


async def update_check_run(
    scm: ScmProvider,
    *,
    owner: str,
    repo: str,
    check_run_id: int,
    run_id: int | str | None,
    conclusion: CompletionConclusion,
    title: str,
    summary: str,
) -> None:
    """Complete an existing check-run in place so no pending run is orphaned."""
    run_url: str | None = None
    if run_id:
        server = os.environ.get("GITHUB_SERVER_URL", "https://github.com").rstrip("/")
        run_url = f"{server}/{owner}/{repo}/actions/runs/{run_id}"
    body: dict[str, Any] = {
        "status": "completed",
        "conclusion": conclusion,
        "output": {
            "title": title,
            "summary": truncate_check_summary(summary, run_url=run_url),
        },
    }
    await scm.patch(f"/repos/{owner}/{repo}/check-runs/{check_run_id}", json=body)
    logger.info("» updated {} check ({}) on check-run {}", title, conclusion, check_run_id)


def _check_run_body(
    *,
    owner: str,
    repo: str,
    run_id: int | str | None,
    name: str,
    head_sha: str,
    status: Literal["in_progress", "completed"],
    conclusion: CompletionConclusion | None,
    title: str,
    summary: str,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": name,
        "head_sha": head_sha,
        "status": status,
        "output": {"title": title, "summary": summary},
    }
    if conclusion is not None:
        body["conclusion"] = conclusion
    if run_id:
        body["external_id"] = f"{run_id}:{os.environ.get('GITHUB_RUN_ATTEMPT', '1')}"
        server = os.environ.get("GITHUB_SERVER_URL", "https://github.com").rstrip("/")
        body["details_url"] = f"{server}/{owner}/{repo}/actions/runs/{run_id}"
    body["output"]["summary"] = truncate_check_summary(summary, run_url=body.get("details_url"))
    return body


async def _create_check_run(
    ctx: ToolContext,
    *,
    name: str,
    head_sha: str,
    conclusion: CompletionConclusion,
    title: str,
    summary: str,
) -> None:
    await create_check_run(
        ctx.scm,
        owner=ctx.repo.owner,
        repo=ctx.repo.name,
        run_id=ctx.run_id,
        name=name,
        head_sha=head_sha,
        conclusion=conclusion,
        title=title,
        summary=summary,
    )


async def _complete_approval_check(
    ctx: ToolContext,
    *,
    head_sha: str,
    conclusion: CompletionConclusion,
    title: str,
    summary: str,
) -> None:
    """Patch the pending approval check on this head, or post one when none was kept."""
    state = ctx.tool_state
    pending_id = state.approval_check_run_id
    pending_head = state.approval_check_run_head
    if pending_id is not None and pending_head == head_sha:
        try:
            await update_check_run(
                ctx.scm,
                owner=ctx.repo.owner,
                repo=ctx.repo.name,
                check_run_id=pending_id,
                run_id=ctx.run_id,
                conclusion=conclusion,
                title=title,
                summary=summary,
            )
        except Exception as err:
            _log_check_post_failure(
                check_name=APPROVAL_CHECK,
                head_sha=head_sha,
                err=err,
            )
        else:
            state.approval_check_run_id = None
            state.approval_check_run_head = None
            return
    await _create_check_run(
        ctx,
        name=APPROVAL_CHECK,
        head_sha=head_sha,
        conclusion=conclusion,
        title=title,
        summary=summary,
    )


def _catalog_unavailable_banner(ctx: ToolContext) -> str | None:
    """Show coverage gaps without changing the approval decision."""
    from mergecraft.analyzers.pipeline import incomplete_analyzers

    run_state = ctx.tool_state.analyzer_run
    if run_state is None:
        return None
    parts = []
    if not run_state.ran:
        parts.append("analyzers: unavailable")
    missing = incomplete_analyzers(run_state.analyzers)
    if missing:
        parts.append(f"analyzers: incomplete ({', '.join(missing)})")
    ledger = run_state.dispositions
    if ledger and ledger.withheld:
        parts.append(f"withheld findings: {ledger.withheld_summary()}")
    return "; ".join(parts) or None


async def report_status_checks(
    ctx: ToolContext,
    *,
    run_succeeded: bool,
    failure_reason: str | None = None,
    conclusion: CompletionConclusion | None = None,
    packet: MergeEvidencePacket | None = None,
    approval_failure_reason: str | None = None,
) -> None:
    """Post opt-in status checks. Best-effort; never raises into the run outcome.

    ``conclusion`` (D3/W5.2) overrides the ``mergecraft`` completion check's
    GitHub conclusion — pass ``mergecraft.run_outcome.RUN_OUTCOME_CONCLUSION
    [outcome]`` once a caller has a ``RunOutcome`` rather than a bare bool.
    Omitted, it falls back to the pre-W5 ``success``/``failure`` split driven
    by ``run_succeeded`` alone. The ``mergecraft-approval`` check uses
    ``packet.decision.verdict`` and is neutral when ``packet`` is None. Both
    checks target the immutable reviewed SHA, never a newer PR head. A run
    without a bound revision may report diagnostics on the current head, but
    cannot publish approval success there.

    ``approval_failure_reason`` (SX-D10) forces the ``mergecraft-approval``
    conclusion to ``failure`` regardless of the packet verdict — a post-run sink
    scan hit outranks the published review, and the approval check is the gate
    the merge policy reads. The reason is echoed in the check summary so it names
    the sink path and the rotate instruction; it never carries credential
    contents. The published review itself is left in place (GitHub cannot
    un-publish it).
    """
    payload = ctx.payload
    status_enabled = payload.status_checks or bool(
        payload.extra.get("statusChecks") or payload.extra.get("status_checks")
    )
    if not status_enabled:
        return

    event = payload.event
    pull_number = event.issue_number
    if event.is_pr is not True or not isinstance(pull_number, int):
        return

    from mergecraft.mcp.tool_state import primary_repo_state

    checkout_sha = primary_repo_state(ctx.tool_state).checkout_sha
    packet_sha = packet.reviewed_head_sha if packet is not None else None
    bound_sha = checkout_sha or packet_sha
    identity_error = review_identity_error(checkout_sha, packet_sha)
    head_sha = bound_sha
    triage_tier = getattr(ctx.tool_state.triage, "tier", None)
    skip_unbound = ctx.tool_state.skip_unbound
    if not head_sha and (skip_unbound or triage_tier in {"skip", "lite"}):
        # A skip decided something about a commit it cannot name. Publishing
        # there would attach that conclusion to whatever head the pull request
        # has by now, so the checks are not posted at all.
        logger.warning(
            "status checks: a {} run bound no reviewed commit; posting nothing", triage_tier
        )
        gha_log.warning(
            f"status checks: the {triage_tier} run bound no reviewed commit; no checks posted"
        )
        return
    if not head_sha:
        try:
            pr = await ctx.scm.get_pull(ctx.repo.owner, ctx.repo.name, pull_number)
            head_sha = str(pr.get("head", {}).get("sha") or "")
            if not head_sha:
                return
        except Exception as err:
            logger.warning("status checks: failed to resolve PR #{} head sha: {}", pull_number, err)
            gha_log.warning(f"status checks: failed to resolve PR #{pull_number} head sha: {err}")
            return

    completion_conclusion: CompletionConclusion = conclusion or (
        "success" if run_succeeded else "failure"
    )
    catalog_banner = _catalog_unavailable_banner(ctx)
    packet_findings = list(packet.findings) if packet is not None else []
    if packet is not None and packet.run_health is not None:
        packet_findings.extend(packet.run_health.findings)
    approval = ctx.tool_state.approval
    run_url = github_run_url(ctx)
    reviewed_sha = bound_sha or _reviewed_sha(approval, packet)
    coverage_line = _coverage_line(ctx, packet)
    completion_summary = _build_completion_summary(
        run_succeeded=run_succeeded,
        failure_reason=failure_reason,
        findings=packet_findings,
        catalog_banner=catalog_banner,
        run_url=run_url,
        reviewed_sha=reviewed_sha,
        coverage_line=coverage_line,
        triage_lines=_triage_lines(packet),
        conclusion=completion_conclusion,
    )
    try:
        await _create_check_run(
            ctx,
            name=COMPLETION_CHECK,
            head_sha=head_sha,
            conclusion=completion_conclusion,
            title=(
                "mergeCraft run completed"
                if run_succeeded and completion_conclusion != "failure"
                else "mergeCraft run failed"
            ),
            summary=completion_summary,
        )
    except Exception as err:
        _log_check_post_failure(
            check_name=COMPLETION_CHECK,
            head_sha=head_sha,
            err=err,
        )

    # --- Approval gate (W8.2): post ``packet.decision.verdict``. -------------
    # The agent's boolean is still in ApprovalRecord.would_approve (W8.3) as an
    # advisory input the merge-evidence plan reads. A missing packet posts
    # ``neutral`` so the check still lands; do not rebuild the packet.
    from mergecraft.agents.gates import (
        approval_decision_inputs,
        log_decision,
    )

    # SX-D10: a post-run sink hit outranks the published verdict. The
    # ``mergecraft-approval`` check is the gate the merge policy reads, so it
    # must conclude ``failure`` even when the packet said approve — the
    # completion check alone does not close the gate. The published review is
    # left in place (GitHub cannot un-publish it); the summary names the sink
    # path and the rotate instruction, never the credential contents.
    if approval_failure_reason is not None:
        sink_lines = [
            approval_failure_reason,
            "The review itself is unchanged; the approval gate is closed because "
            "credential material reached a local sink.",
        ]
        _append_run_metadata(sink_lines, run_url=run_url, reviewed_sha=reviewed_sha)
        try:
            await _complete_approval_check(
                ctx,
                head_sha=head_sha,
                conclusion="failure",
                title="mergeCraft would not approve",
                summary="\n".join(sink_lines),
            )
        except Exception as err:
            _log_check_post_failure(
                check_name=APPROVAL_CHECK,
                head_sha=head_sha,
                err=err,
            )
        return

    # D7 / #460: the packet already ran ``decide_approval``. Reuse
    # ``packet.decision.verdict`` so this layer only posts check-runs.
    # Best-effort: never raise after the completion check-run has posted.
    if packet is None:
        logger.debug("status checks: no packet; posting neutral approval")
        neutral_lines = [
            "The mergeCraft evidence packet was not assembled, so no approval decision was recorded.",
        ]
        _append_run_metadata(neutral_lines, run_url=run_url, reviewed_sha=reviewed_sha)
        try:
            await _complete_approval_check(
                ctx,
                head_sha=head_sha,
                conclusion="neutral",
                title="mergeCraft review did not complete",
                summary="\n".join(neutral_lines),
            )
        except Exception as err:
            _log_check_post_failure(
                check_name=APPROVAL_CHECK,
                head_sha=head_sha,
                err=err,
            )
        return

    try:
        tier: TrustTier = ctx.trust_tier
        decision_reason: str | None = None
        if packet.decision is None:
            logger.debug("status checks: packet has no decision; posting neutral approval")
        else:
            decision_reason = packet.decision.reason
        approval_conclusion = approval_check_conclusion(packet, identity_error=identity_error)
        if packet.decision is not None and approval_conclusion != packet.decision.verdict:
            decision_reason = identity_error
        findings = list(packet.findings)
        if packet.run_health is not None:
            findings.extend(packet.run_health.findings)
        decision_inputs = approval_decision_inputs(
            findings,
            run_succeeded=run_succeeded,
            tier=tier,
        )
        log_decision(
            findings,
            run_succeeded=run_succeeded,
            tier=tier,
            conclusion=approval_conclusion,
        )

        if approval_conclusion == "success":
            approval_title = "mergeCraft would approve"
        elif approval_conclusion == "failure":
            approval_title = "mergeCraft would not approve"
        else:
            approval_title = "mergeCraft review did not complete"

        stamp_lines = _review_stamp_lines(ctx)
        if approval_conclusion == "success" and run_succeeded:
            from mergecraft.merge_queue import queue_review_stamp

            try:
                queue_stamp = await queue_review_stamp(ctx, head_sha)
            except Exception as err:
                logger.warning("Merge queue review stamp unavailable ({})", type(err).__name__)
            else:
                if queue_stamp is not None:
                    stamp_lines = queue_stamp.lines()
        approval_summary = _build_approval_summary(
            approval_conclusion=approval_conclusion,
            findings=findings,
            decision_reason=decision_reason,
            decision_inputs=decision_inputs,
            catalog_banner=catalog_banner,
            run_url=run_url,
            reviewed_sha=reviewed_sha,
            coverage_line=coverage_line,
            triage_lines=_triage_lines(packet),
            stamp_lines=stamp_lines,
        )

        await _complete_approval_check(
            ctx,
            head_sha=head_sha,
            conclusion=approval_conclusion,
            title=approval_title,
            summary=approval_summary,
        )
    except Exception as err:
        _log_check_post_failure(
            check_name=APPROVAL_CHECK,
            head_sha=head_sha,
            err=err,
        )


__all__ = [
    "APPROVAL_CHECK",
    "COMPLETION_CHECK",
    "CompletionConclusion",
    "Conclusion",
    "_run_url",
    "approval_check_conclusion",
    "create_check_run",
    "create_in_progress_check_run",
    "github_run_url",
    "report_status_checks",
    "review_identity_error",
    "update_check_run",
]
