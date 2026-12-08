"""Typed environment models for the agent runtime and the provider gateways.

:class:`AgentRuntimeEnv` owns the knobs every provider driver and the credential
broker share: the agent timeout (default ``3600`` seconds), the Codex home
parent, and the model/agent selection overrides. Every driver constructs the
model per read, so a value written to ``os.environ`` mid-run is seen by the next
read.

:class:`ProviderGatewayEnv` owns the singleton OpenAI-compatible gateway pair
plus the two ``extra_options`` JSON strings. The **indexed** multi-provider
slots (``MERGECRAFT_CUSTOM_PROVIDER_*_<N>``) stay dynamic reads: the index is
enumerated at runtime, not a fixed setting (PS-D1).

The package is a leaf (see :mod:`mergecraft.config.env`); this module imports
``pydantic`` and the package itself and nothing else.
"""

from __future__ import annotations

from typing import Annotated, Any, Final

from pydantic import BeforeValidator, Field, SecretStr
from pydantic_settings import SettingsConfigDict

from mergecraft.config.env._base import EnvSettings, EnvSettingsError

__all__ = [
    "CODEX_AUTH_EXPORT_ENV",
    "CUSTOM_PROVIDER_API_KEY_ENV",
    "CUSTOM_PROVIDER_BASE_URL_ENV",
    "OTEL_PLUGIN_ENV",
    "AgentRuntimeEnv",
    "ProviderGatewayEnv",
]

#: The OpenCode OTel plugin opt-in variable. The name lives beside the model
#: that parses it; ``mergecraft.agents.opencode_otel`` re-exports it so callers
#: keep naming the variable symbolically.
OTEL_PLUGIN_ENV: Final[str] = "MERGECRAFT_OPENCODE_OTEL_PLUGIN"

#: Where the Codex driver copies the ChatGPT-subscription login after Codex
#: refreshed it, for the self-review workflow's write-back step (#970). The name
#: lives beside the model that parses it; ``mergecraft.agents.codex`` re-exports
#: it so the driver and its tests name the variable symbolically.
CODEX_AUTH_EXPORT_ENV: Final[str] = "MERGECRAFT_CODEX_AUTH_EXPORT"

#: The singleton custom-provider pair's variable names. They live beside the
#: model that parses them so a module that only *labels* the pair imports the
#: names rather than re-declaring env-name literals the read inventory would see.
CUSTOM_PROVIDER_BASE_URL_ENV: Final[str] = "MERGECRAFT_CUSTOM_PROVIDER_BASE_URL"
CUSTOM_PROVIDER_API_KEY_ENV: Final[str] = "MERGECRAFT_CUSTOM_PROVIDER_API_KEY"


def _strip_or_none(value: Any) -> Any:
    """Strip a free-form value; empty and whitespace-only become "absent"."""
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return value


_Stripped = Annotated[str | None, BeforeValidator(_strip_or_none)]


def _validate_agent_timeout(value: Any) -> Any:
    """Reject an empty or blank timeout the way the deleted ``int("")`` did.

    The process-env model must **not** drop an empty value: before the
    migration the drivers ran ``int(os.environ.get("MERGECRAFT_AGENT_TIMEOUT",
    "3600"))``, so an empty or whitespace-only variable raised instead of
    silently becoming the default. The error names the variable and never the
    value.
    """
    if isinstance(value, str) and value.strip() == "":
        raise EnvSettingsError("MERGECRAFT_AGENT_TIMEOUT")
    return value


class AgentRuntimeEnv(EnvSettings):
    """The agent-runtime knobs: timeout, Codex home parent, model and agent."""

    model_config = SettingsConfigDict(
        case_sensitive=True,
        extra="ignore",
        # Not "empty means absent": the timeout's empty-value rule is "raise".
        env_ignore_empty=False,
    )

    #: Seconds; today's drivers default to ``3600`` and accept fractional values.
    agent_timeout: Annotated[float, BeforeValidator(_validate_agent_timeout)] = Field(
        default=3600.0, validation_alias="MERGECRAFT_AGENT_TIMEOUT"
    )
    codex_home_parent: _Stripped = Field(
        default=None, validation_alias="MERGECRAFT_CODEX_HOME_PARENT"
    )
    #: Set by the self-review workflow only: the path the refreshed Codex
    #: ``auth.json`` is exported to when its refresh token changed (#970).
    codex_auth_export: _Stripped = Field(
        default=None, validation_alias="MERGECRAFT_CODEX_AUTH_EXPORT"
    )
    model: _Stripped = Field(default=None, validation_alias="MERGECRAFT_MODEL")
    agents_sdk_harvest_port: int | None = Field(
        default=None, validation_alias="MERGECRAFT_AGENTS_SDK_HARVEST_PORT"
    )
    agents_sdk_model: _Stripped = Field(
        default=None, validation_alias="MERGECRAFT_AGENTS_SDK_MODEL"
    )
    agent: _Stripped = Field(default=None, validation_alias="MERGECRAFT_AGENT")
    opencode_otel_plugin: _Stripped = Field(
        default=None, validation_alias="MERGECRAFT_OPENCODE_OTEL_PLUGIN"
    )


class ProviderGatewayEnv(EnvSettings):
    """The singleton custom-provider pair and the extra-options JSON strings."""

    model_config = SettingsConfigDict(
        case_sensitive=True,
        extra="ignore",
        env_ignore_empty=True,
    )

    custom_provider_base_url: _Stripped = Field(
        default=None, validation_alias="MERGECRAFT_CUSTOM_PROVIDER_BASE_URL"
    )
    custom_provider_api_key: SecretStr | None = Field(
        default=None, validation_alias="MERGECRAFT_CUSTOM_PROVIDER_API_KEY"
    )
    custom_provider_extra_options: _Stripped = Field(
        default=None, validation_alias="MERGECRAFT_CUSTOM_PROVIDER_EXTRA_OPTIONS"
    )
    provider_extra_options: _Stripped = Field(
        default=None, validation_alias="MERGECRAFT_PROVIDER_EXTRA_OPTIONS"
    )

    # Workflow-only keys for the tool-free Discuss transport.
    opencode_go_api_key: SecretStr | None = Field(
        default=None, validation_alias="OPENCODE_GO_API_KEY"
    )
    openai_api_key: SecretStr | None = Field(default=None, validation_alias="OPENAI_API_KEY")
