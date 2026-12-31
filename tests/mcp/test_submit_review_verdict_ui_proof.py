"""Blocking uiProof rows reach the same approve gate as policy (#ui-proof)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from tests.support.repo_config import write_repo_config
from tests.support.tool_context import bind_review_publication_scope

from mergecraft.mcp.context import PayloadEvent, RepoIdentity, ResolvedPayload, ToolContext
from mergecraft.mcp.tool_state import init_tool_state, primary_repo_state
from mergecraft.modes import compute_modes
from mergecraft.utils.github import GitHubClient

if TYPE_CHECKING:
    from pathlib import Path

_REJECTION_APPROVE_BLOCKER = "approve_with_confirmed_blocker"
_HEAD = "c" * 40


def _ctx(tmp_path: Path) -> ToolContext:
    write_repo_config(
        tmp_path,
        extra_yaml=(
            "uiProof:\n"
            "  enabled: true\n"
            "  severity: blocking\n"
            "  paths:\n"
            "    - '**/*.tsx'\n"
        ),
    )
    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    primary = primary_repo_state(state)
    primary.checkout_sha = _HEAD
    primary.full_changed_paths = ["src/App.tsx"]
    return ToolContext(
        agent_id="claude",
        repo=RepoIdentity(owner="acme", name="demo"),
        payload=ResolvedPayload(
            event=PayloadEvent(trigger="pull_request", issue_number=7, is_pr=True),
            shell="restricted",
        ),
        github=GitHubClient(token=""),
        github_installation_token="",
        git_token="",
        api_token="",
        modes=compute_modes("claude"),
        tool_state=state,
        mcp_server_url="",
        tmpdir=str(tmp_path),
        pr_approve_enabled=True,
        trust_tier="trusted",
    )


async def _submit(ctx: ToolContext, payload: dict[str, Any]) -> Any:
    from mergecraft.mcp.verdict import submit_review_verdict_tool

    return await submit_review_verdict_tool(ctx).execute(payload)


@pytest.mark.asyncio
async def test_blocking_ui_proof_turns_approve_into_request_changes(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    state = ctx.tool_state
    state.pull_request_body_cached = "No visual proof."
    bind_review_publication_scope(ctx, pr_number=7, checkout_sha=_HEAD)

    result = await _submit(
        ctx,
        {"verdict": "approve", "summary": "LGTM.", "findings": []},
    )

    assert result.is_error is False, result.content[0]["text"]
    submission = state.terminal_submission
    assert submission is not None
    assert submission.verdict == "request_changes"
    assert any("visual proof" in item.body for item in submission.findings)


@pytest.mark.asyncio
async def test_blocking_ui_proof_rejects_direct_approve_publication(tmp_path: Path) -> None:
    from mergecraft.mcp.review import create_pull_request_review_tool

    ctx = _ctx(tmp_path)
    ctx.tool_state.pull_request_body_cached = "No visual proof."
    bind_review_publication_scope(ctx, pr_number=7, checkout_sha=_HEAD)
    ctx.tool_state.pr_number = 7

    result = await create_pull_request_review_tool(ctx).execute(
        {"pull_number": 7, "body": "Looks good.", "approved": True},
    )

    assert result.is_error is True
    assert _REJECTION_APPROVE_BLOCKER in result.content[0]["text"]
    assert ctx.tool_state.terminal_submission is None
