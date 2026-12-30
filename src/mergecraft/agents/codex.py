"""Codex CLI agent harness — invokes ``codex exec`` with MCP config."""

from __future__ import annotations

import asyncio
import functools
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeAlias

from loguru import logger

from mergecraft.agents.cli_runner import CliHarnessSpec, run_cli_attempt
from mergecraft.agents.codex_broker import (
    CODEX_API_KEY_ENV,
    OPENAI_API_KEY_ENV,
    active_broker_handle,
    add_broker_openai_config,
    begin_broker_session,
    broker_run_record_fields,
    resolve_codex_broker_posture,
    set_broker_session,
    stop_broker_session,
)
from mergecraft.agents.codex_stream import (
    CODEX_MODEL_REASONING_EFFORT,
    codex_stream_event_handler,
)

# The two singleton names are re-exported for callers that read them from here.
from mergecraft.agents.openai_compatible_gateways import (
    CUSTOM_PROVIDER_API_KEY_ENV as CUSTOM_PROVIDER_API_KEY_ENV,
)
from mergecraft.agents.openai_compatible_gateways import (
    CUSTOM_PROVIDER_BASE_URL_ENV as CUSTOM_PROVIDER_BASE_URL_ENV,
)
from mergecraft.agents.openai_compatible_gateways import (
    INDEXED_CUSTOM_PROVIDER_API_KEY_RE,
    INDEXED_CUSTOM_PROVIDER_BASE_URL_RE,
    resolve_gateway_endpoints,
)
from mergecraft.agents.post_run import finalize_agent_result, run_post_run_retry_loop
from mergecraft.agents.reviewer import REVIEWER_AGENT_NAME, REVIEWER_SYSTEM_PROMPT
from mergecraft.agents.shared import (
    FAILOVER_ELIGIBLE_KEY,
    INFRA_REASON_KEY,
    AgentResult,
    AgentRunContext,
    agent,
    classify_provider_error_kind,
    payload_shell_mode,
    provider_error_metadata,
    refused_result,
    run_private_dir,
    run_private_path_forms,
    stderr_tail_for_error,
    with_prompt,
)
from mergecraft.agents.verifier import VERIFIER_AGENT_NAME, VERIFIER_SYSTEM_PROMPT
from mergecraft.config.env import CODEX_AUTH_EXPORT_ENV, AgentRuntimeEnv, ProviderGatewayEnv
from mergecraft.config.trust_policy import AgentSandboxDecision
from mergecraft.mcp.endpoints import MCP_VERIFIER_ENDPOINT
from mergecraft.security.broker import CodexBrokerPosture, subscription_auth_usable
from mergecraft.security.private_files import write_private_file
from mergecraft.tracing.genai import resolve_capture_policy
from mergecraft.types import (
    MERGECRAFT_MCP_NAME,
    MERGECRAFT_VERIFIER_MCP_NAME,
    format_mcp_tool_ref,
)
from mergecraft.utils.provider_failure import is_expired_subscription_credential
from mergecraft.utils.provider_failure import is_retryable_cli_failure as is_retryable_cli_failure
from mergecraft.utils.secrets import build_agent_env

if TYPE_CHECKING:
    from collections.abc import Mapping

    from mergecraft.tracing.tracer import Tracer

CODEX_AUTH_ENV = "CODEX_AUTH_JSON"
# The named reason for a dead subscription login (#922). It tells the operator the
# two commands that fix it, so the check summary needs no log to act on. There is
# no scheduled canary behind it on purpose: exercising the credential to find out
# whether it works refreshes it, which spends the stored refresh token (#970).
CODEX_CREDENTIAL_EXPIRED_REASON = (
    "reviewer credential expired — re-authenticate "
    f"(mergecraft auth codex, then gh secret set {CODEX_AUTH_ENV})"
)
CODEX_CREDENTIAL_EXPIRED_KIND = "reviewer_credential_expired"
# Where the run copies the ChatGPT-subscription login after Codex refreshed it.
# Codex rotates the refresh token on use and rewrites ``$CODEX_HOME/auth.json``
# with the new one (codex-rs ``login/src/auth/storage.rs`` ``save``), but the
# run temp dir that holds ``$CODEX_HOME`` is removed at exit, so a stored
# ``CODEX_AUTH_JSON`` that was refreshed in CI is left spent (#970). When this
# names a path, the refreshed ``auth.json`` is copied there — only when its
# refresh token differs from the one the run started with — for the workflow's
# write-back step to store. Unset outside the self-review workflow. The name
# is declared beside the model that parses it (``AgentRuntimeEnv``) and
# re-exported here: :data:`CODEX_AUTH_EXPORT_ENV`.
# A Codex ``config.toml`` is built as a nested mapping and rendered once; a
# nested value is a table, a scalar is a key in the table that holds it.
TomlTable: TypeAlias = dict[str, "str | int | bool | TomlTable"]

# The Codex CLI version the reviewed-tree isolation was verified on. The
# config keys that close project documents and skills are silently ignored by
# older versions, so _run refuses a CLI older than this.
CODEX_CLI_VERIFIED_VERSION = "0.174.0"
_CLI_VERSION_TIMEOUT_S = 10
_BARE_TOML_KEY = re.compile(r"[A-Za-z0-9_-]+")
CODEX_REVIEW_PERMISSION_PROFILE = "mergecraft-review"
# D16 — env var name that carries the per-run MCP bearer token into the Codex
# subprocess. Codex reads this via ``bearer_token_env_var`` in config.toml and
# sends it as ``Authorization: Bearer`` on every MCP request. Using a documented
# Codex transport key avoids ``socket_path`` (undocumented) and ``http_headers``
# (unverified — an unknown key can break Codex's TOML parse).
_CODEX_MCP_TOKEN_ENV: str = "MERGECRAFT_MCP_TOKEN"

# Codex CLI's Linux platform sandbox is bubblewrap + Landlock. Inside a
# container that is *already* namespaced — such as a Docker container action —
# bwrap cannot create a second unprivileged user namespace, and every
# ``codex exec`` dies before doing any work, including a bare ``pwd``. Codex
# recognises these strings for its own probe path but ships no non-interactive
# fallback for a real exec, so mergeCraft has to name the failure itself (#70).
USER_NAMESPACE_FAILURES: tuple[str, ...] = (
    "No permissions to create a new namespace",
    "kernel does not allow non-privileged user namespaces",
    "Failed to create new user namespace",
)

# Operator escape hatch. mergeCraft never selects this on its own: relaxing an
# OS-level sandbox is a judgement about the *environment*, which only the
# workflow author can make. Setting it says "this runner is already an
# ephemeral, isolated container; the nested sandbox is redundant".
CODEX_SANDBOX_ENV = "MERGECRAFT_CODEX_SANDBOX"
CODEX_SANDBOX_UNSANDBOXED = "danger-full-access"


@dataclass(frozen=True, slots=True)
class CodexSubagentDegradation:
    """Declared limitation for Codex subagent dispatch (D15)."""

    kind: str
    toolset_parity: bool


CODEX_SUBAGENT_DEGRADATION = CodexSubagentDegradation(
    kind="prose-only",
    toolset_parity=False,
)


# Mirrors mergecraft.utils.git_setup — Codex refuses PATH aliases under these.
_FORBIDDEN_TEMP_ROOTS = ("/tmp", "/private/tmp", "/var/tmp", "/usr/tmp")


def _strip_provider_prefix(specifier: str) -> str:
    slash = specifier.find("/")
    return specifier[slash + 1 :] if slash > 0 else specifier


def _is_under_forbidden_temp(path: Path) -> bool:
    try:
        resolved = path.resolve()
    except OSError:
        return False
    for root in _FORBIDDEN_TEMP_ROOTS:
        try:
            resolved.relative_to(Path(root).resolve())
        except (ValueError, OSError):  # fmt: skip
            continue
        else:
            return True
    return False


def _safe_codex_home_parent(ctx: AgentRunContext) -> Path:
    """Parent for ``CODEX_HOME`` that Codex will accept for PATH aliases."""
    tmp = Path(ctx.tmpdir)
    if not _is_under_forbidden_temp(tmp):
        return tmp
    candidates = (
        AgentRuntimeEnv().codex_home_parent,
        os.environ.get("RUNNER_TEMP", ""),
        os.environ.get("GITHUB_WORKSPACE", ""),
    )
    for raw_candidate in candidates:
        raw = (raw_candidate or "").strip()
        if not raw:
            continue
        candidate = Path(raw)
        if _is_under_forbidden_temp(candidate):
            continue
        try:
            candidate.mkdir(parents=True, exist_ok=True)
        except OSError:
            continue
        return candidate / tmp.name
    cache = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")) / "mergecraft"
    cache.mkdir(parents=True, exist_ok=True)
    return cache / tmp.name


_CODEX_HOME_DIRNAME = ".codex"


def codex_home_root(ctx: AgentRunContext) -> Path:
    """Return the directory that holds every Codex run home of this run.

    The run temp dir's private ``.codex`` child when the temp dir is usable;
    otherwise the same name under the relocated parent (see :func:`_codex_home`).
    """
    parent = _safe_codex_home_parent(ctx)
    if parent == Path(ctx.tmpdir):
        return run_private_dir(ctx.tmpdir, _CODEX_HOME_DIRNAME)
    return parent / _CODEX_HOME_DIRNAME


def _codex_home(ctx: AgentRunContext) -> Path:
    """Return ``$CODEX_HOME`` for this run.

    Codex 0.14x refuses to install PATH-alias helper binaries when home is under
    ``/tmp`` (world-writable temp). Prefer the run tmpdir when it is safe;
    otherwise relocate under ``RUNNER_TEMP`` / workspace / cache.
    """
    return codex_home_root(ctx) / ctx.codex_home_id


def _toml_string(value: str) -> str:
    """Render ``value`` as a TOML basic string.

    ``\\`` and ``"`` are escaped, and so is every control character TOML
    forbids raw inside a basic string — U+0000 to U+0008, U+000A to U+001F,
    and U+007F. The three with a named escape get it; the rest get ``\\uXXXX``,
    which is what ``tomli_w`` emits. A value carrying any of them otherwise
    renders a file ``tomllib`` refuses to parse, and ``base_url`` comes from a
    consumer-supplied env var, so this is reachable rather than theoretical.
    """
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    for char, replacement in (("\n", "\\n"), ("\r", "\\r"), ("\t", "\\t")):
        escaped = escaped.replace(char, replacement)
    escaped = "".join(
        f"\\u{ord(char):04x}" if ord(char) < 0x20 or ord(char) == 0x7F else char for char in escaped
    )
    return f'"{escaped}"'


def _toml_key(key: str) -> str:
    """Return ``key`` as a TOML key, quoting it when it is not a bare key."""
    return key if _BARE_TOML_KEY.fullmatch(key) else _toml_string(key)


def _render_toml(table: TomlTable, path: tuple[str, ...] = ()) -> list[str]:
    """Render a nested mapping as TOML text.

    A bare key belongs to the most recent table header, so a builder that
    appends lines has to keep every top-level key ahead of every table by hand
    — the ordering defect behind #222. Rendering from a mapping removes the
    hazard structurally: scalars of a table are always emitted directly under
    its own header, whatever order the caller populated the mapping in.

    ``tomli_w.dumps`` produces byte-identical output on the real config shape;
    this stays hand-rolled on dependency grounds, written up under "Deferred
    designs the review rounds declined" in
    ``https://github.com/alexhawat/mergeCraft/blob/3ef7745a803f4737d3093944cab5f20823e1ba51/docs/test-plans/open-issues-sweep-2026-08-19.md``.
    """
    scalars = {key: value for key, value in table.items() if not isinstance(value, dict)}
    tables = {key: value for key, value in table.items() if isinstance(value, dict)}
    lines: list[str] = []
    if path and (scalars or not tables):
        lines.append("")
        lines.append(f"[{'.'.join(_toml_key(part) for part in path)}]")
    for key, value in scalars.items():
        rendered = _toml_string(value) if isinstance(value, str) else str(value).lower()
        lines.append(f"{_toml_key(key)} = {rendered}")
    for key, sub_table in tables.items():
        lines.extend(_render_toml(sub_table, (*path, key)))
    return lines


def _has_openai_api_key() -> bool:
    return bool(os.environ.get(OPENAI_API_KEY_ENV, "").strip())


# auth.json paths this process seeded, mapped to the secret they were seeded
# from. Only a file this process wrote from the *same* secret may be kept: a
# stale file from another run, or a different credential, is overwritten.
_SEEDED_CODEX_AUTH: dict[str, str] = {}
_SEEDED_CODEX_AUTH_LOCK = threading.Lock()


def _read_seeded_codex_auth(auth_path: Path, raw: str) -> str | None:
    """Return a usable login only if its seed and account match this attempt."""
    with _SEEDED_CODEX_AUTH_LOCK:
        seeded = _SEEDED_CODEX_AUTH.get(str(auth_path))
    if seeded != raw:
        return None
    try:
        current = auth_path.read_text(encoding="utf-8")
    except OSError:
        return None
    if not subscription_auth_usable(current):
        return None
    # Both bodies must name the account, as the export path requires: the file
    # is read after the reviewer processed content the pull request controls.
    seeded_account = _subscription_account_id(raw)
    if seeded_account is not None and _subscription_account_id(current) == seeded_account:
        return current
    return None


def _setup_codex_auth(
    ctx: AgentRunContext,
    *,
    codex_home: Path,
    credential_env: Mapping[str, str] | None = None,
) -> None:
    """Write the isolated run home's ``auth.json`` from resolved credentials.

    ``credential_env`` is the resolved child mapping (registry credential
    outranks the legacy flat spelling); only when a caller omits it — the
    direct-call contract used by the credential tests — is ``os.environ`` read.
    Never mutates ``os.environ`` (D4).
    """
    source: Mapping[str, str] = credential_env if credential_env is not None else os.environ
    raw = source.get(CODEX_AUTH_ENV, "").strip()
    if raw and subscription_auth_usable(raw):
        codex_home.mkdir(mode=0o700, parents=True, exist_ok=True)
        auth_path = codex_home / "auth.json"
        # #1327 — Codex rotates the refresh token and rewrites auth.json. A
        # second attempt in this process (a post-run resume, or a same-harness
        # chain rung) must not put the spent original back over the refreshed
        # login, or the next refresh fails and the write-back exports nothing.
        if _read_seeded_codex_auth(auth_path, raw) is not None:
            logger.debug("keeping the Codex login already in {} (it may be refreshed)", auth_path)
            return
        # HS4 — the subscription credential must not be group/world-readable,
        # not even briefly: it is created ``0600``. The run home is chowned to the
        # agent user after this write so the Codex CLI (dropped via setpriv) can
        # still read its own ``auth.json``; the mode, not the owner, is what keeps
        # other processes and the agent's ``Read`` tool out of it.
        previous = ctx.tool_state.codex_login_source
        refreshed = _read_seeded_codex_auth(Path(previous), raw) if previous else None
        write_private_file(auth_path, refreshed or raw)
        with _SEEDED_CODEX_AUTH_LOCK:
            _SEEDED_CODEX_AUTH[str(auth_path)] = raw
        ctx.tool_state.codex_login_source = str(auth_path)
        return
    if raw:
        logger.warning(
            "{} is set but not usable subscription JSON — falling back to an API key when present",
            CODEX_AUTH_ENV,
        )
    has_codex_api_key = bool(source.get(CODEX_API_KEY_ENV, "").strip())
    has_openai_api_key = (
        _has_openai_api_key()
        if credential_env is None
        else bool(source.get(OPENAI_API_KEY_ENV, "").strip())
    )
    if has_codex_api_key:
        logger.info("using {} for Codex CLI authentication", CODEX_API_KEY_ENV)
    elif has_openai_api_key:
        logger.info("using {} for Codex CLI authentication", OPENAI_API_KEY_ENV)


def _subscription_refresh_token(raw: str) -> str | None:
    """Return the refresh token carried by a ``CODEX_AUTH_JSON`` body, or ``None``."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    tokens = data.get("tokens")
    source = tokens if isinstance(tokens, dict) else data
    for key in ("refresh_token", "refresh"):
        value = source.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


def _subscription_account_id(raw: str) -> str | None:
    """Return ``tokens.account_id`` from a ``CODEX_AUTH_JSON`` body, or ``None``."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    tokens = data.get("tokens")
    if not isinstance(tokens, dict):
        return None
    value = tokens.get("account_id")
    return value if isinstance(value, str) and value.strip() else None


def _chown_to_parent_owner(path: Path) -> None:
    """Hand ``path`` to whoever owns its nearest existing ancestor.

    Inside the Action container this process is root while ``$RUNNER_TEMP`` is
    owned by the host runner user, which is the reader of the exported file.
    Best effort: a failure leaves a root-owned ``0600`` file the workflow step
    reports as unreadable, never a wider mode.
    """
    if os.getuid() != 0:
        return
    for ancestor in path.parents:
        if ancestor.exists():
            try:
                stat = ancestor.stat()
                os.chown(path, stat.st_uid, stat.st_gid)
            except OSError as exc:
                logger.warning("could not chown exported Codex login {}: {}", path, exc)
            return


def export_refreshed_codex_auth(
    *,
    codex_home: Path,
    original: str,
    export_path: Path,
    credential_expired: bool = False,
) -> bool:
    """Copy ``$CODEX_HOME/auth.json`` to ``export_path`` when Codex refreshed the login.

    Returns ``True`` only when a file was written. Nothing is written — and a
    reason is logged, naming paths and never token material — when the login
    was reported expired, the auth file is missing or unparsable, it carries no
    refresh token, the refresh token is the one the run started with, or the
    file and the stored secret do not both name the same ``tokens.account_id``.
    The account check fails closed: a body on either side that names no
    account is not exported, since this runs after the reviewer has processed
    content the pull request controls.

    Args:
        codex_home: The run's ``$CODEX_HOME``.
        original: The ``CODEX_AUTH_JSON`` body the run started with.
        export_path: Destination; its parent is created ``0700`` and the file
            is created ``0600`` as a fresh file that replaces whatever the path
            named before, then handed to the owner of the nearest existing
            ancestor (the host runner user under ``$RUNNER_TEMP``).
        credential_expired: The run reported ``reviewer_credential_expired``;
            a login that failed to refresh must not be written back.
    """
    if credential_expired:
        logger.info("Codex login reported expired; not exporting auth.json for write-back")
        return False
    auth_path = codex_home / "auth.json"
    if not auth_path.is_file():
        logger.debug("no Codex auth.json at {}; nothing to export", auth_path)
        return False
    try:
        current = auth_path.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning("could not read Codex auth.json {}: {}", auth_path, exc)
        return False
    current_token = _subscription_refresh_token(current)
    if current_token is None:
        logger.info("Codex auth.json at {} carries no refresh token; nothing to export", auth_path)
        return False
    if current_token == _subscription_refresh_token(original):
        logger.debug("Codex refresh token unchanged; nothing to export")
        return False
    original_account = _subscription_account_id(original)
    current_account = _subscription_account_id(current)
    if not original_account or not current_account:
        logger.info(
            "Codex auth.json at {} or {} names no tokens.account_id; cannot match the "
            "refreshed login to the stored account, not exporting",
            auth_path,
            CODEX_AUTH_ENV,
        )
        return False
    if original_account != current_account:
        logger.warning(
            "Codex auth.json at {} belongs to a different account than {}; not exporting",
            auth_path,
            CODEX_AUTH_ENV,
        )
        return False
    try:
        export_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        _chown_to_parent_owner(export_path.parent)
        write_private_file(export_path, current)
        _chown_to_parent_owner(export_path)
    except OSError as exc:
        logger.warning("could not export refreshed Codex login to {}: {}", export_path, exc)
        return False
    logger.info("exported refreshed Codex login to {} for write-back", export_path)
    return True


def _export_refreshed_login_for_run(
    ctx: AgentRunContext,
    *,
    original: str,
    result: AgentResult | None,
) -> None:
    """Run :func:`export_refreshed_codex_auth` for this run when the env asks for it.

    Never raises: the review's outcome does not depend on the write-back.
    """
    raw = AgentRuntimeEnv().codex_auth_export
    if not raw:
        logger.debug("{} unset; not exporting the Codex login", CODEX_AUTH_EXPORT_ENV)
        return
    if not original.strip():
        return
    expired = bool(
        result is not None
        and result.metadata
        and result.metadata.get(INFRA_REASON_KEY) == CODEX_CREDENTIAL_EXPIRED_KIND
    )
    try:
        export_refreshed_codex_auth(
            codex_home=_codex_home(ctx),
            original=original,
            export_path=Path(raw),
            credential_expired=expired,
        )
    except Exception as exc:  # the review outcome must not depend on this
        logger.warning("exporting the refreshed Codex login failed: {}", exc)


def _with_flat_codex_auth(env: dict[str, str], *, model: str | None) -> dict[str, str]:
    """Carry the legacy flat ``CODEX_AUTH_JSON`` into *env* when the registry resolved none.

    Registry-backed credentials outrank the flat spelling (``build_agent_env``
    maps them first), and a *resolved* registry credential is authoritative even
    when it lands on a different env name — an ``api_key`` row maps to
    ``OPENAI_API_KEY``, not ``CODEX_AUTH_JSON``. Injecting the ambient flat
    ``CODEX_AUTH_JSON`` on top of that would make the broker posture prefer the
    stale subscription and overwrite the selected key, so the fallback only
    fills the gap when :func:`harness_env_for_active_provider` supplies no
    non-empty credential for *model*. That keeps ``_setup_codex_auth`` and the
    broker-posture selection consuming one resolved mapping (D4).
    """
    from mergecraft.config.runtime_provider_registry import harness_env_for_active_provider

    registry_resolved = any(
        value.strip() for value in harness_env_for_active_provider(model, "codex").values()
    )
    if not registry_resolved and CODEX_AUTH_ENV not in env:
        flat = os.environ.get(CODEX_AUTH_ENV, "").strip()
        if flat:
            env[CODEX_AUTH_ENV] = flat
    return env


def _resolved_parent_credentials(ctx: AgentRunContext) -> dict[str, str]:
    """Return Codex's resolved parent credentials, excluding any broker token.

    The per-run broker throwaway is injected later by :func:`_build_env`; posture
    must be decided by what the parent actually holds.
    """
    return _with_flat_codex_auth(
        build_agent_env("codex", model=ctx.resolved_model),
        model=ctx.resolved_model,
    )


def _uses_subscription_login(ctx: AgentRunContext) -> bool:
    """Return whether this run's Codex auth is the ChatGPT-subscription login (#922).

    ``resolve_codex_broker_posture`` is the single place that decides the auth
    mode, and a usable ``CODEX_AUTH_JSON`` makes it ``subscription`` even when an
    API key is also present — the same precedence ``_setup_codex_auth`` uses to
    write ``auth.json``. Only that mode can report a retired refresh token; on an
    API-key run the phrase means something else, or nothing (#1009).
    """
    credentials = _resolved_parent_credentials(ctx)
    posture = resolve_codex_broker_posture(
        codex_auth_json=credentials.get(CODEX_AUTH_ENV, ""),
        openai_api_key=credentials.get(OPENAI_API_KEY_ENV, ""),
    )
    return posture.auth_mode == "subscription"


def _codex_mcp_tool_preamble() -> str:
    """Steer Codex away from the interactive GitHub *plugin* install path.

    Codex 0.14x treats a bare ``checkout_pr`` mention as a request for the
    optional GitHub plugin. That plugin is not installed in the Action image,
    so the agent aborts and mergeCraft posts ``mergecraft-approval: neutral``
    (issue #40). Tools already live on the localhost ``mergecraft`` MCP server
    and are presented as ``mergecraft_<tool>``.
    """
    return (
        "## mergeCraft MCP tools (Codex)\n\n"
        "GitHub/PR operations use the localhost **mergecraft** MCP server "
        f"(config key `[mcp_servers.{MERGECRAFT_MCP_NAME}]`). The verifier "
        f"subagent uses `[mcp_servers.{MERGECRAFT_VERIFIER_MCP_NAME}]` at "
        f"``{MCP_VERIFIER_ENDPOINT}``. Tool names are "
        f"prefixed: e.g. `{MERGECRAFT_MCP_NAME}_checkout_pr`, "
        f"`{MERGECRAFT_MCP_NAME}_submit_review_verdict`, "
        f"`{MERGECRAFT_MCP_NAME}_get_check_suite_logs`.\n\n"
        "Do **not** install, request, enable, or wait for any GitHub plugin / "
        "GitHub integration — those are unrelated to mergeCraft and will never "
        "become available in this non-interactive CI session. If a user prompt "
        "says bare `checkout_pr`, call "
        f"`{MERGECRAFT_MCP_NAME}_checkout_pr` instead."
    )


def _build_subagent_instructions(subagent_block: str | None = None) -> str:
    if subagent_block is not None:
        return subagent_block
    # T9 / DC-D12 — the mutating MCP tools are denied to subagents; name the
    # ``create_pull_request_review`` one in the CLI spelling Codex documents
    # (``mergecraft_<tool>``), never the bare name, so a subagent that reads
    # this instruction sees a tool it could actually call.
    create_pull_request_review_ref = format_mcp_tool_ref("codex", "create_pull_request_review")
    read_only_note = (
        "Subagents are read-only: the mutating mergeCraft MCP tools "
        f"(for example `{create_pull_request_review_ref}`) are not available to them."
    )
    return "\n\n".join(
        [
            "Registered read-only subagents (spawn via Codex subagent tooling when needed):",
            read_only_note,
            f"## {REVIEWER_AGENT_NAME}",
            REVIEWER_SYSTEM_PROMPT,
            f"## {VERIFIER_AGENT_NAME}",
            VERIFIER_SYSTEM_PROMPT,
        ]
    )


def _operator_sandbox_override() -> str | None:
    """Return the operator's explicit Codex sandbox choice, if any (#70).

    mergeCraft only honours a value it recognises. An unrecognised value is
    ignored with a warning rather than passed through to the CLI, so a typo
    cannot silently widen or narrow the sandbox.
    """
    from mergecraft.config.env import RuntimeOverridesEnv

    raw = RuntimeOverridesEnv().codex_sandbox
    if not raw:
        return None
    if raw == CODEX_SANDBOX_UNSANDBOXED:
        return CODEX_SANDBOX_UNSANDBOXED
    logger.warning(
        "ignoring {}={!r}: the only supported value is {!r}",
        CODEX_SANDBOX_ENV,
        raw,
        CODEX_SANDBOX_UNSANDBOXED,
    )
    return None


def _sandbox_is_disabled_by_operator(
    decision: AgentSandboxDecision | None,
) -> bool:
    """True when the workflow requested unsandboxed Codex and policy grants it."""
    if _operator_sandbox_override() != CODEX_SANDBOX_UNSANDBOXED:
        return False
    if decision is not None:
        return decision.honour
    # Action runs always resolve policy in main.py before Codex starts. Harness tests
    # and local CLI paths without tool_state.agent_sandbox_decision keep #70's escape
    # hatch so operator override env alone still works outside GITHUB_ACTIONS.
    return os.environ.get("GITHUB_ACTIONS") != "true"


def is_user_namespace_failure(text: str) -> bool:
    """True when CLI output carries bubblewrap's nested-namespace signature (#70)."""
    return any(signature in text for signature in USER_NAMESPACE_FAILURES)


def user_namespace_failure_hint(
    *,
    configured_tier: str | None = None,
    granting_tier: str | None = None,
) -> str:
    """Return the actionable remedy for a nested-sandbox failure (#70).

    The failure is environmental, not a reviewer error, and the two are worth
    telling apart: a caller that swallows this with ``continue-on-error`` would
    otherwise see no difference between "this runner cannot sandbox Codex" and
    "the review ran and found nothing". The hint deliberately does *not* claim
    "no review ran" (#1083): when the sandbox fails to start mid-run the review
    continues through mergeCraft MCP tools only, and the capability loss is
    recorded as run-scope evidence. The hard-failure path in ``_run_codex_once``
    (where Codex truly never started) names that case itself.
    """
    tier_line = ""
    if configured_tier is not None:
        tier_line = f"Current trust.agentSandbox={configured_tier!r}. "
        if granting_tier is not None and granting_tier != configured_tier:
            tier_line += (
                f"For this run, set trust.agentSandbox to {granting_tier!r} "
                f"(trust.agentSandbox: {granting_tier}) to grant "
                f"{CODEX_SANDBOX_ENV}={CODEX_SANDBOX_UNSANDBOXED}. "
            )
        elif granting_tier is None:
            tier_line += (
                "No trust.agentSandbox tier grants the override on this head — "
                "fork heads always refuse. "
            )
    return (
        "Codex could not start its Linux platform sandbox: bubblewrap cannot create "
        "a user namespace inside a container that is already namespaced (a Docker "
        "container action, or a runner without unprivileged user namespaces). "
        "Codex-native shell tools are unavailable for this run; the review can only "
        "use mergeCraft MCP tools, and the capability loss is recorded as run-scope "
        "evidence in the packet.\n"
        f"{tier_line}"
        "Remedies:\n"
        f"  - Request {CODEX_SANDBOX_ENV}={CODEX_SANDBOX_UNSANDBOXED} on the mergeCraft "
        "step; trust.agentSandbox in the consuming repo decides whether it is granted. "
        "Fork heads always refuse.\n"
        "  - On a self-hosted runner, enable unprivileged user namespaces "
        "(sysctl kernel.unprivileged_userns_clone=1).\n"
        "  - Or run the review with a provider that does not nest a sandbox."
    )


def _resolve_agent_sandbox_decision(ctx: AgentRunContext) -> AgentSandboxDecision | None:
    decision = ctx.tool_state.agent_sandbox_decision
    if isinstance(decision, AgentSandboxDecision):
        return decision
    return None


def _sandbox_mode(ctx: AgentRunContext) -> str:
    decision = _resolve_agent_sandbox_decision(ctx)
    if _sandbox_is_disabled_by_operator(decision):
        return CODEX_SANDBOX_UNSANDBOXED
    shell = payload_shell_mode(ctx)
    if shell == "enabled":
        return "workspace-write"
    return "read-only"


def _codex_use_permission_profiles(ctx: AgentRunContext) -> bool:
    """Return True when Codex must use permission profiles for MCP network access.

    Codex legacy ``sandbox_mode = "read-only"`` has no network knob — only
    ``[sandbox_workspace_write].network_access`` exists, and it is ignored in
    read-only mode. Passing ``--sandbox read-only`` forces that legacy path, so
    read-only PR reviews with a localhost mergecraft MCP must use permission
    profiles instead.
    """
    return bool(ctx.mcp_server_url) and _sandbox_mode(ctx) == "read-only"


def _has_any_custom_provider_env() -> bool:
    """True when at least one ``MERGECRAFT_CUSTOM_PROVIDER_*`` env var is set.

    Triggers emission of an empty ``[model_providers]`` table so consumers can
    read it as a dict regardless of whether any pair was complete. The
    contract is that the table's *contents* reflect valid pairs only —
    partial pairs (only one of ``_KEY_<N>`` / ``_URL_<N>``) are dropped.

    The singleton pair is read through :class:`ProviderGatewayEnv`; the indexed
    slots are still enumerated from the environment names at runtime.
    """
    gateway = ProviderGatewayEnv()
    key = gateway.custom_provider_api_key
    if gateway.custom_provider_base_url is not None or (
        key is not None and bool(key.get_secret_value().strip())
    ):
        return True
    return any(
        INDEXED_CUSTOM_PROVIDER_BASE_URL_RE.match(name) is not None
        or INDEXED_CUSTOM_PROVIDER_API_KEY_RE.match(name) is not None
        for name in os.environ
    )


def _add_custom_provider_tables(config: TomlTable) -> None:
    """Add a ``model_providers.<id>`` table for every configured custom provider.

    #71 / W3: routes ``MERGECRAFT_CUSTOM_PROVIDER_{API_KEY,BASE_URL}_<N>`` and
    the singleton alias into Codex CLI 0.146's ``model_providers`` config
    schema. Verified against the installed Codex CLI version pinned at
    ``Dockerfile:49`` (``@openai/codex``, locally ``codex-cli 0.146.0``) and
    the upstream ``codex-rs/model-provider-info`` schema: each block carries
    ``base_url``, ``env_key`` (referencing the env-var name, not the resolved
    value — convention 7), and ``wire_api = "responses"`` (the only
    supported wire protocol since February 2026).

    No-op when no ``MERGECRAFT_CUSTOM_PROVIDER_*`` env vars are touched at
    all. Partial pairs (only one half set) emit an empty ``model_providers``
    table; consumers reading the table find no entries and skip.
    """
    if not _has_any_custom_provider_env():
        return
    model_providers: TomlTable = {}
    config["model_providers"] = model_providers
    for record in resolve_gateway_endpoints().values():
        model_providers[record.provider_id] = {
            "name": record.provider_id,
            "base_url": record.base_url,
            "env_key": record.api_key_env,
            "wire_api": "responses",
        }


def _add_mcp_server_table(config: TomlTable, ctx: AgentRunContext) -> None:
    # D16 — Use documented Codex MCP transport: HTTP ``url`` + ``bearer_token_env_var``.
    # ``socket_path`` is not a documented Codex config key. ``http_headers`` was
    # explicitly ruled out (unverified — unknown keys can break Codex's TOML parse).
    # The per-run token is written into ``_CODEX_MCP_TOKEN_ENV`` by ``_build_env``
    # so it travels to the subprocess without appearing in config.toml.
    from mergecraft.mcp.endpoints import mcp_role_url

    reviewer_url = mcp_role_url(ctx.mcp_server_url, None)
    verifier_url = mcp_role_url(ctx.mcp_server_url, VERIFIER_AGENT_NAME)
    server_entry = {
        "url": reviewer_url,
        "bearer_token_env_var": _CODEX_MCP_TOKEN_ENV,
        # Without this, every tool call is auto-cancelled in CI. Codex
        # auto-approves an MCP call only when the permission profile grants
        # full disk write access (codex_mcp::mcp_permission_prompt_is_auto_approved),
        # and the read-only review profile does not. `approval_policy =
        # "never"` then means the elicitation is never answered, so the call
        # resolves to "user cancelled MCP tool call" — with no interactive
        # user anywhere in the pipeline. The server is ours and the action
        # already runs with push/shell disabled, so approving its tools up
        # front is the intended posture.
        "default_tools_approval_mode": "approve",
    }
    config["mcp_servers"] = {
        MERGECRAFT_MCP_NAME: {**server_entry, "url": reviewer_url},
        MERGECRAFT_VERIFIER_MCP_NAME: {**server_entry, "url": verifier_url},
    }
    # Do NOT put ctx.subagent_denied_tools into ``disabled_tools``. That list is
    # every mutates=True MCP tool (checkout_pr, create_pull_request_review, …)
    # and exists to keep *subagents* read-only. Wiring it onto the main session's
    # MCP server hides those tools from the reviewer itself, so Codex can inspect
    # a PR but can never check it out or submit a review — mergecraft-approval
    # stays neutral forever. Subagent read-only posture stays in the instructions
    # preamble (_build_subagent_instructions); Claude's harness never disabled
    # these tools for the primary agent either.


def codex_isolation_config() -> TomlTable:
    """Config keys that keep Codex from loading project docs and repository skills."""
    return {
        # project_doc_max_bytes=0 stops AGENTS.md discovery/fallbacks;
        # skills.include_instructions=false keeps repository skills out of the
        # model context.
        "project_doc_max_bytes": 0,
        "skills": {"include_instructions": False},
    }


def render_codex_config(config: TomlTable) -> str:
    """Render a Codex config table to TOML text with a trailing newline."""
    return "\n".join(_render_toml(config)) + "\n"


def _private_directory_filesystem_table(ctx: AgentRunContext) -> TomlTable:
    """``filesystem`` entries that close the private run directories to Codex commands.

    Every private run directory (``run_private_path_forms``) is ``"none"``. The
    directory that holds the Codex run homes is the exception: commands keep the
    run's own home, and only each home's ``auth.json`` is closed. A ``none``
    directory cannot be reopened for one child, so the home root is never listed
    as a whole.
    """
    root = codex_home_root(ctx)
    root_forms = list(dict.fromkeys((root.as_posix(), root.resolve().as_posix())))
    table: TomlTable = {
        form: "none" for form in run_private_path_forms(ctx) if form not in root_forms
    }
    for form in root_forms:
        table[f"{form}/*/auth.json"] = "none"
    return table


def _add_read_only_mcp_network_profile(config: TomlTable, ctx: AgentRunContext) -> None:
    profile = CODEX_REVIEW_PERMISSION_PROFILE
    config["default_permissions"] = profile
    config["permissions"] = {
        profile: {
            "extends": ":read-only",
            "filesystem": _private_directory_filesystem_table(ctx),
            "network": {
                "enabled": True,
                "allow_local_binding": True,
                "domains": {
                    "api.openai.com": "allow",
                    "*.openai.com": "allow",
                    "127.0.0.1": "allow",
                    "localhost": "allow",
                },
            },
        }
    }


def write_mcp_config(
    ctx: AgentRunContext,
    *,
    subagent_block: str | None = None,
) -> str:
    """Write Codex ``config.toml`` under ``$CODEX_HOME`` and return its path."""
    codex_home = _codex_home(ctx)
    codex_home.mkdir(mode=0o700, parents=True, exist_ok=True)
    instructions_parts: list[str] = []
    if ctx.mcp_server_url:
        instructions_parts.append(_codex_mcp_tool_preamble())
    if ctx.instructions.system:
        instructions_parts.append(ctx.instructions.system)
    instructions_parts.append(_build_subagent_instructions(subagent_block))
    instructions_path = codex_home / "mergecraft-instructions.md"
    # Owner-only from creation, like the drivers' other run config files.
    write_private_file(instructions_path, "\n\n".join(instructions_parts))

    sandbox_mode = _sandbox_mode(ctx)
    config: TomlTable = {
        "approval_policy": "never" if os.environ.get("CI") == "true" else "on-request",
        # The reviewed tree is untrusted input: model_instructions_file is the
        # key Codex 0.174 reads (experimental_instructions_file was renamed and
        # ignored); codex_isolation_config stops project docs and skills.
        "model_instructions_file": str(instructions_path),
        "model_reasoning_effort": CODEX_MODEL_REASONING_EFFORT,
        **codex_isolation_config(),
        # Commands Codex starts must not inherit either broker credential.
        "shell_environment_policy": {
            "ignore_default_excludes": False,
            "filters": {
                CODEX_API_KEY_ENV: "exclude",
                OPENAI_API_KEY_ENV: "exclude",
            },
        },
    }
    # W3 / #71 — Codex passthrough for OpenAI-compatible providers. No-op
    # when no ``MERGECRAFT_CUSTOM_PROVIDER_*`` env vars are set.
    _add_custom_provider_tables(config)
    handle = active_broker_handle()
    if handle is not None:
        add_broker_openai_config(config, handle.base_url)
    if _codex_use_permission_profiles(ctx):
        _add_read_only_mcp_network_profile(config, ctx)
    else:
        config["sandbox_mode"] = sandbox_mode
        if ctx.mcp_server_url and sandbox_mode == "workspace-write":
            config["sandbox_workspace_write"] = {"network_access": True}

    if ctx.mcp_server_url:
        _add_mcp_server_table(config, ctx)

    config_path = codex_home / "config.toml"
    write_private_file(config_path, render_codex_config(config))
    return str(config_path)


async def _install(_token: str | None = None) -> str:
    path = shutil.which("codex")
    if path:
        return path
    local = Path(ctx_tmpdir_fallback()) / "node_modules" / ".bin" / "codex"
    if local.exists():
        return str(local)
    msg = "codex CLI not found on PATH. Install @openai/codex or ensure `codex` is available."
    raise FileNotFoundError(msg)


def ctx_tmpdir_fallback() -> str:
    return os.environ.get("MERGECRAFT_TEMP_DIR") or "/tmp"


def _build_env(ctx: AgentRunContext) -> dict[str, str]:
    codex_home = _codex_home(ctx)
    handle = active_broker_handle()
    broker_active = handle is not None
    # D16 — inject the per-run MCP bearer token so Codex can authenticate via
    # ``bearer_token_env_var`` in config.toml. Only inject when a token was
    # issued (dev/test runs without a live MCP server leave this empty).
    extra: dict[str, str] = {"CODEX_HOME": str(codex_home)}
    if ctx.mcp_auth_token:
        extra[_CODEX_MCP_TOKEN_ENV] = ctx.mcp_auth_token
    if broker_active and handle is not None:
        # D3 — throwaway bearer in CODEX_API_KEY, the variable Codex 0.174 sends
        # as its sign-in. Extras overwrite filter reinjection; the live parent
        # OPENAI_API_KEY is removed below so it never reaches the Codex process.
        extra[CODEX_API_KEY_ENV] = handle.token
    env = build_agent_env("codex", extra, model=ctx.resolved_model)
    if broker_active:
        env.pop(OPENAI_API_KEY_ENV, None)
    _with_flat_codex_auth(env, model=ctx.resolved_model)
    if broker_active:
        # Respect the filtered child env: never restore denied parent variables.
        bypass: dict[str, str] = {}
        for raw in (env.get("NO_PROXY", ""), env.get("no_proxy", ""), "localhost,127.0.0.1"):
            for entry in raw.split(","):
                entry = entry.strip()
                if entry:
                    bypass.setdefault(entry.casefold(), entry)
        env["NO_PROXY"] = env["no_proxy"] = ",".join(bypass.values())
    _setup_codex_auth(ctx, codex_home=codex_home, credential_env=env)
    # write_mcp_config() and _setup_codex_auth() both write into $CODEX_HOME
    # (config.toml, mergecraft-instructions.md, auth.json) while this process
    # still runs as root. wrap_agent_command()'s setpriv drops the actual
    # codex subprocess to the unprivileged agent user, but never touches
    # directory ownership — without this, $CODEX_HOME stays root-owned and
    # Codex's own PATH-alias bootstrap (writing under $CODEX_HOME) fails
    # closed with "Permission denied (os error 13)". Chown last, after every
    # root-owned write above has landed.
    from mergecraft.utils.privilege import prepare_workspace_for_agent

    prepare_workspace_for_agent(str(codex_home))
    return env


def _run_codex_once(
    *,
    cli: str,
    prompt: str,
    ctx: AgentRunContext,
    mcp_config: str,
    continue_session: bool = False,
    session: dict[str, str] | None = None,
) -> AgentResult:
    """Run one ``codex exec`` turn; ``session`` carries the thread id between turns.

    The first turn records the ``thread.started`` id into ``session``; a resume
    names that id instead of ``--last``, so concurrent runs never resume each
    other's conversation (#1327). The prompt goes on stdin (``-``), never argv:
    a prompt past 128 KiB cannot be one ``execve`` argument (#1329).
    """
    del mcp_config  # config lives in $CODEX_HOME/config.toml written by write_mcp_config()
    model = None
    if ctx.resolved_model:
        model = _strip_provider_prefix(ctx.resolved_model)

    cmd = [
        cli,
        "exec",
        "--json",
    ]
    if model:
        cmd.extend(["--model", model])
    # Legacy ``--sandbox read-only`` cannot reach localhost MCP; permission profiles
    # in config.toml own sandbox/network policy for that case.
    if not _codex_use_permission_profiles(ctx):
        cmd.extend(["--sandbox", _sandbox_mode(ctx)])
    if continue_session:
        thread_id = (session or {}).get("thread_id")
        cmd.extend(["resume", thread_id] if thread_id else ["resume", "--last"])
    cmd.append("-")

    logger.info("invoking codex CLI (model={})", model or "default")

    # W6 migration: codex ``--json`` already emits NDJSON events. Switch
    # from ``subprocess.run`` (capture_output=True) to ``subprocess.Popen``
    # and feed the stdout stream through ``consume_stream`` so per-event
    # ``tool.call`` / ``llm.call`` spans are emitted through the W4 tracer.
    # Falls back to the legacy buffered read loop if the streaming Popen
    # path is unavailable (FileNotFoundError — no codex binary on PATH).
    return _run_codex_streaming(
        cmd=cmd,
        ctx=ctx,
        model=model,
        prompt=prompt or ctx.instructions.user,
        stdin_text=prompt or ctx.instructions.user,
        session=session,
    )


def _run_codex_streaming(
    *,
    cmd: list[str],
    ctx: AgentRunContext,
    model: str | None,
    prompt: str | None = None,
    stdin_text: str | None = None,
    session: dict[str, str] | None = None,
) -> AgentResult:
    """Streaming read loop for ``codex exec --json`` (W6).

    The CLI emits a sequence of NDJSON events: ``thread.started``,
    ``item.started`` / ``item.completed`` (with tool calls and tool
    results), ``message.completed`` (assistant text), and
    ``turn.completed`` with the authoritative usage. Each event drives
    a span emission through ``consume_stream``; the resulting
    ``AgentUsage`` matches the legacy last-line parser.
    """
    from mergecraft.agents._stream_consumer import (
        StreamSpanAccumulator,
    )
    from mergecraft.tracing import resolve_driver_tracer

    # Codex reads through ``command_execution`` items, and every one is recorded.
    ctx.tool_state.driver_reports_reads = True
    accumulator = StreamSpanAccumulator(agent_name="codex")
    tracer: Tracer | None = None
    try:
        tracer = resolve_driver_tracer()
    except Exception as exc:
        logger.debug("codex stream tracer resolution failed: {}", exc)

    # OB3 — resolve the content-capture policy only when a tracer is live;
    # the trust tier is ``derive_trust_tier()``'s output carried on the tool
    # state, never an env fallback (D7 — the cap must not be env-defeatable).
    capture_policy = (
        resolve_capture_policy(ctx.tool_state.trust_tier) if tracer is not None else None
    )
    handler, close_all_open_spans = codex_stream_event_handler(
        tracer=tracer,
        model_id=model or "default",
        capture_policy=capture_policy,
        input_prompt=prompt,
        tool_state=ctx.tool_state,
    )

    saw_turn_completed = False

    def session_handler(acc: StreamSpanAccumulator, event: dict[str, Any]) -> None:
        nonlocal saw_turn_completed
        event_type = event.get("type")
        # The pre-streaming Codex single-blob payload is one untyped JSON object
        # carrying ``result`` plus ``usage`` or ``total_cost_usd``. Only that
        # legacy payload completes a stream without ``turn.completed``.
        legacy_result_blob = (
            "type" not in event
            and isinstance(event.get("result"), str)
            and (isinstance(event.get("usage"), dict) or "total_cost_usd" in event)
        )
        if event_type == "turn.completed" or legacy_result_blob:
            saw_turn_completed = True
        if session is not None and event_type == "thread.started":
            thread_id = event.get("thread_id")
            if isinstance(thread_id, str) and thread_id.strip():
                session.setdefault("thread_id", thread_id.strip())
        handler(acc, event)

    def classify(returncode: int, stderr_text: str) -> AgentResult:
        if stderr_text.strip():
            for line in stderr_text.strip().splitlines()[-20:]:
                logger.debug("[codex] {}", line)

        if accumulator.parsed_event_count > 0:
            output = accumulator.final_output
            usage = accumulator.to_usage()
        else:
            output = None
            usage = None

        # D1: a provider error event fails the attempt whatever the exit code;
        # the exit code is the second signal, used only when no event exists.
        stream_error = accumulator.stream_error
        if stream_error or returncode != 0:
            # The provider's own event is the authoritative reason; stderr is the
            # fallback, because it routinely carries benign CLI chatter (#445).
            error = (
                stream_error or stderr_tail_for_error(stderr_text) or (f"codex exited {returncode}")
            )
            if returncode != 0 and is_user_namespace_failure(f"{stderr_text}\n{output or ''}"):
                # bwrap fails on the very first exec, so this is the difference between
                # "the environment cannot run Codex" and "the reviewer errored" (#70).
                decision = _resolve_agent_sandbox_decision(ctx)
                hint = user_namespace_failure_hint(
                    configured_tier=decision.configured_tier if decision else None,
                    granting_tier=decision.granting_tier if decision else None,
                )
                logger.error(
                    "codex platform sandbox could not start; no review ran. Set {}={} "
                    "if this runner should request unsandboxed Codex (trust.agentSandbox decides).",
                    CODEX_SANDBOX_ENV,
                    CODEX_SANDBOX_UNSANDBOXED,
                )
                error = (
                    f"{hint}\n\n"
                    "No review ran: the sandbox failure happened on Codex's first exec, "
                    f"before any review could start.\n\ncodex stderr:\n{error}"
                )
            # A retired subscription login is infrastructure, not a review failure,
            # and no retry against the same login can succeed (#922), so it is
            # explicitly not ``retryable``. It is ``failover_eligible`` though: the
            # next vendor's credential is independent of this one, so the cascade
            # must still hand the review on (#1009). Only a run
            # actually using that login can see this: an API-key run that merely
            # quotes the phrase (a review of this very code does) must fall through
            # to the ordinary classification below.
            if _uses_subscription_login(ctx) and is_expired_subscription_credential(
                stream_error, stderr_text
            ):
                logger.error(
                    "codex credential expired: {} — {}",
                    CODEX_CREDENTIAL_EXPIRED_REASON,
                    (stream_error or stderr_text.strip() or "no provider message")[:300],
                )
                return with_prompt(
                    AgentResult(
                        success=False,
                        output=output or None,
                        error=f"{CODEX_CREDENTIAL_EXPIRED_REASON}\n\ncodex reported: {error}",
                        usage=usage,
                        metadata={
                            INFRA_REASON_KEY: CODEX_CREDENTIAL_EXPIRED_KIND,
                            "retryable": False,
                            FAILOVER_ELIGIBLE_KEY: True,
                        },
                    ),
                    prompt,
                )
            kind = classify_provider_error_kind(
                f"{stream_error or ''}\n{stderr_text}", returncode=returncode
            )
            return with_prompt(
                AgentResult(
                    success=False,
                    output=output or None,
                    error=error,
                    usage=usage,
                    metadata=provider_error_metadata(kind=kind, returncode=returncode),
                ),
                prompt,
            )
        if not saw_turn_completed:
            return with_prompt(
                AgentResult(
                    success=False,
                    output=output or None,
                    error="codex stream ended before turn.completed",
                    usage=usage,
                    metadata={"retryable": True},
                ),
                prompt,
            )
        return with_prompt(AgentResult(success=True, output=output or None, usage=usage), prompt)

    return run_cli_attempt(
        CliHarnessSpec(
            label="codex",
            command=cmd,
            env=_build_env(ctx),
            accumulator=accumulator,
            handler=session_handler,
            classify=classify,
            close_spans=close_all_open_spans,
            stdin_text=stdin_text,
            prompt=prompt,
        ),
        ctx,
    )


@functools.lru_cache(maxsize=8)
def _cli_version(cli: str) -> str | None:
    """Return the version token from ``<cli> --version``, once per CLI path.

    It runs in an empty directory with an empty ``HOME`` so no settings or
    project files take part. ``None`` when it cannot be read or parsed.
    """
    with tempfile.TemporaryDirectory(prefix="mergecraft-codex-version-") as scratch:
        env = {"PATH": os.environ.get("PATH", ""), "HOME": scratch}
        try:
            completed = subprocess.run(
                [cli, "--version"],
                cwd=scratch,
                env=env,
                capture_output=True,
                text=True,
                timeout=_CLI_VERSION_TIMEOUT_S,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
    if completed.returncode != 0:
        return None
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", f"{completed.stdout}\n{completed.stderr}")
    return match.group(0) if match else None


def _version_tuple(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def _version_refusal(cli: str) -> str | None:
    """Refuse a CLI older than the version the isolation was verified on."""
    version = _cli_version(cli)
    if version is not None and _version_tuple(version) >= _version_tuple(
        CODEX_CLI_VERIFIED_VERSION
    ):
        return None
    found = version or "unknown"
    return f"codex run refused: version {found} is older than {CODEX_CLI_VERIFIED_VERSION}"


async def _run(ctx: AgentRunContext) -> AgentResult:
    from mergecraft.agents.harness_render import merge_manifest_metadata, render_for_run

    try:
        cli = await _install(None)
    except FileNotFoundError as err:
        return AgentResult(success=False, error=str(err))

    refusal = _version_refusal(cli)
    if refusal is not None:
        return refused_result(refusal)

    credential_env = _resolved_parent_credentials(ctx)
    resolved_api_key = credential_env.get(OPENAI_API_KEY_ENV, "")
    initial_posture = resolve_codex_broker_posture(
        codex_auth_json=credential_env.get(CODEX_AUTH_ENV, ""),
        openai_api_key=resolved_api_key,
    )
    try:
        broker_session = begin_broker_session(
            openai_api_key=resolved_api_key,
            posture=initial_posture,
        )
    except RuntimeError as err:
        failed_posture = CodexBrokerPosture(
            active=False,
            auth_mode=initial_posture.auth_mode,
            reason=str(err),
        )
        return AgentResult(
            success=False,
            error=str(err),
            metadata=broker_run_record_fields(failed_posture),
        )
    if initial_posture.active and not broker_session.active:
        reason = broker_session.posture.reason
        msg = f"Codex credential broker inactive: {reason}"
        return AgentResult(
            success=False,
            error=msg,
            metadata=broker_run_record_fields(broker_session.posture),
        )
    set_broker_session(broker_session)
    outcome: AgentResult | None = None
    try:
        render_result = render_for_run(ctx, "codex")
        subagent_block = render_result.payload if isinstance(render_result.payload, str) else None
        mcp_config = write_mcp_config(ctx, subagent_block=subagent_block)
        # Blocking Popen/wait/stream consume runs in a worker thread so
        # ``asyncio.wait_for`` in ``main`` can preempt the coroutine (W9.2).
        session: dict[str, str] = {}
        initial = await asyncio.to_thread(
            _run_codex_once,
            cli=cli,
            prompt=ctx.instructions.user,
            ctx=ctx,
            mcp_config=mcp_config,
            session=session,
        )

        async def resume(prompt: str) -> AgentResult:
            return await asyncio.to_thread(
                _run_codex_once,
                cli=cli,
                prompt=prompt,
                ctx=ctx,
                mcp_config=mcp_config,
                continue_session=True,
                session=session,
            )

        result = await run_post_run_retry_loop(ctx, initial=initial, resume=resume)
        outcome = result
        finalized = await finalize_agent_result(ctx, result)
        broker_metadata = broker_run_record_fields(broker_session.posture)
        if finalized.metadata:
            finalized.metadata.update(broker_metadata)
        else:
            finalized.metadata = broker_metadata
        return merge_manifest_metadata(finalized, render_result)
    finally:
        stop_broker_session(broker_session)
        set_broker_session(None)
        # After the broker is down and whatever Codex did to auth.json has
        # landed — including when the run was cancelled on its budget, since
        # a refresh that already happened is still the live login.
        _export_refreshed_login_for_run(
            ctx,
            original=credential_env.get(CODEX_AUTH_ENV, ""),
            result=outcome,
        )


codex = agent(name="codex", install=_install, run=_run, build_env=_build_env, integrity_gate=True)
