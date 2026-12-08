"""A bound primary chain: one key per position, allowance and evidence (D5, D6).

``run_with_model_chain`` takes a ``slots=`` keyword; with slots the run chain is
the positions' slugs in order, repeats kept, residency-filtered, cut to the
first when pinned. Each attempt runs inside the overlay, and a model head
neither reorders nor extends the bound chain.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from mergecraft.agents.shared import AgentResult
from mergecraft.config.settings import RepoSettings
from mergecraft.errors import ModelFallbackPolicyError
from mergecraft.mcp.tool_state import init_tool_state

A = "anthropic/claude-sonnet"
B = "openai/gpt-5.3-codex"
C = "google/gemini-3.1-pro-preview"
SOURCE_0 = "REVIEW_KEY_0"
SOURCE_1 = "REVIEW_KEY_1"
SOURCE_2 = "REVIEW_KEY_2"
VALUES = {
    SOURCE_0: "slot-key-0-DO-NOT-LEAK",
    SOURCE_1: "slot-key-1-DO-NOT-LEAK",
    SOURCE_2: "slot-key-2-DO-NOT-LEAK",
}


def _slots(pairs: list[tuple[str, str]]) -> list[Any]:
    from mergecraft.agents.resolution.credentials import SlotBinding

    return [SlotBinding(slug=slug, source=source) for slug, source in pairs]


def _settings(models: list[str] | None = None, **extra: Any) -> RepoSettings:
    return RepoSettings.model_validate({"models": models or [A], **extra})


def _set_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    for source, value in VALUES.items():
        monkeypatch.setenv(source, value)


def _target(slug: str, settings: RepoSettings) -> str:
    from mergecraft.agents.resolution.credentials import slot_target

    return slot_target(slug, settings)


def _bind_allowed_regions(monkeypatch: pytest.MonkeyPatch, *, permitted: set[str]) -> None:
    """Pretend an ``enterprise.allowedRegions`` block is bound, permitting ``permitted``."""
    from mergecraft.enterprise import runtime as ent

    class _Settings:
        allowed_regions = ("eu",)

    def _enforce(slug: str, **_kwargs: Any) -> None:
        if slug not in permitted:
            msg = f"{slug} outside allowedRegions"
            raise PermissionError(msg)

    monkeypatch.setattr(ent, "current_enterprise_settings", lambda: _Settings())
    monkeypatch.setattr(ent, "enforce_routed_model_residency", _enforce)


@pytest.mark.asyncio
async def test_same_model_runs_twice_with_different_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``[A, A, B]`` runs A with key0, A with key1, then B with key2."""
    from mergecraft.agents.resolution.chain import run_with_model_chain

    _set_sources(monkeypatch)
    settings = _settings([A, B])
    slots = _slots([(A, SOURCE_0), (A, SOURCE_1), (B, SOURCE_2)])
    targets = {slug: _target(slug, settings) for slug in (A, B)}
    attempts: list[tuple[str, str | None]] = []

    async def run_once(slug: str) -> AgentResult:
        attempts.append((slug, os.environ.get(targets[slug])))
        if slug == B:
            return AgentResult(success=True, terminal_submission_received=True)
        return AgentResult(
            success=False,
            error="scripted provider failure",
            metadata={"retryable": True},
        )

    before = dict(os.environ)
    _winning_slug, result = await run_with_model_chain(
        settings=settings, run_once=run_once, slots=slots
    )

    assert result.success is True
    assert attempts == [(A, VALUES[SOURCE_0]), (A, VALUES[SOURCE_1]), (B, VALUES[SOURCE_2])]
    assert dict(os.environ) == before, "the bound chain must restore the environment"


@pytest.mark.asyncio
async def test_an_unset_bound_position_reports_the_missing_credential_line_and_never_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bound position whose own variable is unset never runs on the ambient key.

    The bound variable alone decides a position's credential: with it unset the
    chain reports the missing-credential line for that position and returns,
    instead of letting the attempt fall through to the ambient provider key.
    """
    from mergecraft.agents.resolution.chain import run_with_model_chain
    from mergecraft.agents.resolution.credentials import SlotBinding

    monkeypatch.delenv("REVIEW_KEY_MISSING", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "ambient-anthropic-key")
    settings = _settings()
    slots = [SlotBinding(slug=A, source="REVIEW_KEY_MISSING")]
    attempts: list[str] = []

    async def run_once(slug: str) -> AgentResult:
        attempts.append(slug)
        return AgentResult(success=True, terminal_submission_received=True)

    _winning_slug, result = await run_with_model_chain(
        settings=settings, run_once=run_once, slots=slots
    )

    assert attempts == [], "an unset bound position must not run on the ambient credential"
    assert result.success is False
    error = (result.error or "").lower()
    assert "skipped for missing credentials" in error, result.error
    assert "review_key_missing" in error, result.error
    assert os.environ["ANTHROPIC_API_KEY"] == "ambient-anthropic-key", (
        "the refused position must leave the ambient provider key untouched"
    )


@pytest.mark.asyncio
async def test_an_unset_position_is_skipped_and_the_next_position_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bound chain skips an unavailable position and runs the next one.

    ``[A keyed by REVIEW_KEY_UNSET, A keyed by REVIEW_KEY_SET]``: the first
    position's own variable is unset, so the chain walks past it exactly like the
    roster path and the unbound retryable path, and runs the second position on
    its own key. The skip never falls through to the ambient provider key, and
    the single executed attempt restores the environment afterwards.
    """
    from mergecraft.agents.resolution.chain import run_with_model_chain
    from mergecraft.agents.resolution.credentials import SlotBinding

    unset_source = "REVIEW_KEY_UNSET"
    set_source = "REVIEW_KEY_SET"
    set_value = "slot-key-1-DO-NOT-LEAK"
    monkeypatch.delenv(unset_source, raising=False)
    monkeypatch.setenv(set_source, set_value)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "ambient-anthropic-key")
    settings = _settings()
    slots = [
        SlotBinding(slug=A, source=unset_source),
        SlotBinding(slug=A, source=set_source),
    ]
    target = _target(A, settings)
    attempts: list[tuple[str, str | None]] = []

    async def run_once(slug: str) -> AgentResult:
        attempts.append((slug, os.environ.get(target)))
        return AgentResult(success=True, terminal_submission_received=True)

    before = dict(os.environ)
    _winning_slug, result = await run_with_model_chain(
        settings=settings, run_once=run_once, slots=slots
    )

    assert result.success is True, result.error
    assert attempts == [(A, set_value)], (
        "the available position must run once with its own key; "
        f"the unset position must never run on the ambient key: {attempts}"
    )
    assert dict(os.environ) == before, "the skipped position must leave the environment unchanged"


@pytest.mark.asyncio
async def test_pin_runs_the_first_position_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """``pin=True`` cuts the bound chain to its first position."""
    from mergecraft.agents.resolution.chain import run_with_model_chain

    _set_sources(monkeypatch)
    settings = _settings([A, B])
    slots = _slots([(A, SOURCE_0), (B, SOURCE_1)])
    attempts: list[str] = []

    async def run_once(slug: str) -> AgentResult:
        attempts.append(slug)
        return AgentResult(success=True, terminal_submission_received=True)

    _winning_slug, _result = await run_with_model_chain(
        settings=settings, run_once=run_once, slots=slots, pin=True
    )
    assert attempts == [A]


@pytest.mark.asyncio
async def test_residency_drops_a_position_and_keeps_its_neighbours_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The residency filter drops a position; the surviving positions keep their keys."""
    from mergecraft.agents.resolution.chain import run_with_model_chain

    _bind_allowed_regions(monkeypatch, permitted={A, C})
    _set_sources(monkeypatch)
    settings = _settings([A, B, C])
    slots = _slots([(A, SOURCE_0), (B, SOURCE_1), (C, SOURCE_2)])
    targets = {slug: _target(slug, settings) for slug in (A, C)}
    attempts: list[tuple[str, str | None]] = []

    async def run_once(slug: str) -> AgentResult:
        attempts.append((slug, os.environ.get(targets[slug])))
        if slug == C:
            return AgentResult(success=True, terminal_submission_received=True)
        return AgentResult(success=False, error="scripted", metadata={"retryable": True})

    _winning_slug, result = await run_with_model_chain(
        settings=settings, run_once=run_once, slots=slots
    )

    assert result.success is True
    assert attempts == [(A, VALUES[SOURCE_0]), (C, VALUES[SOURCE_2])]


@pytest.mark.asyncio
async def test_opencode_allowance_covers_every_bound_position(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Three bound OpenCode positions with three keys may all be tried."""
    from mergecraft.agents.resolution.chain import run_with_model_chain

    opencode_slugs = ("opencode/zen-a", "opencode/zen-b", "opencode/zen-c")
    monkeypatch.setattr(
        "mergecraft.agents.resolution.runtime.agent_mode_for_slug",
        lambda _slug, **_kwargs: "opencode",
    )
    monkeypatch.setattr(
        "mergecraft.agents.resolution.runtime.resolve_harness",
        lambda _settings, _slug: "opencode",
    )
    _set_sources(monkeypatch)
    settings = _settings(list(opencode_slugs))
    slots = _slots(list(zip(opencode_slugs, (SOURCE_0, SOURCE_1, SOURCE_2), strict=True)))
    attempts: list[str] = []

    async def run_once(slug: str) -> AgentResult:
        attempts.append(slug)
        return AgentResult(success=False, error="scripted", metadata={"retryable": True})

    await run_with_model_chain(settings=settings, run_once=run_once, slots=slots)

    assert len(attempts) == 3, "the allowance must cover every bound position"


@pytest.mark.asyncio
async def test_unbound_opencode_allowance_is_two(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unbound OpenCode chain keeps the two-attempt allowance."""
    from mergecraft.agents.resolution.chain import run_with_model_chain

    opencode_slugs = ("opencode/zen-a", "opencode/zen-b", "opencode/zen-c")
    monkeypatch.setattr(
        "mergecraft.agents.resolution.runtime.agent_mode_for_slug",
        lambda _slug, **_kwargs: "opencode",
    )
    monkeypatch.setattr(
        "mergecraft.agents.resolution.runtime.resolve_harness",
        lambda _settings, _slug: "opencode",
    )
    settings = _settings(list(opencode_slugs))
    attempts: list[str] = []

    async def run_once(slug: str) -> AgentResult:
        attempts.append(slug)
        return AgentResult(success=False, error="scripted", metadata={"retryable": True})

    await run_with_model_chain(settings=settings, run_once=run_once, slots=None)

    assert len(attempts) == 2, "unbound OpenCode must still stop after two attempts"


@pytest.mark.asyncio
async def test_allow_fallback_false_still_refuses_to_advance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bound chain obeys ``allowFallback: false`` exactly like an unbound one."""
    from mergecraft.agents.resolution.chain import run_with_model_chain

    _set_sources(monkeypatch)
    settings = _settings([A, B], allowFallback=False)
    slots = _slots([(A, SOURCE_0), (B, SOURCE_1)])

    async def run_once(_slug: str) -> AgentResult:
        return AgentResult(success=False, error="scripted", metadata={"retryable": True})

    with pytest.raises(ModelFallbackPolicyError):
        await run_with_model_chain(settings=settings, run_once=run_once, slots=slots)


@pytest.mark.asyncio
async def test_allow_fallback_false_refuses_to_skip_an_unset_position(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unavailable position does not license a fallback the operator forbade.

    ``allowFallback: false`` pins the chain to its first position: the skip path
    for an unset bound variable raises ``ModelFallbackPolicyError`` before the
    later, keyed position can run, exactly like the unbound retryable path.
    """
    from mergecraft.agents.resolution.chain import run_with_model_chain
    from mergecraft.agents.resolution.credentials import SlotBinding

    unset_source = "REVIEW_KEY_UNSET"
    set_source = "REVIEW_KEY_SET"
    monkeypatch.delenv(unset_source, raising=False)
    monkeypatch.setenv(set_source, "slot-key-1-DO-NOT-LEAK")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "ambient-anthropic-key")
    settings = _settings(allowFallback=False)
    slots = [
        SlotBinding(slug=A, source=unset_source),
        SlotBinding(slug=A, source=set_source),
    ]
    attempts: list[str] = []

    async def run_once(slug: str) -> AgentResult:
        attempts.append(slug)
        return AgentResult(success=True, terminal_submission_received=True)

    with pytest.raises(ModelFallbackPolicyError) as excinfo:
        await run_with_model_chain(settings=settings, run_once=run_once, slots=slots)

    assert attempts == [], "the later position must not run when fallback is forbidden"
    assert "allow_fallback is false" in str(excinfo.value)


@pytest.mark.asyncio
async def test_a_model_head_does_not_reorder_a_bound_chain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``head`` neither reorders nor extends the bound chain; one warning names it."""
    from loguru import logger

    from mergecraft.agents.resolution.chain import run_with_model_chain

    _set_sources(monkeypatch)
    settings = _settings([A, B])
    slots = _slots([(A, SOURCE_0), (B, SOURCE_1)])
    attempts: list[str] = []
    warnings: list[str] = []
    sink_id = logger.add(
        lambda message: warnings.append(str(message.record["message"])), level="WARNING"
    )

    async def run_once(slug: str) -> AgentResult:
        attempts.append(slug)
        if slug == B:
            return AgentResult(success=True, terminal_submission_received=True)
        return AgentResult(success=False, error="scripted", metadata={"retryable": True})

    try:
        await run_with_model_chain(settings=settings, run_once=run_once, slots=slots, head=C)
    finally:
        logger.remove(sink_id)

    assert attempts == [A, B], "the head must not reorder or extend the bound chain"
    assert any(C in line for line in warnings), (
        f"the head that was not used must be named in one warning: {warnings}"
    )


@pytest.mark.asyncio
async def test_each_attempt_is_stamped_with_its_position_as_fallback_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Positions are tracked by index, so a repeated slug cannot select the wrong key."""
    from mergecraft.agents.resolution.chain import run_with_model_chain

    _set_sources(monkeypatch)
    settings = _settings([A, A, B])
    slots = _slots([(A, SOURCE_0), (A, SOURCE_1), (B, SOURCE_2)])
    tool_state = init_tool_state(owner="local", name="demo", dir=str(tmp_path))
    positions: list[int] = []

    async def run_once(slug: str) -> AgentResult:
        positions.append(tool_state.fallback_index)
        if slug == B:
            return AgentResult(success=True, terminal_submission_received=True)
        return AgentResult(success=False, error="scripted", metadata={"retryable": True})

    _winning_slug, result = await run_with_model_chain(
        settings=settings, run_once=run_once, slots=slots, tool_state=tool_state
    )

    assert positions == [0, 1, 2]
    assert result.metadata.get("fallback_index") == 2
