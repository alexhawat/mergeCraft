"""Run wiring for the UI proof gate — I/O and caching on ``ToolState``."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from loguru import logger

from mergecraft.review.ui_proof import (
    UiProofEvaluation,
    evaluate_ui_proof,
    ui_proof_findings_for_run,
)

if TYPE_CHECKING:
    from mergecraft.action.review_state import RunContext
    from mergecraft.analyzers.finding import Finding
    from mergecraft.mcp.context import ToolContext


async def record_ui_proof_comment_sources(ctx: RunContext) -> None:
    """Fetch issue-comment bodies when ``uiProof.enabled`` so proof can be scanned later."""
    if ctx.settings is None or ctx.tool_state is None or ctx.tool_context is None:
        return
    if not ctx.settings.ui_proof.enabled:
        return
    event = ctx.gh_event if isinstance(ctx.gh_event, dict) else {}
    pull = event.get("pull_request")
    if not isinstance(pull, dict):
        return
    number = pull.get("number")
    if not isinstance(number, int):
        return
    tool_context = ctx.tool_context
    repo = tool_context.repo
    try:
        from mergecraft.action.review_pull import _pull_request_body

        ctx.tool_state.pull_request_body_cached = await _pull_request_body(ctx)
    except Exception as err:
        logger.warning("ui_proof: could not read pull request body ({})", type(err).__name__)
    try:
        from mergecraft.mcp.list_pages import collect_list_pages

        async def _page(query: dict[str, Any]) -> list[dict[str, Any]]:
            return await tool_context.scm.list_issue_comments(
                repo.owner,
                repo.name,
                number,
                headers={"Accept": "application/vnd.github.full+json"},
                params=query,
            )

        listing = await collect_list_pages(_page, label=f"PR #{number} ui-proof issue comment")
        comments = listing.rows
    except Exception as err:
        logger.warning("ui_proof: could not list issue comments ({})", type(err).__name__)
        return
    bodies: list[str] = []
    for row in comments or []:
        if not isinstance(row, dict):
            continue
        body = row.get("body")
        if isinstance(body, str) and body.strip():
            bodies.append(body)
    ctx.tool_state.pull_request_comment_bodies = tuple(bodies)


def _changed_paths_for_ui_proof(ctx: ToolContext) -> list[str]:
    from mergecraft.mcp.tool_state import primary_repo_state

    state = primary_repo_state(ctx.tool_state)
    paths = list(state.full_changed_paths or [])
    if paths:
        return paths
    if state.incremental_changed_paths:
        return list(state.incremental_changed_paths)
    return []


def ensure_ui_proof_evaluated(ctx: Any) -> list[Finding]:
    """Evaluate UI proof once per checkout and return gate findings."""
    from mergecraft.config.settings_snapshot import repo_settings_from_context

    tool_state = ctx.tool_state
    settings = repo_settings_from_context(ctx).ui_proof
    if not settings.enabled:
        return []
    head_sha = ""
    from mergecraft.mcp.tool_state import primary_repo_state

    primary = primary_repo_state(tool_state)
    if primary.checkout_sha:
        head_sha = primary.checkout_sha
    if not head_sha:
        return []
    cached = tool_state.ui_proof_evaluation
    if isinstance(cached, UiProofEvaluation) and cached.head_sha == head_sha:
        if cached.gate_findings:
            return list(cached.gate_findings)
        findings = ui_proof_findings_for_run(cached, settings=settings)
        tool_state.ui_proof_evaluation = replace(cached, gate_findings=tuple(findings))
        return findings

    labels: list[str] = []
    stored_labels = getattr(tool_state, "pull_request_labels", None)
    if stored_labels:
        labels = list(stored_labels)
    pr_body = tool_state.pull_request_body_cached
    evaluation = evaluate_ui_proof(
        settings=settings,
        changed_paths=_changed_paths_for_ui_proof(ctx),
        head_sha=head_sha,
        pr_body=pr_body,
        comment_bodies=tool_state.pull_request_comment_bodies,
        labels=labels,
    )
    findings = ui_proof_findings_for_run(evaluation, settings=settings)
    tool_state.ui_proof_evaluation = replace(evaluation, gate_findings=tuple(findings))
    return findings


__all__ = ["ensure_ui_proof_evaluated", "record_ui_proof_comment_sources"]
