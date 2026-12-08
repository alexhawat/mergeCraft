"""``credentialEnv`` on an agent binding: shape, length and refused names (D1, D2, D10).

Every test here is RED on the base and green after W2. On the base the field is
an unknown key (``extra_forbidden``), so the tests assert the *specific*
message the feature's validator must produce — the offending name, both list
lengths, or the ``modelChain``/``model`` conflict — and never the generic
extra-key refusal.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from mergecraft.config.settings import load_repo_settings
from tests.cli.support_agent_roster import write_config

A = "anthropic/claude-sonnet"
B = "openai/gpt-5.3-codex"
MODEL_HEAD = "google/gemini-3.1-pro-preview"


def _entry(
    *,
    model_chain: list[str] | None,
    credential_env: list[str] | None,
    model: str | None = None,
) -> dict[str, Any]:
    entry: dict[str, Any] = {"role": "reviewer"}
    if model_chain is not None:
        entry["modelChain"] = model_chain
    if credential_env is not None:
        entry["credentialEnv"] = credential_env
    if model is not None:
        entry["model"] = model
    return entry


def _write(tmp_path: Path, entry: dict[str, Any]) -> None:
    write_config(
        tmp_path,
        yaml.safe_dump(
            {
                "models": [A, B],
                "agents": {
                    "reviewer": entry,
                    "unbound": {"role": "reviewer", "modelChain": [B]},
                },
            }
        ),
    )


def _load(tmp_path: Path) -> Any:
    return load_repo_settings(root=tmp_path, load_learnings_files=False)


def _refused(tmp_path: Path, entry: dict[str, Any]) -> str:
    _write(tmp_path, entry)
    with pytest.raises(ValidationError) as raised:
        _load(tmp_path)
    return str(raised.value)


@pytest.mark.parametrize(
    "name",
    ["review_key", "0KEY", "A-B", "K" * 102, ""],
    ids=["lower-case", "leading-digit", "hyphen", "too-long", "empty"],
)
@pytest.mark.xfail(reason="green after W2: credentialEnv name pattern", strict=True)
def test_names_must_match_the_pattern(tmp_path: Path, name: str) -> None:
    """A name outside ``^[A-Z][A-Z0-9_]{0,100}$`` is refused by the field."""
    message = _refused(
        tmp_path,
        _entry(model_chain=[A], credential_env=[name]),
    )
    assert "credentialEnv" in message
    assert "Extra inputs are not permitted" not in message


@pytest.mark.xfail(reason="green after W2: credentialEnv length", strict=True)
def test_length_must_equal_model_chain_length(tmp_path: Path) -> None:
    """One name for a two-position chain is refused, naming both lengths."""
    message = _refused(
        tmp_path,
        _entry(model_chain=[A, B], credential_env=["REVIEW_KEY_0"]),
    )
    assert "credentialEnv" in message
    assert "1" in message
    assert "2" in message
    assert "Extra inputs are not permitted" not in message


@pytest.mark.xfail(reason="green after W2: credentialEnv requires modelChain", strict=True)
def test_requires_model_chain(tmp_path: Path) -> None:
    """``credentialEnv`` without ``modelChain`` is refused, naming the missing key."""
    message = _refused(
        tmp_path,
        _entry(model_chain=None, credential_env=["REVIEW_KEY_0"]),
    )
    assert "modelChain" in message
    assert "Extra inputs are not permitted" not in message


@pytest.mark.xfail(reason="green after W2: credentialEnv conflicts with model", strict=True)
def test_model_with_credential_env_is_refused(tmp_path: Path) -> None:
    """``model:`` together with ``credentialEnv`` is refused."""
    message = _refused(
        tmp_path,
        _entry(model_chain=[A], credential_env=["REVIEW_KEY_0"], model=MODEL_HEAD),
    )
    assert "model" in message
    assert "credentialEnv" in message
    assert "Extra inputs are not permitted" not in message


@pytest.mark.parametrize(
    "name",
    [
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "INPUT_TOKEN",
        "MERGECRAFT_MCP_TOKEN",
        "ACTIONS_ID_TOKEN_REQUEST_TOKEN",
        "RUNNER_TRACKING_ID",
        "PATH",
    ],
)
@pytest.mark.xfail(reason="green after W2: refused credentialEnv names", strict=True)
def test_runner_and_action_names_are_refused(tmp_path: Path, name: str) -> None:
    """A runner/action variable or a safe passthrough is refused by name."""
    message = _refused(
        tmp_path,
        _entry(model_chain=[A], credential_env=[name]),
    )
    assert name in message
    assert "credentialEnv" in message
    assert "Extra inputs are not permitted" not in message


@pytest.mark.xfail(reason="green after W2: repeated model accepted", strict=True)
def test_the_same_model_twice_is_accepted_with_two_names(tmp_path: Path) -> None:
    """A three-position chain may name one model twice with two keys."""
    _write(
        tmp_path,
        _entry(
            model_chain=[A, A, B], credential_env=["REVIEW_KEY_0", "REVIEW_KEY_1", "REVIEW_KEY_2"]
        ),
    )
    settings = _load(tmp_path)
    assert settings.agents["reviewer"].credential_env == [
        "REVIEW_KEY_0",
        "REVIEW_KEY_1",
        "REVIEW_KEY_2",
    ]


@pytest.mark.xfail(reason="green after W2: binding carries the names", strict=True)
def test_binding_carries_the_names_in_order(tmp_path: Path) -> None:
    """The registry binding copies ``credentialEnv`` in the entry's order."""
    from mergecraft.agents.registry import AgentRole, load_registry

    _write(
        tmp_path,
        _entry(model_chain=[A, B], credential_env=["REVIEW_KEY_0", "REVIEW_KEY_1"]),
    )
    settings = _load(tmp_path)
    registry = load_registry(settings=settings, repo_root=tmp_path)
    binding = registry.resolve_roles(AgentRole.reviewer)[0]
    assert binding.credential_env == ("REVIEW_KEY_0", "REVIEW_KEY_1")


@pytest.mark.xfail(reason="green after W2: default binding has no slot names", strict=True)
def test_a_default_binding_has_none(tmp_path: Path) -> None:
    """A default and a bundled lens binding carry ``credential_env == ()``."""
    from mergecraft.agents.registry import AgentRole, load_registry

    write_config(tmp_path, f"models:\n  - {A}\n")
    settings = _load(tmp_path)
    registry = load_registry(settings=settings, repo_root=tmp_path)

    reviewer = registry.resolve_role(AgentRole.reviewer)
    assert reviewer.credential_env == ()
    lens_bindings = registry.iter_lens_bindings()
    assert lens_bindings
    assert all(binding.credential_env == () for binding in lens_bindings)


@pytest.mark.xfail(reason="green after W2: load_roster validates credentialEnv", strict=True)
def test_load_roster_refuses_a_bad_credential_env_with_the_agent_prefix() -> None:
    """The roster listing path validates the entry and names ``agents.<name>:``."""
    from mergecraft.config.agent_roster import AgentRosterError, load_roster

    raw = {
        "models": [A, B],
        "agents": {
            "reviewer": {
                "role": "reviewer",
                "modelChain": [A, B],
                "credentialEnv": ["REVIEW_KEY_0"],
            }
        },
    }
    with pytest.raises(AgentRosterError) as raised:
        load_roster(raw)
    assert str(raised.value).startswith("agents.reviewer:")
