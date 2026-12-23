"""Operator-approved addition (2026-12-16): Codex broker token uses ``CODEX_API_KEY``.

Codex 0.174 does not send ``OPENAI_API_KEY`` as its sign-in; it sends
``CODEX_API_KEY``. A brokered run must hand Codex the per-run throwaway there,
never the live parent key, and treat ``CODEX_API_KEY`` like ``OPENAI_API_KEY``
where credentials are stripped, redacted, rejected on forks or listed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from tests.agents.support_codex_credential_broker import (
    brokered_codex_context,
    parse_codex_config,
    prepare_codex_brokered_run,
)
from tests.security.support_agent_isolation import (
    REAL_OPENAI_API_KEY_FIXTURE,
    capture_loguru_messages,
)

pytestmark = pytest.mark.usefixtures("offline_upstream_resolution")

CODEX_API_KEY_ENV = "CODEX_API_KEY"
AMBIENT_CODEX_API_KEY = "sk-ambient-codex-api-key-placeholder"
CLI_SECRET_CANARY = "plain-broker-token-canary"


def _codex_home_files(env: dict[str, str]) -> dict[Path, str]:
    home = Path(env["CODEX_HOME"])
    return {
        path: path.read_text(encoding="utf-8", errors="replace")
        for path in home.rglob("*")
        if path.is_file()
    }


def test_broker_hands_throwaway_to_codex_as_codex_api_key_not_real_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The broker throwaway reaches Codex through ``CODEX_API_KEY``; the real key reaches nowhere."""
    monkeypatch.setenv("OPENAI_API_KEY", REAL_OPENAI_API_KEY_FIXTURE)
    monkeypatch.delenv("CODEX_AUTH_JSON", raising=False)
    monkeypatch.delenv(CODEX_API_KEY_ENV, raising=False)
    ctx = brokered_codex_context(tmp_path)

    with capture_loguru_messages() as logs, prepare_codex_brokered_run(ctx) as prepared:
        env = prepared.agent_env
        throwaway = env.get(CODEX_API_KEY_ENV)
        assert throwaway, "the broker throwaway must reach Codex as CODEX_API_KEY"
        assert throwaway != REAL_OPENAI_API_KEY_FIXTURE
        assert "OPENAI_API_KEY" not in env
        assert REAL_OPENAI_API_KEY_FIXTURE not in env.values()
        files = _codex_home_files(env)
        assert files, "the isolated CODEX_HOME must hold the run's config and instructions"
        leaks = sorted(
            str(path) for path, text in files.items() if REAL_OPENAI_API_KEY_FIXTURE in text
        )
        assert not leaks, f"live parent key reached {leaks}"

    assert REAL_OPENAI_API_KEY_FIXTURE not in "\n".join(logs)


def test_ambient_codex_api_key_cannot_replace_broker_token(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An ambient ``CODEX_API_KEY`` is stripped, not handed to Codex in place of the broker token."""
    monkeypatch.setenv("OPENAI_API_KEY", REAL_OPENAI_API_KEY_FIXTURE)
    monkeypatch.setenv(CODEX_API_KEY_ENV, AMBIENT_CODEX_API_KEY)
    monkeypatch.delenv("CODEX_AUTH_JSON", raising=False)
    ctx = brokered_codex_context(tmp_path)

    with capture_loguru_messages() as logs, prepare_codex_brokered_run(ctx) as prepared:
        env = prepared.agent_env
        throwaway = env.get(CODEX_API_KEY_ENV)
        assert throwaway, "the broker throwaway must reach Codex as CODEX_API_KEY"
        assert throwaway not in {REAL_OPENAI_API_KEY_FIXTURE, AMBIENT_CODEX_API_KEY}
        assert AMBIENT_CODEX_API_KEY not in env.values()
        assert "OPENAI_API_KEY" not in env
        assert REAL_OPENAI_API_KEY_FIXTURE not in env.values()
        files = _codex_home_files(env)
        live_leaks = sorted(
            str(path) for path, text in files.items() if REAL_OPENAI_API_KEY_FIXTURE in text
        )
        ambient_leaks = sorted(
            str(path) for path, text in files.items() if AMBIENT_CODEX_API_KEY in text
        )
        assert not live_leaks, f"live key reached {live_leaks}"
        assert not ambient_leaks, f"ambient key reached {ambient_leaks}"

    joined_logs = "\n".join(logs)
    assert REAL_OPENAI_API_KEY_FIXTURE not in joined_logs
    assert AMBIENT_CODEX_API_KEY not in joined_logs


def test_codex_config_excludes_broker_credentials_from_started_commands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Commands Codex starts do not inherit ``CODEX_API_KEY`` (or ``OPENAI_API_KEY``)."""
    monkeypatch.setenv("OPENAI_API_KEY", REAL_OPENAI_API_KEY_FIXTURE)
    monkeypatch.delenv("CODEX_AUTH_JSON", raising=False)
    ctx = brokered_codex_context(tmp_path)

    with prepare_codex_brokered_run(ctx) as prepared:
        env = prepared.agent_env
        config = parse_codex_config(Path(env["CODEX_HOME"]) / "config.toml")

    policy: Any = config.get("shell_environment_policy")
    assert isinstance(policy, dict), "config.toml must carry shell_environment_policy"
    assert policy.get("ignore_default_excludes") is False
    filters = policy.get("filters")
    assert isinstance(filters, dict)
    assert filters.get("CODEX_API_KEY") == "exclude"
    assert filters.get("OPENAI_API_KEY") == "exclude"


def test_broker_auth_diagnostic_names_codex_api_key_not_openai_api_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The API-key diagnostic names the variable Codex 0.174 actually sends."""
    monkeypatch.setenv("OPENAI_API_KEY", REAL_OPENAI_API_KEY_FIXTURE)
    monkeypatch.delenv("CODEX_AUTH_JSON", raising=False)
    ctx = brokered_codex_context(tmp_path)

    with capture_loguru_messages() as logs, prepare_codex_brokered_run(ctx):
        pass

    joined = "\n".join(logs)
    assert "using CODEX_API_KEY for Codex CLI authentication" in joined
    assert "using OPENAI_API_KEY for Codex CLI authentication" not in joined
    assert REAL_OPENAI_API_KEY_FIXTURE not in joined


def test_codex_api_key_is_stripped_and_listed_as_provider_credential(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``CODEX_API_KEY`` is in the credential authority and cannot be allowlisted through."""
    from mergecraft.config.runtime_provider_registry import provider_credential_env_names
    from mergecraft.utils.secrets import (
        PROVIDER_KEY_ENV_VARS,
        build_agent_env,
        clear_env_allowlist,
        filter_env,
        set_env_allowlist,
    )

    assert CODEX_API_KEY_ENV in provider_credential_env_names()
    assert CODEX_API_KEY_ENV in PROVIDER_KEY_ENV_VARS
    clear_env_allowlist()
    try:
        set_env_allowlist(f"{CODEX_API_KEY_ENV}\nMY_SAFE_EXTRA")
        monkeypatch.setenv("PATH", "/bin")
        monkeypatch.setenv(CODEX_API_KEY_ENV, CLI_SECRET_CANARY)
        monkeypatch.setenv("MY_SAFE_EXTRA", "kept")
        assert CODEX_API_KEY_ENV not in filter_env()
        env = build_agent_env("codex")
        assert CODEX_API_KEY_ENV not in env
        assert env["MY_SAFE_EXTRA"] == "kept"
    finally:
        clear_env_allowlist()


def test_codex_api_key_is_rejected_on_fork_head() -> None:
    """Fork-head credential invariant treats ``CODEX_API_KEY`` like ``OPENAI_API_KEY``."""
    from tests.analyzers.support import FORK_PULL_REQUEST_EVENT
    from tests.trust_credentials.support import import_action_symbol

    from mergecraft.action.inputs import ForkCredentialInvariantError

    validate = import_action_symbol("validate_fork_credential_invariant")
    with pytest.raises(ForkCredentialInvariantError):
        validate(event=FORK_PULL_REQUEST_EVENT, env={CODEX_API_KEY_ENV: CLI_SECRET_CANARY})


def test_cli_argv_redacts_codex_api_key_value() -> None:
    """Tracing redaction treats ``CODEX_API_KEY`` like ``OPENAI_API_KEY``."""
    from mergecraft.tracing.redaction import REDACTED, redact_cli_argv

    redacted = redact_cli_argv(["mergecraft", "run", CODEX_API_KEY_ENV, CLI_SECRET_CANARY])
    assert CLI_SECRET_CANARY not in redacted
    assert REDACTED in redacted


def test_doctor_lists_codex_api_key_as_a_secret_env_key() -> None:
    """``mergecraft doctor`` checks and redacts the new credential variable."""
    from mergecraft.cli import doctor_cmd

    assert CODEX_API_KEY_ENV in doctor_cmd._SECRET_ENV_KEYS


def test_non_broker_codex_path_keeps_its_openai_api_key_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Characterisation: without a broker, Codex still gets ``OPENAI_API_KEY`` and no injected key."""
    from mergecraft.agents import codex

    monkeypatch.delenv("CODEX_AUTH_JSON", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", REAL_OPENAI_API_KEY_FIXTURE)
    monkeypatch.setenv(CODEX_API_KEY_ENV, AMBIENT_CODEX_API_KEY)
    ctx = brokered_codex_context(tmp_path)
    monkeypatch.setattr(codex, "active_broker_handle", lambda: None)

    env = codex._build_env(ctx)

    assert env.get("OPENAI_API_KEY") == REAL_OPENAI_API_KEY_FIXTURE
    assert CODEX_API_KEY_ENV not in env
