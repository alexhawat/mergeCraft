"""Codex's credential broker must start with the key the resolver chose.

``codex._run`` resolves the parent credentials (indexed provider registry first,
flat env second) and decides the broker posture from them, then started the
broker without passing that key. ``begin_broker_session`` filled the gap from
``os.environ["OPENAI_API_KEY"]``, so an indexed-only setup fell back to the
inactive broker and an ambient flat key silently outranked the selected one
(audit §H2).

The broker start is replaced by a spy in every test below: it records the key
it would have been started with and raises, so nothing listens and no test
reaches the network. The two unmarked tests are guards — the flat-only path
works before and after the change, and subscription auth keeps its posture.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

import pytest
from tests.agents.conftest import make_agent_run_context
from tests.cli.support_provider_registry import (
    scaffold_mergecraft_home,
    write_registry_provider_row,
)

if TYPE_CHECKING:
    from pathlib import Path

INDEXED_KEY = "sk-indexed-placeholder"
FLAT_KEY = "sk-flat-placeholder"
SUBSCRIPTION_AUTH_JSON = (
    '{"tokens": {"access_token": "subscription-access", "refresh_token": "subscription-refresh"}}'
)


class _BrokerStarted(Exception):
    """Sentinel: the spy reached the point where the broker would have started."""


def _fake_codex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put a harmless ``codex`` on ``PATH`` so the driver reaches the broker.

    ``codex._run`` installs the CLI before it starts the broker. Without one on
    ``PATH`` the run returns "codex CLI not found" and never reaches the spy, so
    the test would depend on a developer's installed binary instead of the key.
    """
    path = tmp_path / "codex"
    path.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "--version" ]; then echo "codex-cli 0.174.0"; exit 0; fi\n'
        'echo \'{"type": "thread.started", "thread_id": "t1"}\'\n'
        "exit 0\n",
        encoding="utf-8",
    )
    path.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ.get('PATH', '')}")


def _codex() -> Any:
    from mergecraft.agents import codex

    return codex


def _codex_broker() -> Any:
    from mergecraft.agents import codex_broker

    return codex_broker


def _ctx(tmp_path: Path) -> Any:
    return make_agent_run_context(tmp_path, resolved_model="openai/gpt-5.3-codex")


def _indexed_registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An indexed-only openai/codex row: no flat credential anywhere."""
    scaffold_mergecraft_home(tmp_path)
    monkeypatch.chdir(tmp_path)
    write_registry_provider_row(
        tmp_path,
        label="openai",
        harness="codex",
        env_index=1,
        auth_kind="api_key",
    )
    monkeypatch.setenv("LLM_PROVIDER_1_API_KEY", INDEXED_KEY)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("CODEX_AUTH_JSON", raising=False)


def _spy_on_broker_start(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace the broker start with a key recorder; it never listens."""
    seen: list[str] = []
    broker = _codex_broker()

    def _spy(*, api_key: str, posture: Any) -> Any:
        seen.append(api_key)
        raise _BrokerStarted(api_key)

    monkeypatch.setattr(broker, "_start_broker_session", _spy)
    return seen


@pytest.mark.asyncio
async def test_indexed_registry_key_reaches_the_broker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With only ``LLM_PROVIDER_1_API_KEY`` set, the broker starts on that key."""
    _indexed_registry(tmp_path, monkeypatch)
    _fake_codex(tmp_path, monkeypatch)
    seen = _spy_on_broker_start(monkeypatch)

    with pytest.raises(_BrokerStarted):
        await _codex()._run(_ctx(tmp_path))

    assert seen == [INDEXED_KEY], f"broker started with {seen!r}"


@pytest.mark.asyncio
async def test_registry_key_outranks_an_ambient_flat_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An ambient ``OPENAI_API_KEY`` must not displace the registry's key."""
    _indexed_registry(tmp_path, monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", FLAT_KEY)
    _fake_codex(tmp_path, monkeypatch)
    seen = _spy_on_broker_start(monkeypatch)

    with pytest.raises(_BrokerStarted):
        await _codex()._run(_ctx(tmp_path))

    assert seen == [INDEXED_KEY], f"broker started with {seen!r}"
    assert FLAT_KEY not in seen


def test_begin_broker_session_does_not_read_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An active posture with no key argument is inactive — never the ambient key."""
    from mergecraft.security.broker import CodexBrokerPosture

    monkeypatch.setenv("OPENAI_API_KEY", FLAT_KEY)
    seen = _spy_on_broker_start(monkeypatch)
    broker = _codex_broker()
    posture = CodexBrokerPosture(
        active=True, auth_mode="api_key", reason="posture decided from the resolver"
    )

    try:
        session = broker.begin_broker_session(openai_api_key="", posture=posture)
    except _BrokerStarted as exc:
        pytest.fail(f"begin_broker_session read the environment and started on {exc}")

    assert session.active is False
    assert seen == [], "the environment key was used to start the broker"
    assert "no OpenAI API key configured" in session.posture.reason
    assert FLAT_KEY not in session.posture.reason


@pytest.mark.asyncio
async def test_prepare_brokered_run_uses_the_resolver_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Characterisation: a flat-only setup keeps working through the resolver."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", FLAT_KEY)
    monkeypatch.delenv("CODEX_AUTH_JSON", raising=False)
    monkeypatch.delenv("LLM_PROVIDER_1_API_KEY", raising=False)
    ctx = _ctx(tmp_path)
    seen = _spy_on_broker_start(monkeypatch)
    broker = _codex_broker()

    with pytest.raises(_BrokerStarted):
        broker.prepare_codex_brokered_run(ctx)

    assert seen == [FLAT_KEY], f"broker started with {seen!r}"


def test_subscription_auth_is_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Characterisation: ``CODEX_AUTH_JSON`` keeps the subscription posture, no broker."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CODEX_AUTH_JSON", SUBSCRIPTION_AUTH_JSON)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("LLM_PROVIDER_1_API_KEY", raising=False)
    seen = _spy_on_broker_start(monkeypatch)
    broker = _codex_broker()
    ctx = _ctx(tmp_path)

    prepared = broker.prepare_codex_brokered_run(ctx)

    assert prepared.posture.active is False
    assert prepared.posture.auth_mode == "subscription"
    assert seen == []
