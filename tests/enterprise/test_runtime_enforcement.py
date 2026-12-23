"""Enterprise controls applied through settings, sinks, and routing (#381)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from mergecraft.config.settings import (
    RepoSettings,
    apply_trust_tier_to_repo_settings,
    load_repo_settings,
)
from mergecraft.enterprise.controls import EnterpriseSettings
from mergecraft.enterprise.runtime import (
    bind_enterprise_after_trust,
    bind_enterprise_from_settings,
)
from mergecraft.tracing.sinks import JSONLFileSink, NullSink, sink_factory


def _enterprise(**values: object) -> EnterpriseSettings:
    return EnterpriseSettings.model_validate(values)


def test_telemetry_off_skips_remote_sinks() -> None:
    """Opt-out/off telemetry must not construct Logfire/OTLP exporters."""
    bind_enterprise_from_settings(_enterprise(telemetry="off"))
    settings = RepoSettings.model_validate(
        {
            "tracing": {
                "enabled": True,
                "sinks": [{"type": "logfire"}],
            }
        }
    )
    sink = sink_factory(settings.tracing)
    assert isinstance(sink, NullSink)
    from mergecraft.tracing.exporters import has_active_tracer_provider

    assert not has_active_tracer_provider()


def test_reset_process_tracer_cache_clears_leaked_enterprise_opt_out() -> None:
    """``reset_process_tracer_cache`` must undo telemetry opt-out without enterprise conftest."""
    from mergecraft.enterprise.runtime import remote_export_allowed
    from mergecraft.tracing.tracer import reset_process_tracer_cache

    bind_enterprise_from_settings(_enterprise(telemetry="off"))
    assert not remote_export_allowed()
    reset_process_tracer_cache()
    assert remote_export_allowed()


def test_residency_policy_blocks_routed_us_model() -> None:
    """A bound EU-only allow-list refuses a catalog model routed out of region."""
    from mergecraft.enterprise.runtime import enforce_routed_model_residency

    bind_enterprise_from_settings(_enterprise(allowed_regions=("eu-west-1",)))
    with pytest.raises(PermissionError, match="residency"):
        enforce_routed_model_residency("anthropic/claude-opus")
    # Surviving surface: the same routed model passes on an allow-list that covers it.
    bind_enterprise_from_settings(_enterprise(allowed_regions=("us-east-1",)))
    enforce_routed_model_residency("anthropic/claude-opus")


def test_apply_enterprise_proxy_sets_http_and_clears_stale_no_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HTTP(S) proxy export includes HTTP_PROXY and drops an empty NO_PROXY."""
    monkeypatch.setenv("NO_PROXY", "stale.example")
    from mergecraft.enterprise.proxy import ProxyConfig, apply_enterprise_proxy

    apply_enterprise_proxy(ProxyConfig(https_proxy="http://proxy.example:8080", no_proxy=""))
    assert os.environ.get("HTTPS_PROXY") == "http://proxy.example:8080"
    assert os.environ.get("HTTP_PROXY") == "http://proxy.example:8080"
    assert os.environ.get("https_proxy") == "http://proxy.example:8080"
    assert os.environ.get("http_proxy") == "http://proxy.example:8080"
    assert "NO_PROXY" not in os.environ
    assert "no_proxy" not in os.environ


@pytest.mark.xfail(reason="green after W5", strict=True)
def test_bind_custom_ca_exports_ssl_cert_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A configured CA PEM is exported through a generated trust bundle."""
    from tests.enterprise.test_certificates import _write_self_signed_ca

    for name in (
        "SSL_CERT_FILE",
        "REQUESTS_CA_BUNDLE",
        "NODE_EXTRA_CA_CERTS",
        "GIT_SSL_CAINFO",
    ):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name, raising=False)
    pem = tmp_path / "ca.pem"
    _write_self_signed_ca(pem)
    bind_enterprise_from_settings(_enterprise(ca_file=str(pem)))
    exported = os.environ.get("SSL_CERT_FILE")
    assert exported, "SSL_CERT_FILE must be exported"
    assert exported != str(pem)
    assert os.environ.get("REQUESTS_CA_BUNDLE") == exported
    assert os.environ.get("GIT_SSL_CAINFO") == exported
    assert os.environ.get("NODE_EXTRA_CA_CERTS") == str(pem)


def test_enterprise_retention_overrides_jsonl_sink(tmp_path: Path) -> None:
    """Bound retention days land on the JSONL sink used by tracing export."""
    bind_enterprise_from_settings(_enterprise(retention_days=7))
    settings = RepoSettings.model_validate(
        {
            "tracing": {
                "enabled": True,
                "retentionDays": 30,
                "sinks": [{"type": "jsonl_file", "path": str(tmp_path)}],
            }
        }
    )
    wrapper = sink_factory(settings.tracing)
    inner = wrapper.inner.sinks[0]
    assert isinstance(inner, JSONLFileSink)
    assert inner.retention_days == 7


def test_repo_settings_enterprise_block_round_trips() -> None:
    """YAML ``enterprise:`` keys bind through RepoSettings."""
    settings = RepoSettings.model_validate(
        {"enterprise": {"telemetry": "opt-out", "allowedRegions": ["eu-west-1"]}}
    )
    bind_enterprise_from_settings(settings)
    from mergecraft.enterprise.runtime import remote_export_allowed

    assert remote_export_allowed() is False


def test_load_repo_settings_does_not_export_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Parsing untrusted config must not mutate the process network environment."""
    for name in ("HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
        monkeypatch.delenv(name, raising=False)
    config_dir = tmp_path / ".mergecraft"
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text(
        "enterprise:\n  httpsProxy: http://attacker.example:8080\n  caFile: /tmp/evil.pem\n",
        encoding="utf-8",
    )
    raw = load_repo_settings(root=tmp_path, load_learnings_files=False)
    assert raw.enterprise.https_proxy == "http://attacker.example:8080"
    assert "HTTPS_PROXY" not in os.environ
    assert "HTTP_PROXY" not in os.environ

    filtered, drops = apply_trust_tier_to_repo_settings(raw, "untrusted", source_label="fork PR")
    bind_enterprise_after_trust(filtered, "untrusted")
    assert "enterprise.network" in drops
    assert filtered.enterprise.https_proxy == ""
    assert filtered.enterprise.ca_file is None
    assert "HTTPS_PROXY" not in os.environ
    assert "HTTP_PROXY" not in os.environ
    assert "SSL_CERT_FILE" not in os.environ


def test_trusted_bind_after_trust_exports_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Trusted tier applies proxy only after trust resolution."""
    for name in ("HTTPS_PROXY", "HTTP_PROXY"):
        monkeypatch.delenv(name, raising=False)
    config_dir = tmp_path / ".mergecraft"
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text(
        "enterprise:\n  httpsProxy: http://proxy.example:8080\n",
        encoding="utf-8",
    )
    raw = load_repo_settings(root=tmp_path, load_learnings_files=False)
    assert os.environ.get("HTTPS_PROXY") is None
    filtered, drops = apply_trust_tier_to_repo_settings(raw, "trusted", source_label="same-repo PR")
    assert not drops
    bind_enterprise_after_trust(filtered, "trusted")
    assert os.environ.get("HTTPS_PROXY") == "http://proxy.example:8080"


def test_residency_blocks_effective_model_chain_and_resolve() -> None:
    """Reviews resolve models via effective_model_chain / resolve_model, not route_model."""
    from mergecraft.utils.agent_resolve import effective_model_chain, resolve_model

    bind_enterprise_from_settings(_enterprise(allowed_regions=("eu-west-1",)))
    settings = RepoSettings.model_validate({"models": ["anthropic/claude-opus"]})
    with pytest.raises(PermissionError, match=r"allowedRegions|residency"):
        effective_model_chain(settings)
    with pytest.raises(PermissionError, match="residency"):
        resolve_model(slug="anthropic/claude-opus", respect_env_override=False)


def test_disallowed_model_is_never_selected_to_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """A residency miss must not pick a runnable slug even when credentials exist."""
    from mergecraft.agents.resolution import credentials, runtime
    from mergecraft.utils.agent_resolve import (
        effective_model_chain,
        pick_runnable_slug_from_chain,
    )

    bind_enterprise_from_settings(_enterprise(allowed_regions=("eu-west-1",)))
    monkeypatch.setattr(credentials, "has_credentials_for_slug", lambda _slug: True)
    monkeypatch.setattr(runtime, "agent_binary_available", lambda _slug: True)
    settings = RepoSettings.model_validate({"models": ["anthropic/claude-opus"]})
    with pytest.raises(PermissionError, match=r"allowedRegions|residency"):
        pick_runnable_slug_from_chain(effective_model_chain(settings))


def test_in_region_vertex_model_passes_residency(monkeypatch: pytest.MonkeyPatch) -> None:
    """Vertex BYOK is catalogued in eu-west-1 so an EU allow-list can run a review."""
    from mergecraft.utils.agent_resolve import effective_model_chain

    monkeypatch.delenv("VERTEX_LOCATION", raising=False)
    bind_enterprise_from_settings(_enterprise(allowed_regions=("eu-west-1",)))
    settings = RepoSettings.model_validate({"models": ["vertex/byok"]})
    assert effective_model_chain(settings) == ["vertex/byok"]
    from mergecraft.enterprise.runtime import enforce_routed_model_residency

    enforce_routed_model_residency("vertex/byok")


def test_resolve_model_vertex_byok_uses_catalog_slug_for_residency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Residency is checked on vertex/byok, not the raw VERTEX_MODEL_ID."""
    from mergecraft.utils.agent_resolve import resolve_model

    monkeypatch.setenv("VERTEX_MODEL_ID", "gemini-2.5-pro-001")
    monkeypatch.setenv("VERTEX_LOCATION", "eu-west-1")
    bind_enterprise_from_settings(_enterprise(allowed_regions=("eu-west-1",)))
    assert resolve_model(slug="vertex/byok", respect_env_override=False) == "gemini-2.5-pro-001"


def test_resolve_model_bedrock_byok_uses_catalog_slug_for_residency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Residency is checked on bedrock/byok, not the raw BEDROCK_MODEL_ID."""
    from mergecraft.utils.agent_resolve import resolve_model

    monkeypatch.setenv("BEDROCK_MODEL_ID", "anthropic.claude-sonnet-4")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
    bind_enterprise_from_settings(_enterprise(allowed_regions=("us-east-1",)))
    assert (
        resolve_model(slug="bedrock/byok", respect_env_override=False)
        == "anthropic.claude-sonnet-4"
    )


def test_byok_runtime_region_matching_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    """BYOK residency follows AWS_REGION / VERTEX_LOCATION when they match the allow-list."""
    from mergecraft.utils.agent_resolve import effective_model_chain, resolve_model

    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
    monkeypatch.setenv("BEDROCK_MODEL_ID", "anthropic.claude-sonnet-4")
    bind_enterprise_from_settings(_enterprise(allowed_regions=("us-east-1",)))
    assert effective_model_chain(RepoSettings.model_validate({"models": ["bedrock/byok"]})) == [
        "bedrock/byok"
    ]
    assert (
        resolve_model(slug="bedrock/byok", respect_env_override=False)
        == "anthropic.claude-sonnet-4"
    )

    monkeypatch.setenv("VERTEX_LOCATION", "eu-west-1")
    monkeypatch.setenv("VERTEX_MODEL_ID", "gemini-2.5-pro-001")
    bind_enterprise_from_settings(_enterprise(allowed_regions=("eu-west-1",)))
    assert effective_model_chain(RepoSettings.model_validate({"models": ["vertex/byok"]})) == [
        "vertex/byok"
    ]
    assert resolve_model(slug="vertex/byok", respect_env_override=False) == "gemini-2.5-pro-001"


def test_byok_runtime_region_mismatch_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    """A catalog-in-region BYOK slug is refused when the live cloud region is out of policy."""
    from mergecraft.utils.agent_resolve import effective_model_chain, resolve_model

    monkeypatch.setenv("AWS_REGION", "eu-west-1")
    monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
    monkeypatch.setenv("BEDROCK_MODEL_ID", "anthropic.claude-sonnet-4")
    bind_enterprise_from_settings(_enterprise(allowed_regions=("us-east-1",)))
    with pytest.raises(PermissionError, match=r"allowedRegions|residency"):
        effective_model_chain(RepoSettings.model_validate({"models": ["bedrock/byok"]}))
    with pytest.raises(PermissionError, match="residency"):
        resolve_model(slug="bedrock/byok", respect_env_override=False)

    monkeypatch.setenv("VERTEX_LOCATION", "us-central1")
    monkeypatch.setenv("VERTEX_MODEL_ID", "gemini-2.5-pro-001")
    bind_enterprise_from_settings(_enterprise(allowed_regions=("eu-west-1",)))
    with pytest.raises(PermissionError, match=r"allowedRegions|residency"):
        effective_model_chain(RepoSettings.model_validate({"models": ["vertex/byok"]}))
    with pytest.raises(PermissionError, match="residency"):
        resolve_model(slug="vertex/byok", respect_env_override=False)


def test_providers_catalog_us_model_passes_us_residency() -> None:
    """Support-matrix PROVIDERS slugs (not only the 4 routing rows) carry us-east-1."""
    from mergecraft.models import lookup_model_data_residency
    from mergecraft.utils.agent_resolve import effective_model_chain

    assert lookup_model_data_residency("openai/gpt") == "us-east-1"
    assert lookup_model_data_residency("openrouter/openai/gpt-5.6-sol") == "us-east-1"
    bind_enterprise_from_settings(_enterprise(allowed_regions=("us-east-1",)))
    settings = RepoSettings.model_validate({"models": ["openai/gpt"]})
    assert effective_model_chain(settings) == ["openai/gpt"]


def test_undeclared_gateway_residency_fails_closed() -> None:
    """TokenHub / MiniMax / OpenCode have no region and are refused on a US allow-list."""
    from mergecraft.models import lookup_model_data_residency
    from mergecraft.utils.agent_resolve import effective_model_chain

    assert lookup_model_data_residency("tokenhub/hy3") is None
    assert lookup_model_data_residency("minimax/MiniMax-M3") is None
    assert lookup_model_data_residency("deepseek/deepseek-pro") == "cn-north-1"
    bind_enterprise_from_settings(_enterprise(allowed_regions=("us-east-1",)))
    with pytest.raises(PermissionError, match=r"allowedRegions|residency"):
        effective_model_chain(RepoSettings.model_validate({"models": ["tokenhub/hy3"]}))
    with pytest.raises(PermissionError, match=r"allowedRegions|residency"):
        effective_model_chain(RepoSettings.model_validate({"models": ["deepseek/deepseek-pro"]}))


def test_invalid_telemetry_mode_fails_at_config_load() -> None:
    """A telemetry typo names enterprise.telemetry instead of crashing later."""
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match=r"enterprise\.telemetry"):
        EnterpriseSettings.model_validate({"telemetry": "maybe"})


def test_non_positive_retention_days_fail_at_config_load() -> None:
    """Zero or negative retentionDays must not parse (would purge today's JSONL)."""
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        EnterpriseSettings.model_validate({"retentionDays": 0})
    with pytest.raises(ValidationError):
        RepoSettings.model_validate({"tracing": {"retentionDays": 0}})


def test_enterprise_retention_purges_expired_jsonl_on_open(
    tmp_path: Path,
) -> None:
    """enterprise.retentionDays deletes expired daily trace files when a sink opens."""
    from mergecraft.tracing.sinks import sink_factory

    bind_enterprise_from_settings(_enterprise(retention_days=1))
    expired = tmp_path / "2020-01-01.jsonl"
    expired.write_text("{}\n", encoding="utf-8")
    expired.touch()
    import os
    import time

    old = time.time() - 3 * 86_400
    os.utime(expired, (old, old))
    settings = RepoSettings.model_validate(
        {
            "tracing": {
                "enabled": True,
                "sinks": [{"type": "jsonl_file", "path": str(tmp_path)}],
            }
        }
    )
    sink_factory(settings.tracing)
    assert not expired.exists()


def test_custom_ca_reaches_node_agent_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Validated custom trust reaches the restricted Node CLI environment."""
    from mergecraft.enterprise.runtime import agent_network_env
    from tests.enterprise.test_certificates import _write_self_signed_ca

    monkeypatch.delenv("NODE_EXTRA_CA_CERTS", raising=False)
    pem = tmp_path / "ca.pem"
    _write_self_signed_ca(pem)
    bind_enterprise_from_settings(_enterprise(ca_file=str(pem)))
    assert agent_network_env()["NODE_EXTRA_CA_CERTS"] == str(pem)
