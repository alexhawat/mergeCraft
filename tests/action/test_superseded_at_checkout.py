"""A run whose pull request moves before checkout ends as superseded (#1704).

The pre-dispatch gate skips a run whose pull request has already moved past the
head it was started for. The pull request can still move before the agent (or a
fallback agent) calls ``checkout_pr``, which then refuses the newer head. These
tests pin that the orchestrator turns that refusal into the same superseded skip,
bound to the run's own commit, and that a run which did check out keeps its outcome.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from tests.ci.test_red_green_skip_paths import (  # noqa: F401 - ``phases`` is a fixture
    HEAD_SHA,
    _BaseScm,
    _run_ctx,
    phases,
)

import mergecraft.main as main_mod
from mergecraft.action import review_policy
from mergecraft.action.review_policy import _superseded_at_checkout
from mergecraft.agents.shared import AgentResult
from mergecraft.mcp.tool_state import primary_repo_state
from mergecraft.review_policy.same_head_review import superseded_head_decision

if TYPE_CHECKING:
    from pathlib import Path

NEWER = "c" * 40


def _record_refusal(ctx: Any) -> None:
    ctx.tool_state.superseded_at_checkout = superseded_head_decision(
        head_sha=HEAD_SHA, live_sha=NEWER
    )


def test_a_refused_checkout_becomes_the_superseded_skip(tmp_path: Path) -> None:
    ctx = _run_ctx(tmp_path, _BaseScm())
    _record_refusal(ctx)

    skipped = _superseded_at_checkout(ctx)

    assert skipped is not None
    assert HEAD_SHA[:12] in skipped.reason
    assert NEWER[:12] in skipped.reason
    assert ctx.tool_state.triage is ctx.tool_state.superseded_at_checkout
    assert ctx.tool_state.triage.recognizer == "supersededHead"


def test_a_run_that_checked_out_keeps_its_outcome(tmp_path: Path) -> None:
    """A fallback refused after an earlier checkout: that commit was the run's own."""
    ctx = _run_ctx(tmp_path, _BaseScm())
    _record_refusal(ctx)
    primary_repo_state(ctx.tool_state).checkout_sha = HEAD_SHA

    assert _superseded_at_checkout(ctx) is None
    assert ctx.tool_state.triage is None


def test_no_refusal_leaves_the_run_alone(tmp_path: Path) -> None:
    ctx = _run_ctx(tmp_path, _BaseScm())

    assert _superseded_at_checkout(ctx) is None
    assert ctx.tool_state.triage is None


async def _review_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, refused: bool
) -> tuple[Any, Any, AgentResult, list[object]]:
    """Drive the real ``_run_review_after_analyze`` with the agent stubbed."""
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request_target")
    ctx = _run_ctx(tmp_path, _BaseScm())
    agent_result = AgentResult(success=False)
    roster_calls: list[object] = []

    async def _none(*args: Any, **kwargs: Any) -> None:
        return None

    async def _agent(run: Any) -> AgentResult:
        if refused:
            _record_refusal(run)
        return agent_result

    async def _roster(run: Any) -> None:
        roster_calls.append(run)

    monkeypatch.setattr(review_policy, "_superseded_head_gate", _none)
    monkeypatch.setattr(review_policy, "_same_head_skip_gate", _none)
    monkeypatch.setattr(main_mod, "_resolve_run_risk_grade", _none)
    monkeypatch.setattr(main_mod, "_dispatch_agent_with_deadline", _agent)
    monkeypatch.setattr(main_mod, "_run_server_roster_reviewers_if_needed", _roster)
    monkeypatch.setattr(main_mod, "apply_roster_failure", lambda result, roster: result)

    result = await main_mod._run_review_after_analyze(ctx)
    return ctx, result, agent_result, roster_calls


@pytest.mark.asyncio
@pytest.mark.usefixtures("phases")
async def test_the_review_stage_ends_superseded_after_a_refused_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, result, _agent_result, roster_calls = await _review_stage(
        tmp_path, monkeypatch, refused=True
    )

    assert isinstance(result, main_mod.SkipAgentReview)
    assert NEWER[:12] in result.reason
    assert ctx.tool_state.triage.recognizer == "supersededHead"
    # The skip is bound to the commit the run was started for, never the newer one.
    assert primary_repo_state(ctx.tool_state).checkout_sha == HEAD_SHA
    assert roster_calls == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("phases")
async def test_the_review_stage_keeps_the_agent_result_without_a_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, result, agent_result, roster_calls = await _review_stage(
        tmp_path, monkeypatch, refused=False
    )

    assert result is agent_result
    assert ctx.tool_state.triage is None
    assert len(roster_calls) == 1
