"""Secret detection, sanitization, and subprocess env allowlist filtering."""

from __future__ import annotations

import os
import re
from collections import Counter
from contextlib import contextmanager
from typing import TYPE_CHECKING

from loguru import logger

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

from mergecraft.config.runtime_provider_registry import provider_credential_env_names
from mergecraft.redaction_structured import is_credential_key_name

OPENCODE_AUTH_ENV = "OPENCODE_AUTH_JSON"

# Patterns for sensitive env var names (used by normalize_env / redaction).
# ``-`` counts as a separator too: the runner exports a hyphenated action input
# such as ``logfire-token`` as ``INPUT_LOGFIRE-TOKEN`` (#1233).
SENSITIVE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"[_-]KEY$", re.IGNORECASE),
    re.compile(r"[_-]SECRET$", re.IGNORECASE),
    re.compile(r"[_-]TOKEN$", re.IGNORECASE),
    re.compile(r"[_-]PASSWORD$", re.IGNORECASE),
    re.compile(r"[_-]CREDENTIAL$", re.IGNORECASE),
)

# Prefixes whose vars are safe to pass through. Only versioned toolchain homes
# remain prefixes: ``GITHUB_``/``RUNNER_`` are now an explicit documented name
# list in ``SAFE_ENV_NAMES`` (below), so credential-shaped names such as
# ``GITHUB_PAT`` no longer ride the passthrough. Sensitive names are still
# filtered via :func:`is_sensitive_env_name`.
SAFE_ENV_PREFIXES: tuple[str, ...] = ("JAVA_HOME_", "GOROOT_")

SAFE_ENV_NAMES: frozenset[str] = frozenset(
    {
        "CI",
        "HOME",
        "LANG",
        "LOGNAME",
        "PATH",
        "SHELL",
        "SHLVL",
        "TERM",
        "TMPDIR",
        "TZ",
        "USER",
        "XDG_CONFIG_HOME",
        "XDG_RUNTIME_DIR",
        "DEBIAN_FRONTEND",
        "ACCEPT_EULA",
        "AGENT_TOOLSDIRECTORY",
        "ANDROID_HOME",
        "ANDROID_NDK",
        "ANDROID_NDK_HOME",
        "ANDROID_NDK_LATEST_HOME",
        "ANDROID_NDK_ROOT",
        "ANDROID_SDK_ROOT",
        "ANT_HOME",
        "AZURE_EXTENSION_DIR",
        "BOOTSTRAP_HASKELL_NONINTERACTIVE",
        "CHROME_BIN",
        "CHROMEWEBDRIVER",
        "CONDA",
        "DOTNET_MULTILEVEL_LOOKUP",
        "DOTNET_NOLOGO",
        "DOTNET_SKIP_FIRST_TIME_EXPERIENCE",
        "EDGEWEBDRIVER",
        "GECKOWEBDRIVER",
        "GHCUP_INSTALL_BASE_PREFIX",
        # GitHub Actions documented default variables (explicit names, not a
        # prefix: ``GITHUB_PAT``/``GITHUB_APP_PEM`` must not ride the passthrough).
        #
        # The Actions *command-file* channels -- ``GITHUB_ENV``, ``GITHUB_PATH``,
        # ``GITHUB_OUTPUT`` and ``GITHUB_STEP_SUMMARY`` -- are deliberately NOT
        # listed here: they are writable control channels for later workflow
        # steps and this action's own outputs/summary, not child metadata. A
        # child that inherited one could append ``KEY=VALUE`` lines to alter a
        # later step's environment or ``PATH``. Omitting them from this allowlist
        # keeps them out of every ``filter_env`` consumer (``build_agent_env``,
        # ``resolve_env("restricted")``, analyzers, agent drivers). The
        # documented read-only metadata (``GITHUB_WORKSPACE``,
        # ``GITHUB_REPOSITORY``, ``GITHUB_EVENT_NAME``, ``GITHUB_EVENT_PATH``,
        # ``RUNNER_TEMP``, …) stays.
        "GITHUB_ACTION",
        "GITHUB_ACTION_PATH",
        "GITHUB_ACTION_REPOSITORY",
        "GITHUB_ACTIONS",
        "GITHUB_ACTOR",
        "GITHUB_ACTOR_ID",
        "GITHUB_API_URL",
        "GITHUB_ARTIFACTS",
        "GITHUB_ARTIFACTS_LIST",
        "GITHUB_BASE_REF",
        "GITHUB_EVENT_NAME",
        "GITHUB_EVENT_PATH",
        "GITHUB_GRAPHQL_URL",
        "GITHUB_HEAD_REF",
        "GITHUB_JOB",
        "GITHUB_REF",
        "GITHUB_REF_NAME",
        "GITHUB_REF_PROTECTED",
        "GITHUB_REF_TYPE",
        "GITHUB_REPOSITORY",
        "GITHUB_REPOSITORY_ID",
        "GITHUB_REPOSITORY_OWNER",
        "GITHUB_REPOSITORY_OWNER_ID",
        "GITHUB_RETENTION_DAYS",
        "GITHUB_RUN_ATTEMPT",
        "GITHUB_RUN_ID",
        "GITHUB_RUN_NUMBER",
        "GITHUB_SERVER_URL",
        "GITHUB_SHA",
        "GITHUB_TRIGGERING_ACTOR",
        "GITHUB_WORKFLOW",
        "GITHUB_WORKFLOW_REF",
        "GITHUB_WORKFLOW_SHA",
        "GITHUB_WORKSPACE",
        "GRADLE_HOME",
        "JAVA_HOME",
        "HOMEBREW_CLEANUP_PERIODIC_FULL_DAYS",
        "HOMEBREW_NO_AUTO_UPDATE",
        "ImageOS",
        "ImageVersion",
        "NVM_DIR",
        "PIPX_BIN_DIR",
        "PIPX_HOME",
        "PSModulePath",
        # GitHub Actions documented ``RUNNER_*`` default variables (explicit names).
        "RUNNER_ARCH",
        "RUNNER_DEBUG",
        "RUNNER_ENVIRONMENT",
        "RUNNER_NAME",
        "RUNNER_OS",
        "RUNNER_TEMP",
        "RUNNER_TOOL_CACHE",
        "SELENIUM_JAR_PATH",
        "SGX_AESM_ADDR",
        "SWIFT_PATH",
        "VCPKG_INSTALLATION_ROOT",
    }
)

_user_allowlist: set[str] | None = None


def is_sensitive_env_name(key: str) -> bool:
    """Return whether ``key`` looks like a secret-bearing environment variable.

    The shared key-name rule (:func:`~mergecraft.redaction_structured.is_credential_key_name`)
    decides, plus the broader ``*_KEY`` suffix: an env filter errs toward
    withholding a variable, where structured redaction must keep ``cache_key``.
    """
    return any(pattern.search(key) for pattern in SENSITIVE_PATTERNS) or is_credential_key_name(key)


def sanitize_secret(key: str, value: str) -> str | None:
    """Trim surrounding whitespace from a secret value.

    Returns the trimmed value, or ``None`` when the input was whitespace-only —
    callers must leave ``os.environ`` untouched in that case.
    """
    trimmed = value.strip()
    if len(trimmed) == 0:
        logger.warning(
            "» {} is whitespace-only — leaving env var unchanged. check your secret value.",
            key,
        )
        return None
    if trimmed != value:
        logger.warning(
            "» stripped whitespace from {} "
            "(whitespace in secret values breaks GitHub Actions log masking)",
            key,
        )
    return trimmed


def set_env_allowlist(raw: str) -> None:
    """Set the user allowlist from a newline-separated string (repo ``envAllowlist``)."""
    global _user_allowlist
    names = {line.strip() for line in raw.splitlines() if line.strip()}
    refused = sorted(
        name for name in names if name in ALWAYS_STRIP_FROM_AGENT_ENV or is_sensitive_env_name(name)
    )
    if refused:
        logger.warning(
            "» envAllowlist cannot pass credential-shaped names to subprocesses; ignoring {}",
            ", ".join(refused),
        )
    _user_allowlist = names


def clear_env_allowlist() -> None:
    """Reset the user allowlist (primarily for tests)."""
    global _user_allowlist
    _user_allowlist = None


def is_safe_env_var(key: str) -> bool:
    """Return whether ``key`` is in the default-safe set/prefixes."""
    if key in SAFE_ENV_NAMES:
        return True
    return any(key.startswith(prefix) for prefix in SAFE_ENV_PREFIXES)


#: Variables a bound model-chain position reads its key from. They are
#: removed from every child environment for the length of the run, whatever
#: ``envAllowlist`` says; only the active position's target variable carries a
#: key, for that attempt. Concurrent peers hold overlapping scopes, so each
#: name is counted and only a zero count admits it again.
_BOUND_CREDENTIAL_ENV_NAME_COUNTS: Counter[str] = Counter()


@contextmanager
def bound_credential_env_scope(names: Iterable[str]) -> Iterator[None]:
    """Remove every bound variable *names* from child environments inside the block.

    The names are runtime configuration, not fixed reads: the scope is the one
    place that knows them, so ``filter_env`` and ``build_agent_env`` strip them
    without the process environment ever exposing them to a child. Overlapping
    scopes are counted, so one peer leaving never re-admits a name another
    peer still needs hidden.
    """
    counted = [name for name in names if isinstance(name, str)]
    for name in counted:
        _BOUND_CREDENTIAL_ENV_NAME_COUNTS[name] += 1
    try:
        yield
    finally:
        for name in counted:
            remaining = _BOUND_CREDENTIAL_ENV_NAME_COUNTS[name] - 1
            if remaining > 0:
                _BOUND_CREDENTIAL_ENV_NAME_COUNTS[name] = remaining
            else:
                del _BOUND_CREDENTIAL_ENV_NAME_COUNTS[name]


def env_without_bound_credential_names(
    environ: dict[str, str] | None = None,
) -> dict[str, str]:
    """Return *environ* (default: the process environment) without bound names.

    A child that is not built by :func:`filter_env` — the trusted setup script,
    for example — must still never receive a variable a bound position reads its
    key from. This copies the environment and removes exactly those names.
    """
    source = dict(os.environ) if environ is None else dict(environ)
    return {
        key: value
        for key, value in source.items()
        if _BOUND_CREDENTIAL_ENV_NAME_COUNTS.get(key, 0) <= 0
    }


def filter_env(environ: dict[str, str] | None = None) -> dict[str, str]:
    """Filter env vars using default-deny allowlist: safe set + user allowlist.

    The repo ``envAllowlist`` only *adds* non-sensitive names. It never
    re-admits a credential-shaped name or one in
    :data:`ALWAYS_STRIP_FROM_AGENT_ENV`: the restricted MCP shell, analyzer
    and fallback envs all build on this function without the agent-env strip,
    so an allowlisted ``GITHUB_TOKEN`` or ``INPUT_TOKEN`` would reach them
    (#1233). Callers that need a credential inject it explicitly afterwards
    (as :func:`build_agent_env` does for the active provider key).
    """
    source: dict[str, str] = dict(os.environ) if environ is None else environ
    filtered: dict[str, str] = {}
    for key, value in source.items():
        if _BOUND_CREDENTIAL_ENV_NAME_COUNTS.get(key, 0) > 0:
            continue
        if key in ALWAYS_STRIP_FROM_AGENT_ENV or is_sensitive_env_name(key):
            continue
        if is_safe_env_var(key) or (_user_allowlist is not None and key in _user_allowlist):
            filtered[key] = value
    return filtered


EnvMode = str | dict[str, str]  # "restricted" | "inherit" | custom mapping


# Names that must never appear in an agent subprocess environment (D2 / W2.1).
ALWAYS_STRIP_FROM_AGENT_ENV: frozenset[str] = frozenset(
    {
        "GIT_ASKPASS",
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "ACTIONS_ID_TOKEN_REQUEST_URL",
        "ACTIONS_ID_TOKEN_REQUEST_TOKEN",
    }
)

# Provider credential env vars — derived from the one credential authority
# (``config.runtime_provider_registry``, D2), so this set and the fork invariant
# cannot drift. Only the active agent's key is re-injected below.
PROVIDER_KEY_ENV_VARS: frozenset[str] = provider_credential_env_names()

ACTIVE_PROVIDER_KEY_BY_AGENT: dict[str, str | None] = {
    "claude": "ANTHROPIC_API_KEY",
    "codex": "OPENAI_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "opencode": "OPENCODE_API_KEY",
}

# Cloud BYOK env vars for Claude Code Bedrock / Vertex routing. Re-injected only
# when the corresponding CLAUDE_CODE_USE_* flag (or model slug) selects that path.
_BEDROCK_AGENT_ENV_VARS: tuple[str, ...] = (
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "AWS_BEARER_TOKEN_BEDROCK",
    "AWS_REGION",
    "AWS_DEFAULT_REGION",
    "BEDROCK_MODEL_ID",
)
_VERTEX_AGENT_ENV_VARS: tuple[str, ...] = (
    "GOOGLE_APPLICATION_CREDENTIALS",
    "VERTEX_SERVICE_ACCOUNT_JSON",
    "GOOGLE_CLOUD_PROJECT",
    "CLOUD_ML_PROJECT_ID",
    "VERTEX_LOCATION",
    "VERTEX_MODEL_ID",
)


CLOUD_BYOK_ENV_VARS_BY_LABEL: dict[str, tuple[str, ...]] = {
    "bedrock": _BEDROCK_AGENT_ENV_VARS,
    "vertex": _VERTEX_AGENT_ENV_VARS,
}
"""Cloud BYOK credentials keyed by provider label.

The same tuples ``build_agent_env`` strips, published so a consumer that must
clear a provider's credentials cannot miss the cloud half. ``models.PROVIDERS``
carries a *different* subset for these two providers — it lists
``AWS_BEARER_TOKEN_BEDROCK`` but not ``AWS_ACCESS_KEY_ID``, and
``VERTEX_SERVICE_ACCOUNT_JSON`` but not ``GOOGLE_APPLICATION_CREDENTIALS`` — so
either registry alone leaves a live credential behind. Consolidating the two is
worth doing; until then, a consumer clearing credentials must union them.
"""


def build_agent_env(
    agent_id: str,
    extras: dict[str, str] | None = None,
    model: str | None = None,
) -> dict[str, str]:
    """Build an explicit allowlist env for agent CLI subprocesses (D2 / W2.1).

    Starts from :func:`filter_env` (default-deny), strips credential-shaped
    names, then re-injects only the active provider key for ``agent_id``.
    When *model* is set, indexed registry credentials for that slug are mapped
    into the legacy harness env names the native CLI consumes.
    """
    env = filter_env()
    for key in ALWAYS_STRIP_FROM_AGENT_ENV:
        env.pop(key, None)
    for key in PROVIDER_KEY_ENV_VARS:
        env.pop(key, None)
    for key in (*_BEDROCK_AGENT_ENV_VARS, *_VERTEX_AGENT_ENV_VARS):
        env.pop(key, None)

    # Keys the indexed registry supplied. Registry credentials outrank the
    # legacy env vars, so the reinjection below must not overwrite them when
    # both are present.
    registry_mapped: set[str] = set()
    if model:
        from mergecraft.config.runtime_provider_registry import harness_env_for_active_provider

        for key, value in harness_env_for_active_provider(model, agent_id).items():
            if value.strip():
                env[key] = value.strip()
                registry_mapped.add(key)

    active_key = ACTIVE_PROVIDER_KEY_BY_AGENT.get(agent_id)
    if active_key and active_key not in registry_mapped:
        raw = os.environ.get(active_key, "").strip()
        if raw:
            env[active_key] = raw
        if agent_id == "gemini":
            alt = os.environ.get("GOOGLE_GENERATIVE_AI_API_KEY", "").strip()
            if alt and not env.get("GEMINI_API_KEY"):
                env["GEMINI_API_KEY"] = alt
    # Claude accepts either an API key or a Claude Code OAuth token (README
    # ``mergecraft auth claude`` path). Both are stripped above; restore OAuth
    # when present so OAuth-only operators are not left with an empty child env.
    if agent_id == "claude" and "CLAUDE_CODE_OAUTH_TOKEN" not in registry_mapped:
        oauth = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "").strip()
        if oauth:
            env["CLAUDE_CODE_OAUTH_TOKEN"] = oauth
    if agent_id == "opencode" and OPENCODE_AUTH_ENV not in registry_mapped:
        from mergecraft.security.opencode_auth import (
            opencode_api_key_from_auth_json,
            opencode_auth_usable,
        )

        auth_raw = os.environ.get(OPENCODE_AUTH_ENV, "").strip()
        if auth_raw and opencode_auth_usable(auth_raw):
            env[OPENCODE_AUTH_ENV] = auth_raw
            if "OPENCODE_API_KEY" not in registry_mapped:
                derived = opencode_api_key_from_auth_json(auth_raw)
                if derived:
                    env["OPENCODE_API_KEY"] = derived
    # Bedrock / Vertex BYOK for Claude *or* OpenCode: reinject when the USE
    # flags are set (callers set them from model id / BEDROCK_MODEL_ID match).
    use_bedrock = bool(
        (extras or {}).get("CLAUDE_CODE_USE_BEDROCK")
        or os.environ.get("CLAUDE_CODE_USE_BEDROCK", "").strip()
    )
    use_vertex = bool(
        (extras or {}).get("CLAUDE_CODE_USE_VERTEX")
        or os.environ.get("CLAUDE_CODE_USE_VERTEX", "").strip()
    )
    if use_bedrock:
        for key in _BEDROCK_AGENT_ENV_VARS:
            if key in registry_mapped:
                continue
            raw = os.environ.get(key, "").strip()
            if raw:
                env[key] = raw
    if use_vertex:
        for key in _VERTEX_AGENT_ENV_VARS:
            if key in registry_mapped:
                continue
            raw = os.environ.get(key, "").strip()
            if raw:
                env[key] = raw
    # Extras apply last so callers can override reinjected provider keys — e.g.
    # Codex broker runs hand the per-run throwaway token to Codex as CODEX_API_KEY.
    if extras:
        env.update(extras)
    from mergecraft.enterprise.runtime import agent_network_env

    env.update(agent_network_env())
    return env


def resolve_env(mode: EnvMode | None = None) -> dict[str, str]:
    """Resolve env mode to an actual env mapping.

    - ``\"restricted\"`` / ``None``: ``filter_env()``
    - ``\"inherit\"``: full ``os.environ``
    - mapping: custom env merged onto the restricted base
    """
    if mode == "inherit":
        return dict(os.environ)
    if mode == "restricted" or mode is None:
        return filter_env()
    if isinstance(mode, dict):
        return {**filter_env(), **mode}
    msg = f"invalid env mode: {mode!r}"
    raise ValueError(msg)
