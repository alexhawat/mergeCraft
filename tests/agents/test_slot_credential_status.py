"""Slot target, availability and degradation for a bound position (D3, D11).

The tests assert the target variable a bound position writes, the refusal of a
provider without an API-key target (naming agent, position and provider), that a
bound position's availability consults only its own variable, and that a missing
variable keeps the existing missing-credential line.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from tests.cli.support_agent_roster import write_config

from mergecraft.agents.registry import RegistryValidationError, load_registry
from mergecraft.config.settings import RepoSettings, load_repo_settings

A = "anthropic/claude-sonnet"
B = "openai/gpt-5.3-codex"
SOURCE = "REVIEW_KEY_0"


def _settings(tmp_path: Path, config: dict[str, Any]) -> Any:
    write_config(tmp_path, yaml.safe_dump(config))
    return load_repo_settings(root=tmp_path, load_learnings_files=False)


def _bound_config(slug: str, *, providers: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    config: dict[str, Any] = {
        "models": [A],
        "agents": {
            "reviewer2": {
                "role": "reviewer",
                "modelChain": [slug],
                "credentialEnv": [SOURCE],
            }
        },
    }
    if providers is not None:
        config["providers"] = providers
    return config


def test_target_for_a_registered_provider(tmp_path: Path) -> None:
    """A ``providers:`` row with ``authKind: api_key`` targets its indexed key."""
    from mergecraft.agents.resolution.credentials import slot_target

    settings = _settings(
        tmp_path,
        _bound_config(
            "nous/tencent/hy3",
            providers=[
                {
                    "label": "nous",
                    "harness": "opencode",
                    "envIndex": 7,
                    "authKind": "api_key",
                }
            ],
        ),
    )
    assert slot_target("nous/tencent/hy3", settings) == "LLM_PROVIDER_7_API_KEY"


@pytest.mark.parametrize(
    ("slug", "target"),
    [
        ("anthropic/claude-sonnet", "ANTHROPIC_API_KEY"),
        ("openai/gpt-5.3-codex", "OPENAI_API_KEY"),
        ("google/gemini-3.1-pro-preview", "GEMINI_API_KEY"),
        ("cursor/composer", "CURSOR_API_KEY"),
        ("opencode/zen", "OPENCODE_API_KEY"),
        ("opencode-go/deepseek-v4.1-flash", "OPENCODE_GO_API_KEY"),
    ],
)
def test_target_for_each_builtin_provider(tmp_path: Path, slug: str, target: str) -> None:
    """Every built-in provider my-ci lists maps to its API-key variable."""
    from mergecraft.agents.resolution.credentials import slot_target

    settings = RepoSettings.model_validate({"models": [A]})
    assert slot_target(slug, settings) == target


def test_non_api_key_provider_fails_registry_validation(tmp_path: Path) -> None:
    """An ``oauth`` provider row cannot back a bound position."""
    settings = _settings(
        tmp_path,
        _bound_config(
            A,
            providers=[
                {
                    "label": "anthropic",
                    "harness": "opencode",
                    "envIndex": 3,
                    "authKind": "oauth",
                }
            ],
        ),
    )
    registry = load_registry(settings=settings, repo_root=tmp_path)
    with pytest.raises(RegistryValidationError) as raised:
        registry.validate()
    message = str(raised.value)
    assert "reviewer2" in message
    assert "p0" in message
    assert A in message
    assert "anthropic" in message


@pytest.mark.parametrize(
    ("slug", "provider"),
    [("bedrock/byok", "bedrock"), ("tokenhub/hy3", "tokenhub")],
)
def test_provider_without_an_api_key_target_fails_registry_validation(
    tmp_path: Path, slug: str, provider: str
) -> None:
    """Bedrock, Vertex-style cloud chains and an unregistered label have no target."""
    settings = _settings(tmp_path, _bound_config(slug))
    registry = load_registry(settings=settings, repo_root=tmp_path)
    with pytest.raises(RegistryValidationError) as raised:
        registry.validate()
    message = str(raised.value)
    assert "reviewer2" in message
    assert "p0" in message
    assert slug in message
    assert provider in message


@pytest.mark.asyncio
async def test_a_bound_position_without_a_target_refuses_before_dispatch(
    tmp_path: Path,
) -> None:
    """A bound primary with an ``oauth`` provider is refused by the run path, not started.

    The review dispatch validates a bound primary before it reaches the chain, so
    the operator sees the registry error naming the agent, position and provider
    instead of a provider attempt keyed with a variable the run cannot place.
    """
    from mergecraft.agents.shared import AgentResult
    from mergecraft.mcp.tool_state import init_tool_state
    from mergecraft.review.pipeline.dispatch import dispatch_reviewer

    settings = _settings(
        tmp_path,
        {
            "models": [A],
            "providers": [
                {
                    "label": "anthropic",
                    "harness": "opencode",
                    "envIndex": 3,
                    "authKind": "oauth",
                }
            ],
            "agents": {
                "reviewer": {
                    "role": "reviewer",
                    "modelChain": [A],
                    "credentialEnv": [SOURCE],
                }
            },
        },
    )
    tool_state = init_tool_state(owner="local", name="demo", dir=str(tmp_path))
    started: list[str] = []

    async def run_once(slug: str) -> AgentResult:
        started.append(slug)
        return AgentResult(success=True, terminal_submission_received=True)

    with pytest.raises(RegistryValidationError) as raised:
        await dispatch_reviewer(
            settings,
            model_head=None,
            model_pin=False,
            tool_state=tool_state,
            run_once=run_once,
        )

    message = str(raised.value)
    primary = load_registry(settings=settings, repo_root=tmp_path).resolve_roles("reviewer")[0]
    assert f"agent {primary.agent_id!r}" in message
    assert "p0" in message
    assert A in message
    assert "anthropic" in message
    assert started == [], "a provider must not start for a position with no API-key target"


def test_a_bound_position_is_available_only_when_its_own_variable_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The provider's default key never satisfies a bound position."""
    from mergecraft.agents.resolution.credentials import SlotBinding, slot_status

    settings = RepoSettings.model_validate({"models": [A]})
    slot = SlotBinding(slug=A, source=SOURCE)

    monkeypatch.delenv(SOURCE, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "ambient-provider-key")
    unavailable = slot_status(slot, settings)
    assert unavailable.available is False
    assert unavailable.looked_for == (SOURCE,)

    monkeypatch.setenv(SOURCE, "slot-key-0-DO-NOT-LEAK")
    available = slot_status(slot, settings)
    assert available.available is True
    assert available.source == SOURCE
    assert available.looked_for == (SOURCE,)


def test_missing_variable_yields_the_existing_degradation_line_naming_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bound variable is the looked-for name in the existing degradation line."""
    from mergecraft.agents.resolution.credentials import collect_roster_credential_degradations

    monkeypatch.delenv(SOURCE, raising=False)
    settings = _settings(
        tmp_path,
        {
            "models": [A],
            "agents": {
                "reviewer2": {
                    "role": "reviewer",
                    "modelChain": [A],
                    "credentialEnv": [SOURCE],
                }
            },
        },
    )
    lines = collect_roster_credential_degradations(
        settings=settings,
        cwd=tmp_path,
        wired_providers=frozenset({"anthropic"}),
    )
    assert lines
    line = "\n".join(lines)
    assert "skipped for missing credentials" in line
    assert SOURCE.lower() in line.lower()


def test_unbound_positions_keep_the_four_route_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unbound reviewer still reports the provider's own env names, not a slot name."""
    from mergecraft.agents.resolution.credentials import collect_roster_credential_degradations

    monkeypatch.delenv(SOURCE, raising=False)
    for name in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    settings = _settings(
        tmp_path,
        {
            "models": [A],
            "agents": {
                "reviewer": {"role": "reviewer", "modelChain": [A]},
                "reviewer2": {
                    "role": "reviewer",
                    "modelChain": [A],
                    "credentialEnv": [SOURCE],
                },
            },
        },
    )
    lines = collect_roster_credential_degradations(
        settings=settings,
        cwd=tmp_path,
        wired_providers=frozenset({"anthropic"}),
    )
    by_agent = {agent: [] for agent in ("reviewer", "reviewer2")}
    for line in lines:
        for agent in by_agent:
            if f"reviewer {agent!r} slot" in line:
                by_agent[agent].append(line)
    assert by_agent["reviewer"], lines
    assert "anthropic_api_key" in by_agent["reviewer"][0].lower()
    assert by_agent["reviewer2"], lines
    assert SOURCE.lower() in by_agent["reviewer2"][0].lower()
