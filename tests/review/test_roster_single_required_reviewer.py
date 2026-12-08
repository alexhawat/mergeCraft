"""A required secondary reviewer must record its run, however many are required.

The audit's §G2 observation: with exactly one required secondary reviewer whose
agent returned without recording, the roster read clean (``require_recorded_run``
was ``len(pending) > 1``); with two such reviewers it failed as it should.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from mergecraft.agents.registry import ResolvedAgentModel
from mergecraft.agents.shared import AgentResult, AgentRunContext
from mergecraft.config.settings import load_repo_settings
from mergecraft.mcp.context import PayloadEvent, RepoIdentity, ResolvedPayload, ToolContext
from mergecraft.mcp.tool_state import init_tool_state, record_reviewer_dispatch_run
from mergecraft.review.roster_execution import (
    RosterExecutionSummary,
    apply_roster_failure,
    run_pending_roster_reviewers,
)
from mergecraft.utils.github import GitHubClient
from mergecraft.utils.instructions import ResolvedInstructions
from tests.agents.conftest import make_agent_run_context
from tests.cli.support_agent_roster import two_reviewer_config, write_config

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.mcp.tool_state import ToolState


class _SilentAgent:
    """A reviewer that exits successfully without recording anything."""

    name = "opencode"

    async def install(self) -> None:
        return None

    async def run(self, ctx: AgentRunContext) -> AgentResult:
        del ctx
        return AgentResult(success=True, output="")


class _RecordingAgent:
    """A reviewer that records its run, as a real secondary reviewer does."""

    name = "opencode"

    async def install(self) -> None:
        return None

    async def run(self, ctx: AgentRunContext) -> AgentResult:
        record_reviewer_dispatch_run(
            ctx.tool_state,
            agent_id="reviewer2",
            findings=[{"path": "a.py", "body": "from secondary", "severity": "Minor", "line": 1}],
            model_slug=ctx.resolved_model,
        )
        return AgentResult(success=True, output="ok")


def _patch_roster(monkeypatch: pytest.MonkeyPatch, agent: Any) -> None:
    """Bind the roster's collaborators to one scripted secondary reviewer."""

    def _resolved(binding: Any, **kwargs: Any) -> ResolvedAgentModel:
        del kwargs
        slug = binding.model_chain[0] if binding.model_chain else "mock/model"
        return ResolvedAgentModel(
            requested_model=slug,
            executed_model=slug,
            recorded_model=slug,
            dispatched_model=slug,
        )

    monkeypatch.setattr(
        "mergecraft.review.roster_execution.resolve_runtime_agent",
        lambda **kwargs: agent,
    )
    monkeypatch.setattr(
        "mergecraft.review.roster_execution.credential_status_for_slug",
        lambda *args, **kwargs: type("S", (), {"available": True})(),
    )
    monkeypatch.setattr(
        "mergecraft.review.roster_execution.resolve_model",
        lambda slug, respect_env_override=False: slug,
    )
    monkeypatch.setattr("mergecraft.agents.registry.resolve_agent_model", _resolved)
    monkeypatch.setattr(
        "mergecraft.utils.instructions.resolve_instructions",
        lambda **kwargs: ResolvedInstructions(system="test", user="review"),
    )
    monkeypatch.setattr(
        "mergecraft.review.roster_execution.subagent_denied_tool_names",
        lambda *args, **kwargs: [],
    )
    monkeypatch.setattr(
        "mergecraft.review.roster_execution.verifier_denied_tool_names",
        lambda *args, **kwargs: [],
    )


def _config(*, reviewers: int) -> str:
    body = two_reviewer_config()
    if reviewers > 1:
        body = body.replace(
            "\nagents:",
            "\nagents:\n  reviewer3:\n    role: reviewer\n    modelChain:\n      - openai/gpt-5.3-codex",
        )
    return f"{body}\nreview:\n  rosterRequired: all\n"


async def _run_roster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, agent: Any, *, reviewers: int = 1
) -> tuple[RosterExecutionSummary, ToolState]:
    """Run the real roster dispatch against a scripted reviewer, offline."""
    write_config(tmp_path, _config(reviewers=reviewers))
    tool_state = init_tool_state(owner="local", name="demo", dir=str(tmp_path))
    tool_context = ToolContext(
        agent_id="opencode",
        repo=RepoIdentity(owner="local", name="demo"),
        payload=ResolvedPayload(event=PayloadEvent(trigger="unknown"), shell="disabled"),
        github=GitHubClient(token=""),
        github_installation_token="",
        git_token="",
        api_token="",
        modes=(),
        tool_state=tool_state,
        mcp_server_url="http://127.0.0.1:9/mcp/reviewer",
        tmpdir=str(tmp_path / "scratch"),
        trust_tier="trusted",
    )
    settings = load_repo_settings(root=tmp_path)
    base_ctx = make_agent_run_context(
        tmp_path / "scratch", resolved_model="anthropic/claude-sonnet"
    )
    base_ctx = AgentRunContext(
        payload=base_ctx.payload,
        mcp_server_url=tool_context.mcp_server_url,
        mcp_auth_token="",
        tmpdir=str(tmp_path / "scratch"),
        subagent_denied_tools=(),
        instructions=base_ctx.instructions,
        tool_state=tool_state,
        api_token="",
        resolved_model="anthropic/claude-sonnet",
    )
    _patch_roster(monkeypatch, agent)
    summary = await run_pending_roster_reviewers(
        tool_context=tool_context,
        base_run_ctx=base_ctx,
        settings=settings,
        payload={"event": {"trigger": "unknown"}},
        repo_root=tmp_path,
        per_reviewer_timeout_s=30.0,
    )
    return summary, tool_state


@pytest.mark.xfail(reason="green after W4", strict=True)
@pytest.mark.asyncio
async def test_one_silent_required_reviewer_fails_the_roster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One required secondary that records nothing blocks the run."""
    summary, _state = await _run_roster(tmp_path, monkeypatch, _SilentAgent())

    assert summary.hard_error is not None
    assert "finished without recording its outcome" in summary.hard_error
    assert apply_roster_failure(AgentResult(success=True), summary).success is False


@pytest.mark.asyncio
async def test_two_silent_required_reviewers_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: two silent required reviewers already fail — both are named."""
    summary, _state = await _run_roster(tmp_path, monkeypatch, _SilentAgent(), reviewers=2)

    assert summary.hard_error is not None
    assert "'reviewer2'" in summary.hard_error
    assert "'reviewer3'" in summary.hard_error


@pytest.mark.asyncio
async def test_one_reviewer_that_records_is_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: a reviewer that records its run keeps the roster clean."""
    summary, state = await _run_roster(tmp_path, monkeypatch, _RecordingAgent())

    assert summary.hard_error is None
    assert "reviewer2" in {run.agent_id for run in state.reviewer_dispatch_runs}
