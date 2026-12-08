"""A bound value has one way in and no way out (Global convention 12, D10, D12).

Every test here is RED on the base and green after W4. The value is never
formatted into a log line, a trace attribute, an ``AgentResult`` or an
exception; a bound variable name never reaches a child environment, even when
``envAllowlist`` names it; and the only value the overlay puts in a child is the
active target variable.
"""

from __future__ import annotations

from typing import Any

import pytest
from loguru import logger

from mergecraft.agents.shared import AgentResult
from mergecraft.config.settings import RepoSettings

A = "anthropic/claude-sonnet"
B = "openai/gpt-5.3-codex"
SOURCE_0 = "REVIEW_KEY_0"
SOURCE_1 = "REVIEW_KEY_1"
VALUE_0 = "slot-key-0-DO-NOT-LEAK"
VALUE_1 = "slot-key-1-DO-NOT-LEAK"
SOURCES = (SOURCE_0, SOURCE_1)
VALUES = (VALUE_0, VALUE_1)


def _settings(*, tracing: bool = False) -> RepoSettings:
    raw: dict[str, Any] = {"models": [A, B]}
    if tracing:
        raw["tracing"] = {"enabled": True, "sinks": [{"type": "memory"}]}
    return RepoSettings.model_validate(raw)


def _slots() -> list[Any]:
    from mergecraft.agents.resolution.credentials import SlotBinding

    return [
        SlotBinding(slug=A, source=SOURCE_0),
        SlotBinding(slug=B, source=SOURCE_1),
    ]


def _set_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    for source, value in zip(SOURCES, VALUES, strict=True):
        monkeypatch.setenv(source, value)


async def _run_chain(settings: RepoSettings, *, failure: bool) -> AgentResult:
    from mergecraft.agents.resolution.chain import run_with_model_chain

    async def run_once(_slug: str) -> AgentResult:
        if failure:
            return AgentResult(
                success=False,
                error="scripted provider rejection (no key value here)",
                metadata={"retryable": False},
            )
        return AgentResult(success=True, terminal_submission_received=True)

    _slug, result = await run_with_model_chain(settings=settings, run_once=run_once, slots=_slots())
    return result


@pytest.mark.asyncio
@pytest.mark.xfail(reason="green after W4: no bound value reaches a log record", strict=True)
async def test_value_is_absent_from_loguru_across_success_and_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No loguru record at the lowest level carries the slot value."""
    _set_sources(monkeypatch)
    settings = _settings()
    messages: list[str] = []
    sink_id = logger.add(lambda message: messages.append(str(message)), level=0)
    try:
        await _run_chain(settings, failure=False)
        await _run_chain(settings, failure=True)
    finally:
        logger.remove(sink_id)

    assert messages, "the scripted chain should log its attempts"
    assert all(value not in message for value in VALUES for message in messages), messages


@pytest.mark.asyncio
@pytest.mark.xfail(reason="green after W4: no bound value reaches a trace attribute", strict=True)
async def test_value_is_absent_from_trace_attributes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No span attribute carries the slot value."""
    from mergecraft.tracing import sink_factory
    from mergecraft.tracing.sinks import _PENDING_SINK
    from mergecraft.tracing.tracer import reset_process_tracer_cache

    _set_sources(monkeypatch)
    settings = _settings(tracing=True)
    reset_process_tracer_cache()
    memory = sink_factory(settings.tracing).inner.sinks[0]
    try:
        await _run_chain(settings, failure=False)
    finally:
        _PENDING_SINK.set(None)
        reset_process_tracer_cache()

    assert memory.events, "the chain must emit spans"
    leaked = [
        (event.kind, key, value)
        for event in memory.events
        for key, attribute in event.attrs.items()
        for value in VALUES
        if value in str(attribute)
    ]
    assert not leaked, leaked


@pytest.mark.asyncio
@pytest.mark.xfail(
    reason="green after W4: no bound value reaches a result or exception", strict=True
)
async def test_value_is_absent_from_results_and_exception_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No ``AgentResult`` field carries the slot value, on success or failure."""
    _set_sources(monkeypatch)
    settings = _settings()

    rendered: list[str] = []
    for failure in (False, True):
        result = await _run_chain(settings, failure=failure)
        rendered.extend(
            [repr(result), repr(result.metadata), result.error or "", result.output or ""]
        )
    blob = "\n".join(rendered)
    leaked = [value for value in VALUES if value in blob]
    assert not leaked, leaked


@pytest.mark.xfail(
    reason="green after W4: a bound name never reaches a child environment", strict=True
)
def test_bound_variable_name_is_absent_from_child_environments_even_when_allowlisted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``filter_env`` and ``build_agent_env`` drop every bound name inside the scope."""
    from mergecraft.utils.secrets import (
        bound_credential_env_scope,
        build_agent_env,
        clear_env_allowlist,
        filter_env,
        set_env_allowlist,
    )

    _set_sources(monkeypatch)
    set_env_allowlist("\n".join(SOURCES))
    try:
        outside = filter_env({SOURCE_0: VALUE_0, SOURCE_1: VALUE_1, "PATH": "/usr/bin"})
        assert SOURCE_0 in outside, "the allowlist must be the only reason this is dropped"

        with bound_credential_env_scope(SOURCES):
            inside = filter_env({SOURCE_0: VALUE_0, SOURCE_1: VALUE_1, "PATH": "/usr/bin"})
            child = build_agent_env("claude")
    finally:
        clear_env_allowlist()

    assert SOURCE_0 not in inside
    assert SOURCE_1 not in inside
    assert SOURCE_0 not in child
    assert SOURCE_1 not in child


@pytest.mark.xfail(reason="green after W4: only the target carries the slot value", strict=True)
def test_the_target_variable_carries_the_slot_value_and_nothing_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A child built inside the overlay holds the slot value only under the target."""
    from mergecraft.agents.resolution.credentials import SlotBinding, slot_credential, slot_target
    from mergecraft.utils.secrets import (
        bound_credential_env_scope,
        build_agent_env,
        clear_env_allowlist,
        set_env_allowlist,
    )

    _set_sources(monkeypatch)
    settings = _settings()
    slot = SlotBinding(slug=A, source=SOURCE_0)
    target = slot_target(A, settings)
    set_env_allowlist("\n".join(SOURCES))
    try:
        with bound_credential_env_scope(SOURCES), slot_credential(slot, settings):
            child = build_agent_env("claude", model=A)
    finally:
        clear_env_allowlist()

    assert child.get(target) == VALUE_0
    carrying = {key for key, value in child.items() if value == VALUE_0}
    assert carrying == {target}, f"only the target may carry the slot value: {carrying}"
    assert SOURCE_0 not in child
    assert SOURCE_1 not in child
