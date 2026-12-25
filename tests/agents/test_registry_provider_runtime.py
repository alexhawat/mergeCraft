"""RED tests for BE #481 — registry-only provider runtime resolution.

Wave plan: ``.ignorelocal/waves/open-issues-sweep-2026-08-24-b-provider-registry-wave-plan.md``
BE — test-creator. Pins: unknown provider → ``configuration_error`` (D4),
Nous via registry ``harness: opencode`` only, kill bare ``return "opencode"``
fallback, harness field respected per registry row, legacy ``NOUS_API_KEY`` shim (D7).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from tests.cli.support_provider_registry import (
    CUSTOM_REGISTRY_URL,
    NOUS_BASE_URL,
    NOUS_DEEPSEEK_V4,
    NOUS_TENCENT_HY3,
    bootstrap_nous_registry,
    clear_legacy_gateway_env,
    format_model_slug,
    scaffold_mergecraft_home,
    write_indexed_provider_secret,
    write_registry_provider_row,
)

from mergecraft.config.settings import RepoSettings, load_repo_settings
from mergecraft.main import _classify_error_outcome
from mergecraft.run_outcome import RunOutcome
from mergecraft.utils.agent_resolve import (
    ModelFallbackPolicyError,
    _agent_mode_for_slug,
    _harness_supports_provider,
    has_credentials_for_slug,
    resolve_harness,
    resolve_runtime_agent,
)

if TYPE_CHECKING:
    from pathlib import Path

    from _pytest.monkeypatch import MonkeyPatch

_UNKNOWN_SLUG = "acme-registry/unregistered-model"
_UNKNOWN_PROVIDER = "acme-registry"


def _configuration_error_types() -> tuple[type[BaseException], ...]:
    from mergecraft.main import _ConfigurationError

    return (ModelFallbackPolicyError, _ConfigurationError, ValueError)


# ── D4 / issue #481 — unknown provider is configuration_error ────────────────


def test_agent_mode_for_unknown_provider_raises_configuration_error() -> None:
    """Bare ``return "opencode"`` fallback must be gone for unknown providers."""
    with pytest.raises(_configuration_error_types(), match=r"configuration|unknown|provider"):
        _agent_mode_for_slug(_UNKNOWN_SLUG)


def test_resolve_harness_unknown_provider_raises_configuration_error() -> None:
    settings = RepoSettings.model_validate({"model": _UNKNOWN_SLUG})
    with pytest.raises(_configuration_error_types(), match=r"configuration|unknown|provider"):
        resolve_harness(settings, _UNKNOWN_SLUG)


def test_resolve_runtime_agent_unknown_provider_not_opencode(
    monkeypatch: MonkeyPatch,
) -> None:
    clear_legacy_gateway_env(monkeypatch)
    with pytest.raises(_configuration_error_types()):
        resolve_runtime_agent(model=_UNKNOWN_SLUG)


def test_classify_unknown_provider_error_maps_to_configuration_error() -> None:
    settings = RepoSettings.model_validate({"model": _UNKNOWN_SLUG})
    with pytest.raises(_configuration_error_types()) as exc_info:
        resolve_harness(settings, _UNKNOWN_SLUG)
    assert _classify_error_outcome(exc_info.value) is RunOutcome.configuration_error


def test_harness_supports_provider_rejects_unregistered_custom_provider() -> None:
    """Custom providers must be registered — no silent opencode allow-list bypass."""
    assert _harness_supports_provider("opencode", _UNKNOWN_PROVIDER) is False


# ── Nous works only via registry (harness: opencode) ───────────────────────


def test_nous_resolves_to_opencode_via_registry_harness(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    slug = bootstrap_nous_registry(tmp_path, monkeypatch, model_id=NOUS_TENCENT_HY3)
    settings = load_repo_settings(root=tmp_path, load_learnings_files=False)
    assert resolve_harness(settings, slug) == "opencode"
    agent = resolve_runtime_agent(model=slug, settings=settings)
    assert agent.name == "opencode"


def test_nous_credentials_from_indexed_registry_key_only(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    slug = bootstrap_nous_registry(tmp_path, monkeypatch, model_id=NOUS_DEEPSEEK_V4)
    load_repo_settings(root=tmp_path, load_learnings_files=False)
    assert has_credentials_for_slug(slug) is True
    monkeypatch.delenv("LLM_PROVIDER_1_API_KEY", raising=False)
    assert has_credentials_for_slug(slug) is False


def test_nous_without_registry_entry_raises_configuration_error(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    scaffold_mergecraft_home(tmp_path)
    monkeypatch.chdir(tmp_path)
    clear_legacy_gateway_env(monkeypatch)
    slug = format_model_slug("nous", NOUS_TENCENT_HY3)
    settings = load_repo_settings(root=tmp_path, load_learnings_files=False)
    with pytest.raises(_configuration_error_types(), match=r"configuration|provider|registry"):
        resolve_runtime_agent(model=slug, settings=settings)


def test_resolve_gateway_endpoint_uses_registry_url_not_preset(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    from mergecraft.agents.openai_compatible_gateways import resolve_gateway_endpoint

    slug = bootstrap_nous_registry(
        tmp_path,
        monkeypatch,
        url=CUSTOM_REGISTRY_URL,
        model_id=NOUS_TENCENT_HY3,
        api_key="registry-url-canary-key",
    )
    endpoint = resolve_gateway_endpoint(slug)
    assert endpoint is not None
    provider_id, base_url, api_key = endpoint
    assert provider_id == "nous"
    assert base_url == CUSTOM_REGISTRY_URL
    assert base_url != NOUS_BASE_URL
    assert api_key == "registry-url-canary-key"


# ── Harness field respected per registry row (#481 acceptance) ────────────────

_HARNESS_REGISTRY_CASES = (
    pytest.param(
        "opencode",
        "openai",
        "openai/gpt-5.3-codex",
        id="openai-registry-overrides-codex-inference",
    ),
    pytest.param(
        "opencode",
        "anthropic",
        "anthropic/claude-sonnet",
        id="anthropic-registry-overrides-claude-inference",
    ),
    pytest.param(
        "opencode",
        "google",
        "google/gemini-3.1-pro-preview",
        id="google-registry-overrides-gemini-inference",
    ),
    pytest.param(
        "opencode",
        "cursor",
        "cursor/cloud-agent",
        id="cursor-registry-overrides-cursor-inference",
    ),
)


def _bootstrap_registry_harness(
    tmp_path: Path, monkeypatch: MonkeyPatch, *, harness: str, label: str, url: str | None = None
) -> None:
    """Register ``label`` with ``harness`` and its indexed key."""
    scaffold_mergecraft_home(tmp_path)
    monkeypatch.chdir(tmp_path)
    clear_legacy_gateway_env(monkeypatch)
    write_registry_provider_row(
        tmp_path,
        label=label,
        harness=harness,
        env_index=1,
        url=url,
    )
    write_indexed_provider_secret(
        tmp_path,
        env_index=1,
        label=label,
        api_key=f"{label}-registry-test-key",
    )
    monkeypatch.setenv(f"LLM_PROVIDER_{1}", label)
    monkeypatch.setenv(f"LLM_PROVIDER_{1}_API_KEY", f"{label}-registry-test-key")


def test_registry_incompatible_harness_is_a_configuration_error(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    _bootstrap_registry_harness(
        tmp_path, monkeypatch, harness="codex", label="acme", url=CUSTOM_REGISTRY_URL
    )
    settings = load_repo_settings(root=tmp_path, load_learnings_files=False)
    with pytest.raises(_configuration_error_types(), match=r"configuration|incompatible|harness"):
        resolve_harness(settings, "acme/gateway-model-1")


@pytest.mark.parametrize(("harness", "label", "slug"), _HARNESS_REGISTRY_CASES)
def test_registry_declared_harness_respected_at_runtime(
    tmp_path: Path, monkeypatch: MonkeyPatch, harness: str, label: str, slug: str
) -> None:
    _bootstrap_registry_harness(tmp_path, monkeypatch, harness=harness, label=label)
    if label == "openai":
        monkeypatch.setenv("CODEX_AUTH_JSON", '{"access_token":"test-token"}')
    elif label == "anthropic":
        monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "oauth-test-token")
    elif label == "google":
        monkeypatch.setenv("GEMINI_API_KEY", "gemini-test-key")
    elif label == "cursor":
        monkeypatch.setenv("CURSOR_API_KEY", "cursor-test-key")

    settings = load_repo_settings(root=tmp_path, load_learnings_files=False)
    resolved = resolve_harness(settings, slug)
    assert resolved == harness, (
        f"registry harness {harness!r} must win over inference for {slug!r}; got {resolved!r}"
    )


# ── D7 — legacy NOUS_API_KEY honoured with deprecation warning ──────────────


def test_legacy_nous_api_key_no_longer_grants_a_registered_nous_provider(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """The flat ``NOUS_API_KEY`` shim is gone; only the indexed key counts."""
    slug = bootstrap_nous_registry(tmp_path, monkeypatch, model_id=NOUS_TENCENT_HY3)
    monkeypatch.delenv("LLM_PROVIDER_1_API_KEY", raising=False)
    monkeypatch.setenv("NOUS_API_KEY", "legacy-nous-key")

    assert has_credentials_for_slug(slug) is False


# ── PR #498 review — global `harness: opencode` with a known catalog provider ──


@pytest.mark.parametrize("provider", ["xai", "deepseek", "moonshotai", "openrouter"])
def test_global_opencode_harness_rejects_non_native_known_provider(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    provider: str,
) -> None:
    """A repo-wide ``harness: opencode`` fails closed for a non-native provider.

    ``_OPENCODE_NATIVE_PROVIDERS`` is only ``{openai, anthropic}``. The old
    ``provider not in _KNOWN_CATALOG_PROVIDERS`` escape hatch is gone, so these
    providers now raise ``configuration_error`` rather than silently running on
    a harness that cannot serve them.
    """
    scaffold_mergecraft_home(tmp_path, config_body="harness: opencode\nmodels: []")
    monkeypatch.chdir(tmp_path)
    settings = load_repo_settings(root=tmp_path, load_learnings_files=False)
    assert settings.harness == "opencode"

    with pytest.raises(ModelFallbackPolicyError, match="incompatible"):
        resolve_harness(settings, f"{provider}/some-model")


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_global_opencode_harness_still_serves_native_providers(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    provider: str,
) -> None:
    scaffold_mergecraft_home(tmp_path, config_body="harness: opencode\nmodels: []")
    monkeypatch.chdir(tmp_path)
    settings = load_repo_settings(root=tmp_path, load_learnings_files=False)
    assert resolve_harness(settings, f"{provider}/some-model") == "opencode"
