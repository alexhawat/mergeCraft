"""A fallback attempt must start clean, and keep only the run's budget.

``prepare_chain_attempt`` already dropped the previous attempt's terminal
submission and evidence packet, but the four collections a reviewer's verdict
and verifier tools write — ``agent_findings``, ``confirmed_findings``,
``withdrawn_fingerprints`` and ``verified_ids`` — survived into the next model's
run and were published as its findings (audit §H1). These tests drive the real
``run_with_model_chain`` loop so the assertion is about the attempt boundary,
not about a helper called by hand.

Usage and the tool-call audit trail are run-level and must survive a fallback;
the pair of unmarked tests below pins that side of the contract.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from mergecraft.agents.resolution.chain import (
    prepare_chain_attempt,
    run_with_model_chain,
)
from mergecraft.agents.shared import AgentResult
from mergecraft.config.settings import RepoSettings
from mergecraft.mcp.tool_state import ToolState, init_tool_state

if TYPE_CHECKING:
    from pathlib import Path


def _settings(*models: str) -> RepoSettings:
    return RepoSettings.model_validate({"models": list(models)})


def _state(tmp_path: Path) -> ToolState:
    return init_tool_state(owner="acme", name="demo", dir=str(tmp_path))


def _record_attempt_one(state: ToolState, *, mode: str = "Review") -> None:
    """Leave behind what a failed attempt's tools write before the fallback."""
    state.agent_findings.append({"fingerprint": "fp-attempt1", "severity": "Critical"})
    state.confirmed_findings.append({"fingerprint": "fp-attempt1-confirmed"})
    state.withdrawn_fingerprints.add("fp-dropped-by-attempt1-judge")
    state.verified_ids.add("analyzer-hit-1")
    state.selected_mode = mode
    state.review_phase = "submit"


@pytest.mark.xfail(reason="green after W2", strict=True)
@pytest.mark.asyncio
async def test_fallback_attempt_starts_with_empty_findings_state(tmp_path: Path) -> None:
    """The second model sees no finding, confirmation, withdrawal or verification."""
    state = _state(tmp_path)
    seen: dict[str, Any] = {}

    async def run_once(slug: str) -> AgentResult:
        if slug == "anthropic/claude-opus-4-8":
            _record_attempt_one(state)
            return AgentResult(
                success=False,
                error="API Error: 429 rate limit",
                metadata={"retryable": True},
            )
        seen["slug"] = slug
        seen["agent_findings"] = list(state.agent_findings)
        seen["confirmed_findings"] = list(state.confirmed_findings)
        seen["withdrawn_fingerprints"] = set(state.withdrawn_fingerprints)
        seen["verified_ids"] = set(state.verified_ids)
        return AgentResult(success=True, terminal_submission_received=True)

    winner, result = await run_with_model_chain(
        settings=_settings("anthropic/claude-opus-4-8", "openai/gpt-5.3-codex"),
        run_once=run_once,
        tool_state=state,
    )

    assert result.success is True
    assert winner == "openai/gpt-5.3-codex"
    assert seen["slug"] == "openai/gpt-5.3-codex"
    assert seen["agent_findings"] == []
    assert seen["confirmed_findings"] == []
    assert seen["withdrawn_fingerprints"] == set()
    assert seen["verified_ids"] == set()


@pytest.mark.xfail(reason="green after W2", strict=True)
@pytest.mark.asyncio
async def test_tail_retry_of_the_same_slug_starts_clean(tmp_path: Path) -> None:
    """The chain's retry of one slug is a new attempt, not a continuation."""
    state = _state(tmp_path)
    attempts: list[dict[str, Any]] = []

    async def run_once(slug: str) -> AgentResult:
        attempts.append(
            {
                "slug": slug,
                "agent_findings": list(state.agent_findings),
                "withdrawn_fingerprints": set(state.withdrawn_fingerprints),
            }
        )
        if len(attempts) == 1:
            _record_attempt_one(state)
            return AgentResult(
                success=False, error="API Error: 429 rate limit", metadata={"retryable": True}
            )
        return AgentResult(success=True, terminal_submission_received=True)

    winner, result = await run_with_model_chain(
        settings=_settings("anthropic/claude-opus-4-8"),
        run_once=run_once,
        tool_state=state,
    )

    assert result.success is True
    assert winner == "anthropic/claude-opus-4-8"
    assert len(attempts) == 2, attempts
    assert attempts[1]["agent_findings"] == []
    assert attempts[1]["withdrawn_fingerprints"] == set()


@pytest.mark.xfail(reason="green after W2", strict=True)
@pytest.mark.asyncio
async def test_second_attempt_may_select_a_mode(tmp_path: Path) -> None:
    """Mode selection is per attempt; the failed attempt's choice is not final."""
    state = _state(tmp_path)
    seen: dict[str, Any] = {}

    async def run_once(slug: str) -> AgentResult:
        if slug == "anthropic/claude-opus-4-8":
            _record_attempt_one(state, mode="Review")
            return AgentResult(
                success=False, error="API Error: 429 rate limit", metadata={"retryable": True}
            )
        seen["selected_mode"] = state.selected_mode
        seen["review_phase"] = state.review_phase
        return AgentResult(success=True, terminal_submission_received=True)

    await run_with_model_chain(
        settings=_settings("anthropic/claude-opus-4-8", "openai/gpt-5.3-codex"),
        run_once=run_once,
        tool_state=state,
    )

    assert seen["selected_mode"] is None, "select_mode refuses once a mode is set"
    assert seen["review_phase"] == "", "a submit phase from the failed attempt blocks the retry"


@pytest.mark.asyncio
async def test_usage_and_tool_calls_survive_a_fallback(tmp_path: Path) -> None:
    """Characterisation: budget and the audit trail are run-level, not per attempt."""
    state = _state(tmp_path)
    usage = object()
    call = object()
    seen: dict[str, Any] = {}

    async def run_once(slug: str) -> AgentResult:
        if slug == "anthropic/claude-opus-4-8":
            state.usage_entries.append(usage)
            state.tool_calls.append(call)
            _record_attempt_one(state)
            return AgentResult(success=False, error="API error 429", metadata={"retryable": True})
        seen["usage_entries"] = list(state.usage_entries)
        seen["tool_calls"] = list(state.tool_calls)
        return AgentResult(success=True, terminal_submission_received=True)

    await run_with_model_chain(
        settings=_settings("anthropic/claude-opus-4-8", "openai/gpt-5.3-codex"),
        run_once=run_once,
        tool_state=state,
    )

    assert seen["usage_entries"] == [usage]
    assert seen["tool_calls"] == [call]
    assert state.usage_entries == [usage]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("terminal_submission", object()),
        ("terminal_submission_conflict", True),
        ("prepared_run_packet", object()),
        ("driver_reports_reads", True),
    ],
)
def test_prepare_chain_attempt_still_drops_the_prepared_packet(
    tmp_path: Path, field: str, value: Any
) -> None:
    """Characterisation: the existing four resets must not regress."""
    state = _state(tmp_path)
    setattr(state, field, value)

    prepare_chain_attempt(state, 1)

    fresh = ToolState(repos={}, primary_repo_key="")
    assert getattr(state, field) == getattr(fresh, field), f"{field} survived the attempt reset"
