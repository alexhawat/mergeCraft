"""A modeless chain winner is not a pass.

The audit's §G1 case 2: a run in which the model selected no mode survived the
real dispatch path and read ``passed`` (exit ``0``), so its approval check could
read ``success``. The chain tail returns an attempt judged unusable — a success
with no accepted verdict — unchanged.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mergecraft.agents.resolution.chain import run_with_model_chain
from mergecraft.agents.shared import AgentResult
from mergecraft.config.settings import RepoSettings
from mergecraft.mcp.tool_state import ToolState
from mergecraft.review.outcome_resolution import OutcomeInputs, resolve_run_outcome
from mergecraft.run_outcome import RunOutcome, exit_code_for_outcome

MODEL = "anthropic/claude-sonnet"


def _settings() -> RepoSettings:
    return RepoSettings.model_validate({"models": [MODEL]})


def _state(tmp_path: Path) -> ToolState:
    from mergecraft.mcp.tool_state import init_tool_state

    return init_tool_state(owner="acme", name="demo", dir=str(tmp_path))


def _drive(state: ToolState, *, mode: str | None) -> AgentResult:
    """Run a one-entry chain whose attempt leaves the run in ``mode``."""

    async def run_once(_slug: str) -> AgentResult:
        state.selected_mode = mode
        return AgentResult(success=True, output="done")

    import asyncio

    async def _walk() -> AgentResult:
        _slug, result = await run_with_model_chain(
            settings=_settings(), run_once=run_once, tool_state=state
        )
        return result

    return asyncio.run(_walk())


@pytest.mark.xfail(reason="green after W6", strict=True)
def test_modeless_success_at_chain_tail_is_inconclusive(tmp_path: Path) -> None:
    """The tail returns the unusable winner with its reason, and the run is inconclusive."""
    result = _drive(_state(tmp_path), mode=None)

    assert result.success is True
    assert (result.metadata or {}).get("unusable_winner") == "no_terminal_verdict"

    outcome, reason = resolve_run_outcome(OutcomeInputs(result=result, mode=None))
    assert outcome is RunOutcome.inconclusive
    assert reason is not None
    assert "no_terminal_verdict" in reason
    assert exit_code_for_outcome(outcome) == 20


def test_plan_mode_is_still_a_usable_winner(tmp_path: Path) -> None:
    """Plan mode is a deliberate choice, not an unusable winner."""
    result = _drive(_state(tmp_path), mode="Plan")

    assert (result.metadata or {}).get("unusable_winner") is None
    outcome, _reason = resolve_run_outcome(OutcomeInputs(result=result, mode="Plan"))
    assert outcome is RunOutcome.passed


def test_review_without_verdict_is_still_inconclusive(tmp_path: Path) -> None:
    """Control: a Review-mode success with no verdict already reads inconclusive."""
    result = _drive(_state(tmp_path), mode="Review")

    outcome, _reason = resolve_run_outcome(OutcomeInputs(result=result, mode="Review"))
    assert outcome is RunOutcome.inconclusive
