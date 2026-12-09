"""Bound secondary reviewers walk their chain under one deadline (D7, D8, D9).

The roster executor picks a bound position by index, takes the per-target lock
around its attempt and records the running position. The fixture is my-ci's
image test translated to the native mechanism: three reviewers in an ``after:``
chain, one scripted agent, and a per-position key.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest

from mergecraft.agents.shared import AgentResult, AgentUsage
from mergecraft.config.settings import load_repo_settings
from mergecraft.mcp.context import ToolContext
from mergecraft.utils.run_bounds import BudgetExhausted
from tests.cli.support_agent_roster import write_config
from tests.support.slot_roster import (
    SECONDARY_ID,
    SLOT_SOURCES,
    SLOT_VALUES,
    THIRD_ID,
    A,
    B,
    C,
    RecordingSlotAgent,
    install_slot_fakes,
    make_slot_base_context,
    make_slot_tool_context,
    recording_agent_id,
    slot_config,
    slot_target,
)

_POSITION_DELAY_S = 0.35
_SHARED_DEADLINE_S = 0.5
_QUEUED_DEADLINE_S = 0.2
_QUEUED_LOCK_HOLD_S = 0.3
_CONTENTION_WAIT_S = 5.0
_PER_ATTEMPT_TOKENS = 15
_PER_ATTEMPT_COST_USD = 0.01


class _SignallingLock(asyncio.Lock):
    """A target lock that signals when another attempt is queued behind it."""

    def __init__(self) -> None:
        super().__init__()
        self.contended = asyncio.Event()

    async def acquire(self) -> bool:
        if self.locked():
            self.contended.set()
        return await super().acquire()


def _usage() -> AgentUsage:
    return AgentUsage(
        agent="opencode",
        input_tokens=10,
        output_tokens=5,
        cost_usd=_PER_ATTEMPT_COST_USD,
    )


def _set_sources(monkeypatch: pytest.MonkeyPatch, *, omit: tuple[str, ...] = ()) -> None:
    for source, value in SLOT_VALUES.items():
        if source in omit:
            monkeypatch.delenv(source, raising=False)
        else:
            monkeypatch.setenv(source, value)


async def _run_roster(
    tmp_path: Path,
    tool_context: ToolContext,
    settings: Any,
    *,
    per_reviewer_timeout_s: float = 30.0,
) -> Any:
    from mergecraft.review.roster_execution import run_pending_roster_reviewers

    base_ctx = make_slot_base_context(
        tmp_path, tool_context.tool_state, tracker=tool_context.budget_tracker
    )
    return await run_pending_roster_reviewers(
        tool_context=tool_context,
        base_run_ctx=base_ctx,
        settings=settings,
        payload={"event": {"trigger": "unknown"}},
        repo_root=tmp_path,
        per_reviewer_timeout_s=per_reviewer_timeout_s,
    )


@pytest.mark.asyncio
async def test_retryable_failures_walk_the_bound_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """reviewer-2 walks A, B, C; reviewer-3 then runs C with its own key."""
    write_config(tmp_path, slot_config())
    monkeypatch.chdir(tmp_path)
    _set_sources(monkeypatch)
    settings = load_repo_settings(root=tmp_path, load_learnings_files=False)
    tool_context = make_slot_tool_context(tmp_path)

    def result_for(_agent_id: str | None, slug: str, _ctx: Any) -> AgentResult:
        return AgentResult(
            success=slug == C,
            error=None if slug == C else "scripted retryable provider failure",
            metadata={"retryable": True},
            usage=_usage(),
        )

    agent = RecordingSlotAgent(settings, result_for=result_for)
    install_slot_fakes(monkeypatch, agent)
    summary = await _run_roster(tmp_path, tool_context, settings)

    assert summary.hard_error is None
    assert agent.attempts == [
        (A, SLOT_VALUES[SLOT_SOURCES[0]]),
        (B, SLOT_VALUES[SLOT_SOURCES[1]]),
        (C, SLOT_VALUES[SLOT_SOURCES[2]]),
        (C, SLOT_VALUES[SLOT_SOURCES[0]]),
    ]


@pytest.mark.asyncio
async def test_a_non_retryable_failure_does_not_advance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A non-retryable failure at the first position is the required reviewer's error."""
    write_config(tmp_path, slot_config())
    monkeypatch.chdir(tmp_path)
    _set_sources(monkeypatch)
    settings = load_repo_settings(root=tmp_path, load_learnings_files=False)
    tool_context = make_slot_tool_context(tmp_path)

    def result_for(agent_id: str | None, _slug: str, _ctx: Any) -> AgentResult:
        if agent_id == SECONDARY_ID:
            return AgentResult(
                success=False,
                error="scripted non-retryable provider failure",
                metadata={"retryable": False},
            )
        return AgentResult(success=True, terminal_submission_received=True)

    agent = RecordingSlotAgent(settings, result_for=result_for)
    install_slot_fakes(monkeypatch, agent)
    summary = await _run_roster(tmp_path, tool_context, settings)

    assert [slug for slug, _value in agent.attempts] == [A, C]
    assert summary.hard_error is not None
    assert SECONDARY_ID in summary.hard_error


@pytest.mark.asyncio
async def test_every_attempt_is_charged_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tokens, cost and usage rows equal the per-attempt usage times the attempts."""
    write_config(tmp_path, slot_config())
    monkeypatch.chdir(tmp_path)
    _set_sources(monkeypatch)
    settings = load_repo_settings(root=tmp_path, load_learnings_files=False)
    tool_context = make_slot_tool_context(tmp_path)

    def result_for(_agent_id: str | None, slug: str, _ctx: Any) -> AgentResult:
        return AgentResult(
            success=slug == C,
            error=None if slug == C else "scripted retryable provider failure",
            metadata={"retryable": True},
            usage=_usage(),
        )

    agent = RecordingSlotAgent(settings, result_for=result_for)
    install_slot_fakes(monkeypatch, agent)
    await _run_roster(tmp_path, tool_context, settings)

    tracker = tool_context.budget_tracker
    assert tracker is not None
    assert len(agent.attempts) == 4
    assert tracker.tokens_used == _PER_ATTEMPT_TOKENS * len(agent.attempts)
    assert tracker.cost_used == pytest.approx(_PER_ATTEMPT_COST_USD * len(agent.attempts))
    assert len(tool_context.tool_state.usage_entries) == len(agent.attempts)


@pytest.mark.asyncio
async def test_no_advance_after_a_finding_was_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A finding stored during a failed attempt is the reviewer's answer, not a backup."""
    write_config(tmp_path, slot_config())
    monkeypatch.chdir(tmp_path)
    _set_sources(monkeypatch)
    settings = load_repo_settings(root=tmp_path, load_learnings_files=False)
    tool_context = make_slot_tool_context(tmp_path)

    def result_for(agent_id: str | None, _slug: str, ctx: Any) -> AgentResult:
        if agent_id == SECONDARY_ID:
            ctx.tool_state.agent_findings.append(
                {
                    "path": "a.py",
                    "body": "stored before failing",
                    "severity": "Minor",
                    "line": 1,
                    "fingerprint": "scripted-finding",
                }
            )
            return AgentResult(
                success=False,
                error="scripted retryable provider failure",
                metadata={"retryable": True},
            )
        return AgentResult(success=True, terminal_submission_received=True)

    agent = RecordingSlotAgent(settings, result_for=result_for)
    install_slot_fakes(monkeypatch, agent)
    await _run_roster(tmp_path, tool_context, settings)

    slugs = [slug for slug, _value in agent.attempts]
    assert A in slugs
    assert B not in slugs, "a stored finding must stop the chain walk"


@pytest.mark.asyncio
async def test_no_advance_once_the_budget_is_exhausted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An attempt whose charge exhausts the run budget is not followed by a backup."""
    write_config(tmp_path, slot_config())
    monkeypatch.chdir(tmp_path)
    _set_sources(monkeypatch)
    settings = load_repo_settings(root=tmp_path, load_learnings_files=False)
    tool_context = make_slot_tool_context(tmp_path)

    def result_for(_agent_id: str | None, _slug: str, ctx: Any) -> AgentResult:
        # Native final-usage charging is advisory, so a large aggregate usage never
        # raises; the tracker records the exhaustion a streamed step or tool call
        # trips, and the roster stops before opening the next position.
        if ctx.budget_tracker is not None:
            ctx.budget_tracker.last_exhausted = BudgetExhausted("token", "scripted exhaustion")
        return AgentResult(
            success=False,
            error="scripted retryable provider failure",
            metadata={"retryable": True},
        )

    agent = RecordingSlotAgent(settings, result_for=result_for)
    install_slot_fakes(monkeypatch, agent)
    await _run_roster(tmp_path, tool_context, settings)

    assert [slug for slug, _value in agent.attempts] == [A]


@pytest.mark.asyncio
async def test_positions_share_one_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two positions each under their own cap still time out under one shared deadline."""
    write_config(
        tmp_path,
        slot_config(second_chain=(A, B), second_sources=(SLOT_SOURCES[0], SLOT_SOURCES[1])),
    )
    monkeypatch.chdir(tmp_path)
    _set_sources(monkeypatch)
    settings = load_repo_settings(root=tmp_path, load_learnings_files=False)
    tool_context = make_slot_tool_context(tmp_path)

    async def slow_result(_agent_id: str | None, _slug: str, _ctx: Any) -> AgentResult:
        await asyncio.sleep(_POSITION_DELAY_S)
        return AgentResult(
            success=False,
            error="scripted retryable provider failure",
            metadata={"retryable": True},
        )

    class _SlowAgent(RecordingSlotAgent):
        async def run(self, ctx: Any) -> AgentResult:
            agent_id = recording_agent_id(ctx.instructions)
            slug = ctx.resolved_model or ""
            self.attempts.append((slug, None))
            return await slow_result(agent_id, slug, ctx)

    agent = _SlowAgent(settings)
    install_slot_fakes(monkeypatch, agent)
    await _run_roster(tmp_path, tool_context, settings, per_reviewer_timeout_s=_SHARED_DEADLINE_S)

    assert "timed out" in tool_context.tool_state.reviewer_dispatch_errors.get(SECONDARY_ID, "")


@pytest.mark.asyncio
async def test_a_contended_target_lock_counts_toward_the_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bound reviewer queued behind a held target lock times out, never runs.

    The lock wait is part of the reviewer's one deadline: a peer that spends the
    budget waiting for the target must not get the full pre-wait remainder once
    it finally holds the lock.
    """
    write_config(
        tmp_path,
        slot_config(second_chain=(A,), second_sources=(SLOT_SOURCES[0],)),
    )
    monkeypatch.chdir(tmp_path)
    _set_sources(monkeypatch)
    settings = load_repo_settings(root=tmp_path, load_learnings_files=False)
    tool_context = make_slot_tool_context(tmp_path)
    target = slot_target(A, settings)
    lock = _SignallingLock()
    tool_context.tool_state.slot_credential_locks[target] = lock

    agent = RecordingSlotAgent(settings)
    install_slot_fakes(monkeypatch, agent)

    await lock.acquire()
    try:
        task = asyncio.create_task(
            _run_roster(
                tmp_path,
                tool_context,
                settings,
                per_reviewer_timeout_s=_QUEUED_DEADLINE_S,
            )
        )
        # Release only after the reviewer has actually queued on the lock, so
        # the hold below is spent entirely on its wait. A busy machine can
        # delay its arrival but never shortens that measured wait.
        await asyncio.wait_for(lock.contended.wait(), timeout=_CONTENTION_WAIT_S)
        await asyncio.sleep(_QUEUED_LOCK_HOLD_S)
    finally:
        lock.release()
    await task

    reason = tool_context.tool_state.reviewer_dispatch_errors.get(SECONDARY_ID, "")
    assert "timed out" in reason, "the lock wait was not counted toward the deadline"
    slugs = [slug for slug, _value in agent.attempts]
    assert A not in slugs, "the queued attempt ran after spending its budget on the lock"
    assert slugs == [C], "the later reviewer should still run after the queued one timed out"


@pytest.mark.asyncio
async def test_peers_with_the_same_target_do_not_overlap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two peers on one provider target take the same lock; their attempts serialize."""
    from mergecraft.mcp.tool_state import record_reviewer_dispatch_run

    write_config(
        tmp_path,
        slot_config(
            second_chain=(A,),
            second_sources=(SLOT_SOURCES[0],),
            third_chain=(A,),
            third_sources=(SLOT_SOURCES[1],),
            second_after="reviewer",
            third_after="reviewer",
        ),
    )
    monkeypatch.chdir(tmp_path)
    _set_sources(monkeypatch)
    settings = load_repo_settings(root=tmp_path, load_learnings_files=False)
    tool_context = make_slot_tool_context(tmp_path)

    class _OverlapAgent(RecordingSlotAgent):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self.order: list[str] = []

        async def run(self, ctx: Any) -> AgentResult:
            agent_id = recording_agent_id(ctx.instructions) or ""
            slug = ctx.resolved_model or ""
            target = slot_target(slug, self._settings)
            self.order.append(f"start:{os.environ.get(target)}")
            await asyncio.sleep(0)
            self.order.append(f"end:{os.environ.get(target)}")
            record_reviewer_dispatch_run(
                ctx.tool_state,
                agent_id=agent_id,
                findings=[],
                model_slug=ctx.resolved_model,
            )
            return AgentResult(success=True, terminal_submission_received=True)

    agent = _OverlapAgent(settings)
    install_slot_fakes(monkeypatch, agent)
    summary = await _run_roster(tmp_path, tool_context, settings)

    assert summary.hard_error is None
    kinds = [entry.split(":", 1)[0] for entry in agent.order]
    assert kinds == ["start", "end", "start", "end"], "peers on one target overlapped"


@pytest.mark.asyncio
async def test_an_unset_position_is_skipped_and_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bound position whose variable is unset never runs, and the run names it."""
    missing = "REVIEW_KEY_MISSING"
    write_config(
        tmp_path,
        slot_config(
            second_chain=(A,),
            second_sources=(missing,),
        ),
    )
    monkeypatch.chdir(tmp_path)
    _set_sources(monkeypatch, omit=(missing,))
    settings = load_repo_settings(root=tmp_path, load_learnings_files=False)
    tool_context = make_slot_tool_context(tmp_path)

    def result_for(_agent_id: str | None, slug: str, _ctx: Any) -> AgentResult:
        if slug == C:
            return AgentResult(success=True, terminal_submission_received=True)
        return AgentResult(success=False, error="scripted", metadata={"retryable": True})

    agent = RecordingSlotAgent(settings, result_for=result_for)
    install_slot_fakes(monkeypatch, agent)
    summary = await _run_roster(tmp_path, tool_context, settings)

    slugs = [slug for slug, _value in agent.attempts]
    assert A not in slugs, "an unset position must not be attempted"
    assert C in slugs, "a later reviewer with a set variable must still run"
    reported = " ".join(
        [
            summary.hard_error or "",
            *tool_context.tool_state.reviewer_dispatch_errors.values(),
        ]
    )
    assert missing.lower() in reported.lower()


def test_bound_reviewers_are_left_out_of_harness_dispatch_instructions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bound secondary is omitted; an unbound one is still named in the instructions."""
    from mergecraft.agents.harness_render import render_for_run
    from tests.agents.conftest import make_agent_run_context

    write_config(
        tmp_path,
        f"""\
models:
  - {A}
agents:
  reviewer:
    role: reviewer
    modelChain:
      - {A}
  reviewer-2:
    role: reviewer
    after: reviewer
    modelChain:
      - {A}
    credentialEnv:
      - {SLOT_SOURCES[0]}
  reviewer-3:
    role: reviewer
    after: reviewer-2
    modelChain:
      - {A}
""",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "mergecraft.agents.resolution.credentials.has_credentials_for_slug",
        lambda _slug: True,
    )
    monkeypatch.setattr(
        "mergecraft.agents.resolution.runtime.agent_binary_available",
        lambda _slug: True,
    )
    ctx = make_agent_run_context(tmp_path, resolved_model=None)
    result = render_for_run(ctx, harness="claude")

    instructions = result.metadata.get("reviewer_dispatch_instructions", "")
    assert "reviewer-2" not in instructions
    assert "reviewer-3" in instructions


@pytest.mark.asyncio
async def test_an_unbound_peer_never_sees_a_bound_slot_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unbound peer beside a bound reviewer runs with the ambient provider key.

    The run has at least one bound reviewer, so every server-side dispatch at
    this level takes the target's lock. The unbound peer waits for the bound
    reviewer's attempt to finish, then builds its child environment from the
    restored ambient value, never from the slot's value.
    """
    from mergecraft.utils.secrets import build_agent_env

    ambient = "ambient-anthropic-key"
    target = "ANTHROPIC_API_KEY"
    write_config(
        tmp_path,
        slot_config(
            second_chain=(A,),
            second_sources=(SLOT_SOURCES[0],),
            third_chain=(A,),
            third_sources=None,
            second_after="reviewer",
            third_after="reviewer",
        ),
    )
    monkeypatch.chdir(tmp_path)
    _set_sources(monkeypatch)
    monkeypatch.setenv(target, ambient)
    settings = load_repo_settings(root=tmp_path, load_learnings_files=False)
    tool_context = make_slot_tool_context(tmp_path)

    bound_inside = asyncio.Event()
    peer_recorded = asyncio.Event()
    blocked_on_the_lock: list[bool] = []
    seen: list[dict[str, Any]] = []

    class _PeerAgent(RecordingSlotAgent):
        async def run(self, ctx: Any) -> AgentResult:
            from mergecraft.mcp.tool_state import record_reviewer_dispatch_run

            agent_id = recording_agent_id(ctx.instructions) or ""
            slug = ctx.resolved_model or ""
            attempt_target = slot_target(slug, self._settings)
            if agent_id == SECONDARY_ID:
                bound_inside.set()
                try:
                    # The unbound peer sets this once it has recorded. With the
                    # target lock in place it cannot start until this attempt
                    # exits, so the wait times out and the lock is released.
                    await asyncio.wait_for(peer_recorded.wait(), timeout=0.5)
                except TimeoutError:
                    blocked_on_the_lock.append(True)
            else:
                await asyncio.wait_for(bound_inside.wait(), timeout=5.0)
                seen.append(
                    {
                        "agent_id": agent_id,
                        "target": attempt_target,
                        "env_value": os.environ.get(attempt_target),
                        "child_value": build_agent_env("claude", model=slug).get(attempt_target),
                    }
                )
                peer_recorded.set()
            record_reviewer_dispatch_run(
                ctx.tool_state,
                agent_id=agent_id,
                findings=[],
                model_slug=ctx.resolved_model,
            )
            return AgentResult(success=True, terminal_submission_received=True)

    agent = _PeerAgent(settings)
    install_slot_fakes(monkeypatch, agent)
    summary = await _run_roster(tmp_path, tool_context, settings)

    assert summary.hard_error is None
    assert [row["agent_id"] for row in seen] == [THIRD_ID]
    row = seen[0]
    assert row["target"] == target
    assert row["env_value"] == ambient, "the unbound peer saw the bound slot's key"
    assert row["child_value"] == ambient, "the unbound peer's child carried the bound slot's key"
    assert os.environ.get(target) == ambient
    assert blocked_on_the_lock == [True], "the unbound peer did not wait for the target lock"


@pytest.mark.asyncio
async def test_record_run_uses_the_running_position_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``record_reviewer_dispatch_run`` records the position that is running."""
    from mergecraft.mcp.reviewer_dispatch import record_reviewer_dispatch_run_tool

    write_config(tmp_path, slot_config())
    monkeypatch.chdir(tmp_path)
    tool_context = make_slot_tool_context(tmp_path)
    tool_context.tool_state.reviewer_running_models[SECONDARY_ID] = B

    result = await record_reviewer_dispatch_run_tool(tool_context).execute(
        {"agent_id": SECONDARY_ID, "findings": []}
    )

    assert result.is_error is False, result.content
    recorded = [
        run
        for run in tool_context.tool_state.reviewer_dispatch_runs
        if run.agent_id == SECONDARY_ID
    ]
    assert recorded
    assert recorded[-1].model_slug == B


@pytest.mark.asyncio
async def test_record_tools_refuse_a_bound_reviewer_that_is_not_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both record tools refuse a bound reviewer with no running attempt."""
    from mergecraft.mcp.reviewer_dispatch import (
        record_reviewer_dispatch_error_tool,
        record_reviewer_dispatch_run_tool,
    )

    write_config(tmp_path, slot_config())
    monkeypatch.chdir(tmp_path)
    tool_context = make_slot_tool_context(tmp_path)

    run_result = await record_reviewer_dispatch_run_tool(tool_context).execute(
        {"agent_id": SECONDARY_ID, "findings": []}
    )
    error_result = await record_reviewer_dispatch_error_tool(tool_context).execute(
        {"agent_id": SECONDARY_ID, "reason": "quota"}
    )

    for outcome in (run_result, error_result):
        assert outcome.is_error is True
        text = outcome.content[0]["text"]
        assert SECONDARY_ID in text or "running" in text.lower()
