"""A bound value has one way in and no way out (Global convention 12, D10, D12).

The value is never formatted into a log line, a trace attribute, an
``AgentResult`` or an exception; a bound variable name never reaches a child
environment, even when ``envAllowlist`` names it, because ``filter_env`` and
``build_agent_env`` drop it inside ``bound_credential_env_scope``; and the only
value the overlay puts in a child is the active target variable.
"""

from __future__ import annotations

import asyncio
import shlex
from pathlib import Path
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
    checks = [value not in message for value in VALUES for message in messages]
    assert checks
    assert all(checks), messages


@pytest.mark.asyncio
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


def test_a_child_outside_the_dispatch_window_does_not_inherit_a_bound_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The run-level scope hides bound names from every child, not just a dispatched agent.

    ``bound_credential_env_scope`` now wraps the whole run, so a child built
    outside the reviewer-dispatch window still drops the names: ``filter_env``
    and ``build_agent_env`` do it for allowlisted names, and a child that is not
    built by ``filter_env`` — the trusted setup script — uses
    ``env_without_bound_credential_names`` and drops them too, while ordinary
    variables such as ``PATH`` survive. Outside the scope the names are admitted
    again.
    """
    from mergecraft.utils.secrets import (
        bound_credential_env_scope,
        build_agent_env,
        clear_env_allowlist,
        filter_env,
        set_env_allowlist,
    )

    _set_sources(monkeypatch)
    monkeypatch.setenv("PATH", "/usr/bin")
    set_env_allowlist("\n".join(SOURCES))
    try:
        outside = filter_env()
        assert all(name in outside for name in SOURCES), (
            "the allowlist admits the names outside any scope"
        )

        with bound_credential_env_scope(SOURCES):
            from mergecraft.utils.secrets import env_without_bound_credential_names

            filtered = filter_env()
            child = build_agent_env("claude")
            raw_child = env_without_bound_credential_names()

        after = filter_env()
    finally:
        clear_env_allowlist()

    assert all(name not in filtered for name in SOURCES), filtered
    assert all(name not in child for name in SOURCES), child
    assert all(name not in raw_child for name in SOURCES), raw_child
    assert filtered["PATH"] == "/usr/bin"
    assert child["PATH"] == "/usr/bin"
    assert raw_child["PATH"] == "/usr/bin"
    assert all(name in after for name in SOURCES), "the last scope to exit must re-admit the names"


@pytest.mark.asyncio
async def test_the_setup_script_phase_child_does_not_inherit_a_bound_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real trusted setup spawn drops a bound name inside the run-level scope.

    The run enters ``bound_credential_env_scope`` once and the trusted setup
    script is spawned by ``_run_setup_script_phase`` with
    ``env=env_without_bound_credential_names()``. Driving the product spawn (not
    the helper) pins that wiring: with the ``env=`` removed the child inherits
    ``os.environ``, reads the value below, and this test fails.
    """
    from mergecraft.action.review_dispatch import _run_setup_script_phase
    from mergecraft.main import RunContext
    from mergecraft.mcp.tool_state import init_tool_state
    from mergecraft.utils.secrets import bound_credential_env_scope

    source = SOURCE_0
    seen = tmp_path / "setup-child-env.txt"
    monkeypatch.setenv(source, VALUE_0)
    script = f"printf '%s' \"${{{source}:-<absent>}}\" > {shlex.quote(str(seen))}"
    settings = RepoSettings.model_validate(
        {
            "models": [A],
            "setup_script": script,
            "agents": {
                "reviewer": {
                    "role": "reviewer",
                    "modelChain": [A],
                    "credentialEnv": [source],
                }
            },
        }
    )
    tool_state = init_tool_state(owner="local", name="demo", dir=str(tmp_path))
    ctx = RunContext(
        settings=settings,
        tool_state=tool_state,
        trust_tier="trusted",
        timeout_ms=None,
    )

    with bound_credential_env_scope((source,)):
        await _run_setup_script_phase(ctx)

    assert seen.is_file(), "the trusted setup script did not run"
    assert seen.read_text(encoding="utf-8") == "<absent>", (
        "the setup child inherited a bound credential name"
    )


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


@pytest.mark.asyncio
async def test_overlapping_bound_scopes_keep_the_name_hidden_until_the_last_exits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two peers' scopes overlap; the first to exit never re-admits a bound name."""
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
        outside = filter_env()
        assert all(name in outside for name in SOURCES), (
            "the allowlist admits them outside any scope"
        )

        first_inside = asyncio.Event()
        second_inside = asyncio.Event()
        first_exited = asyncio.Event()
        observed: dict[str, dict[str, bool]] = {}

        async def first() -> None:
            with bound_credential_env_scope(SOURCES):
                first_inside.set()
                await second_inside.wait()
            first_exited.set()

        async def second() -> None:
            await first_inside.wait()
            with bound_credential_env_scope(SOURCES):
                second_inside.set()
                # ``first`` has exited here; this peer still needs the names hidden.
                await first_exited.wait()
                observed["filtered"] = {name: name in filter_env() for name in SOURCES}
                observed["child"] = {name: name in build_agent_env("claude") for name in SOURCES}

        await asyncio.gather(first(), second())
        after = filter_env()
    finally:
        clear_env_allowlist()

    assert observed["filtered"] == dict.fromkeys(SOURCES, False), observed["filtered"]
    assert observed["child"] == dict.fromkeys(SOURCES, False), observed["child"]
    assert all(name in after for name in SOURCES), "the last scope to exit must re-admit the names"


@pytest.mark.asyncio
async def test_two_overlays_on_different_targets_restore_a_shared_competing_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A gateway name two overlays share is hidden until both exit, then restored once."""
    import os

    from mergecraft.agents.resolution.credentials import SlotBinding, slot_credential, slot_target
    from mergecraft.utils.secrets import build_agent_env

    gateway = "MERGECRAFT_CUSTOM_PROVIDER_API_KEY"
    gateway_value = "ambient-gateway-key"
    source_a = "DEMO_ALPHA_KEY"
    source_b = "DEMO_BETA_KEY"
    value_a = "slot-key-0-DO-NOT-LEAK"
    value_b = "slot-key-1-DO-NOT-LEAK"
    slug_a = "zeta/model-a"
    slug_b = "omega/model-b"
    settings = RepoSettings.model_validate(
        {
            "models": [slug_a, slug_b],
            "providers": [
                {"label": "zeta", "harness": "opencode", "envIndex": 30, "authKind": "api_key"},
                {"label": "omega", "harness": "opencode", "envIndex": 31, "authKind": "api_key"},
            ],
        }
    )
    slot_a = SlotBinding(slug=slug_a, source=source_a)
    slot_b = SlotBinding(slug=slug_b, source=source_b)
    target_a = slot_target(slug_a, settings)
    target_b = slot_target(slug_b, settings)
    assert target_a != target_b
    monkeypatch.setenv(source_a, value_a)
    monkeypatch.setenv(source_b, value_b)
    monkeypatch.setenv(gateway, gateway_value)
    monkeypatch.delenv(target_a, raising=False)
    monkeypatch.delenv(target_b, raising=False)

    first_inside = asyncio.Event()
    second_inside = asyncio.Event()
    first_exited = asyncio.Event()
    observed: dict[str, object] = {}

    async def first() -> None:
        with slot_credential(slot_a, settings):
            first_inside.set()
            await second_inside.wait()
        first_exited.set()

    async def second() -> None:
        await first_inside.wait()
        with slot_credential(slot_b, settings):
            second_inside.set()
            await first_exited.wait()
            # ``first`` has exited but this overlay still needs the shared name hidden.
            observed["gateway_while_second_runs"] = os.environ.get(gateway)
            child = build_agent_env("opencode", model=slug_b)
            observed["gateway_in_child"] = gateway in child
            observed["gateway_value_in_child"] = gateway_value in child.values()

    await asyncio.gather(first(), second())

    assert observed["gateway_while_second_runs"] is None, (
        "the ambient gateway credential reappeared while a peer still needed it hidden"
    )
    assert observed["gateway_in_child"] is False
    assert observed["gateway_value_in_child"] is False
    assert os.environ.get(gateway) == gateway_value, "the shared ambient value was not restored"
    assert os.environ.get(target_a) is None
    assert os.environ.get(target_b) is None
    carrying = [name for name, value in os.environ.items() if value == gateway_value]
    assert carrying == [gateway], (
        f"the ambient value must be restored once, under its own name: {carrying}"
    )
