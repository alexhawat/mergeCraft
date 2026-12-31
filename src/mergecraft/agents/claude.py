"""Claude Code agent harness — invokes `claude` CLI with MCP config JSON.

Reads ``claude`` stdout as an incremental NDJSON stream (``stream-json``
output format) so per-tool-call and per-message spans can be emitted
during the run. An empty stream returns explicit failure diagnostics.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger

from mergecraft.agents._stream_consumer import StreamSpanAccumulator
from mergecraft.agents.cli_runner import CliHarnessSpec, run_cli_attempt
from mergecraft.agents.post_run import finalize_agent_result, run_post_run_retry_loop
from mergecraft.agents.reviewer import REVIEWER_AGENT_NAME, REVIEWER_SYSTEM_PROMPT
from mergecraft.agents.shared import (
    AgentResult,
    AgentRunContext,
    agent,
    classify_provider_error_kind,
    mcp_http_server_entry,
    provider_error_metadata,
    run_private_dir,
    run_private_path_forms,
)
from mergecraft.agents.verifier import (
    VERIFIER_AGENT_NAME,
    VERIFIER_RUBRIC_VERSION,
    VERIFIER_SYSTEM_PROMPT,
    claude_catalog_subagent_model,
    pinned_judge_model,
)
from mergecraft.config.env import McpEnv
from mergecraft.security.private_files import write_private_file
from mergecraft.tracing._tool_attrs import (
    emit_verb_subevent,
    enrich_tool_request,
    enrich_tool_response,
)
from mergecraft.tracing.genai import (
    ModelParams,
    input_messages_attrs,
    output_messages_attrs,
    request_attrs,
    resolve_capture_policy,
    response_attrs,
    thinking_attrs,
)
from mergecraft.tracing.redaction import redact_tool_payload
from mergecraft.tracing.tracer import (
    ProviderLLMPair,
    _close_provider_llm_pair,
    _open_provider_llm_pair,
)
from mergecraft.types import MERGECRAFT_MCP_NAME, MERGECRAFT_VERIFIER_MCP_NAME, format_mcp_tool_ref
from mergecraft.utils.privilege import prepare_workspace_for_agent
from mergecraft.utils.provider_failure import is_retryable_cli_failure as is_retryable_cli_failure
from mergecraft.utils.secrets import build_agent_env

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from mergecraft.evidence.trajectory import ToolCallRecord
    from mergecraft.mcp.tool_state import ToolState
    from mergecraft.tracing.content import ContentCapture
    from mergecraft.tracing.tracer import Tracer

CLAUDE_EXEC_TOOLS = ("Bash", "Monitor", "REPL", "Workflow")
# S7 / AR-D7 — prevention, not detection. Every production mode is
# non-committing (Review / IncrementalReview / Plan), so the reviewer never
# needs to write files or reach the network. These join the deny list
# unconditionally, alongside their ``Agent(<tool>)`` subagent forms. The
# ``--dangerously-skip-permissions`` flag appended in CI removes the last
# interactive prompt, so this deny list — not a prompt — is the boundary.
CLAUDE_REVIEW_DENIED_TOOLS = (
    "Write",
    "Edit",
    "MultiEdit",
    "NotebookEdit",
    "WebFetch",
    "WebSearch",
)
CLAUDE_DENIED_TOOLS = (*CLAUDE_EXEC_TOOLS, *CLAUDE_REVIEW_DENIED_TOOLS)
CLAUDE_EXEC_TOOL_DENY_RULES = [*CLAUDE_DENIED_TOOLS, *[f"Agent({t})" for t in CLAUDE_DENIED_TOOLS]]
CLAUDE_DISALLOWED_TOOLS = ",".join(CLAUDE_EXEC_TOOL_DENY_RULES)
# HS4 — the credential paths the action image cannot move out of the agent
# user's reach: the runner's command/home mounts, and other processes' kernel
# ``environ``. The agent's OS identity cannot exclude them, so each gets a
# Claude ``Read``/``Edit`` deny rule. The run-specific Codex ``auth.json`` (the
# one file the image *does* control) is added by
# :func:`_claude_unmovable_secret_paths` and is also written ``0600``.
_CLAUDE_UNMOVABLE_SECRET_PATHS: tuple[str, ...] = (
    "/github/file_commands",
    "/github/home",
    "/proc/*/environ",
)
# HS4 — only these tools name a file path a read-scope audit owns. ``Bash``
# and the MCP tools keep their own trajectory substrate.
_CLAUDE_READ_AUDIT_TOOLS: frozenset[str] = frozenset({"Read", "Glob", "Grep"})
# Claude's native read tools carry the path under one of these input keys.
# ``pattern`` is a path only for Glob; for Grep it is a regular expression,
# and auditing it as a path reports a false read (``/api/v1/users``).
_CLAUDE_READ_PATH_KEYS: tuple[str, ...] = ("file_path", "path", "pattern", "glob", "notebook_path")
_CLAUDE_PATH_PATTERN_TOOLS: frozenset[str] = frozenset({"Glob"})
# O4 (OB3) — the effort level passed as ``--effort`` is the one request
# parameter the claude harness exposes; the constant keeps the CLI flag and
# the span attribute (``mergecraft.reasoning_effort``) from drifting apart.
_CLAUDE_EFFORT = "high"


# Claude Code's Bash tool reports a non-zero exit as a result that starts "Exit code N".
_CLAUDE_EXIT_CODE_RE = re.compile(r"^\s*Exit code (-?\d+)\b")
# The one native exec tool whose result the trajectory records (#858). Monitor,
# REPL and Workflow are not command runs with an exit status.
_CLAUDE_RECORDED_EXEC_TOOLS: frozenset[str] = frozenset({"Bash"})
# The per-message usage counters an ``assistant`` snapshot or a streaming-API
# event reports (each the message's total so far, not an increment).
_CLAUDE_MESSAGE_USAGE_COUNTERS: tuple[str, ...] = (
    "input_tokens",
    "output_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
)
# The key every snapshot without a ``message.id`` shares (no open message to
# attach it to): such snapshots cannot be told apart, so they count once.
_UNIDENTIFIED_MESSAGE = "<unidentified message>"
# Anthropic's streaming-API events: top-level in the older shape, wrapped in
# ``stream_event`` when the CLI runs with ``--include-partial-messages``.
_CLAUDE_STREAMING_API_EVENTS: frozenset[str] = frozenset(
    {
        "message_start",
        "message_delta",
        "message_stop",
        "content_block_start",
        "content_block_delta",
        "content_block_stop",
        "tool_result",
    }
)


# What Claude Code returns in place of a ``Bash`` output too large to show whole: a
# preview of a saved file, or the text with its middle dropped.
_CLAUDE_CUT_OUTPUT_RE: re.Pattern[str] = re.compile(
    r"\A\s*<persisted-output>|^\.\.\. \[\d+ (?:lines|characters) truncated\] \.\.\.$", re.M
)


def _claude_result_text(content: object) -> str:
    """Flatten a ``tool_result`` ``content`` (text, or a list of text blocks) to a string."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(block.get("text") or "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        )
    return ""


def _record_claude_exec_result(
    tool_state: ToolState | None,
    pending: dict[str, str],
    tool_use_id: str,
    content: object,
    is_error: object,
) -> None:
    """Close out one pending ``Bash`` call on the run's trajectory (#858)."""
    command = pending.pop(tool_use_id, None)
    if command is None or tool_state is None:
        return
    from mergecraft.evidence.trajectory import record_driver_exec

    text = _claude_result_text(content)
    match = _CLAUDE_EXIT_CODE_RE.match(text)
    # Claude reports success as a bare result with ``is_error`` false, so an
    # explicit ``False`` is a zero exit; an absent flag proves nothing either way.
    exit_code = int(match.group(1)) if match else (0 if is_error is False else None)
    record_driver_exec(
        tool_state,
        command=command,
        exit_code=exit_code,
        output=text,
        failed=bool(is_error),
        timed_out=bool(is_error) and text.lstrip().lower().startswith("command timed out"),
        output_cut=_CLAUDE_CUT_OUTPUT_RE.search(text) is not None,
    )


def _strip_provider_prefix(specifier: str) -> str:
    slash = specifier.find("/")
    return specifier[slash + 1 :] if slash > 0 else specifier


# The MCP config names the per-run bearer's env var; Claude Code expands
# ``${NAME}`` in ``--mcp-config`` server headers at load, and the value rides the
# child env only (``_build_env``). The name comes from the model that owns it
# (``McpEnv``), the same variable the Codex and OpenCode drivers use.
_CLAUDE_MCP_TOKEN_ENV: str = str(McpEnv.model_fields["mcp_token"].validation_alias)


def _claude_mcp_config_dir(ctx: AgentRunContext) -> Path:
    """Run-temp child holding ``mcp.json``; denied to Claude's read and edit tools."""
    return run_private_dir(ctx.tmpdir, ".claude")


def _claude_mcp_server_entry(ctx: AgentRunContext, agent_id: str) -> dict[str, Any]:
    """MCP ``http`` entry whose ``Authorization`` header names the bearer's env var."""
    entry = mcp_http_server_entry(ctx, agent_id)
    headers = entry.get("headers")
    if ctx.mcp_auth_token and isinstance(headers, dict):
        headers["Authorization"] = f"Bearer ${{{_CLAUDE_MCP_TOKEN_ENV}}}"
    return entry


def write_mcp_config(ctx: AgentRunContext) -> str:
    config_dir = _claude_mcp_config_dir(ctx)
    config_dir.mkdir(parents=True, exist_ok=True)
    config_path = config_dir / "mcp.json"
    # Always write both role URLs at startup. This function runs once in the
    # orchestrator (agent_id="claude"), not inside a verifier span.
    # - MERGECRAFT_MCP_NAME       → /mcp/reviewer  (primary reviewer surface)
    # - MERGECRAFT_VERIFIER_MCP_NAME → /mcp/verifier  (verifier subagent surface)
    # Verifier subagents inherit the full mcp.json and call the verifier
    # server; their disallowedTools list gates the reviewer-surface entries.
    # D10 (OB4): forward the orchestrator agent id on the reviewer entry so
    # the server can attribute the primary reviewer's tool.call spans.
    reviewer_entry = _claude_mcp_server_entry(ctx, "claude")
    verifier_entry = _claude_mcp_server_entry(ctx, VERIFIER_AGENT_NAME)
    from mergecraft.review.consumer_mcp import consumer_mcp_stdio_entries

    # Single source of truth: main.py resolves these once, through
    # apply_trust_tier_to_repo_settings, and records both the objects and the
    # names it reports in the sticky record. Re-reading config.yaml here bypassed
    # that filtering, so a server the trust tier had dropped was still attached
    # while the run record omitted it.
    resolved = tuple(getattr(ctx.tool_state, "review_mcp_servers", ()) or ())
    extra: dict[str, dict[str, object]] = (
        consumer_mcp_stdio_entries(list(resolved)) if resolved else {}
    )
    # Owner-only from creation, like the drivers' other run config files.
    write_private_file(
        config_path,
        json.dumps(
            {
                "mcpServers": {
                    MERGECRAFT_MCP_NAME: reviewer_entry,
                    MERGECRAFT_VERIFIER_MCP_NAME: verifier_entry,
                    **extra,
                }
            }
        ),
    )
    # write_mcp_config runs in the root orchestrator, before the privilege
    # drop wraps the actual claude subprocess in setpriv — a plain mkdir()
    # here creates config_dir owned by root even though ctx.tmpdir itself is
    # already chowned to the agent user, since ownership of a newly created
    # directory follows the creating process's uid, not the parent's (same
    # bug class as codex.py's $CODEX_HOME).
    prepare_workspace_for_agent(str(config_dir))
    return str(config_path)


def claude_isolation_flags() -> list[str]:
    """Flags that keep Claude Code from loading project settings and extra MCP config."""
    return ["--setting-sources", "user", "--strict-mcp-config"]


def _claude_isolation_flags() -> list[str]:
    """Internal alias kept for the threat-model reference and existing callers."""
    return claude_isolation_flags()


def _write_claude_system_prompt(ctx: AgentRunContext, system: str) -> str:
    """Write the system prompt to a private file for ``--system-prompt-file`` (#1329).

    It sits beside ``mcp.json`` in the run's ``.claude`` directory, which the
    reviewer's ``Read``/``Edit`` tools are denied. The name is unique per call so
    concurrent runs sharing a tmpdir never read each other's prompt.
    """
    config_dir = _claude_mcp_config_dir(ctx)
    config_dir.mkdir(parents=True, exist_ok=True)
    path = config_dir / f"system-prompt-{uuid.uuid4().hex}.md"
    write_private_file(path, system)
    # Created by the root orchestrator; the dropped CLI must be able to read it.
    prepare_workspace_for_agent(str(config_dir))
    return str(path)


# Claude Code's provider-portable alias for the subagent family. On Bedrock or
# Vertex a first-party id is rejected; ``sonnet`` resolves per provider (through
# ``ANTHROPIC_DEFAULT_SONNET_MODEL`` when the operator pins one).
_CLAUDE_PORTABLE_SUBAGENT_ALIAS = "sonnet"


def _claude_cloud_routes(resolved_model: str | None) -> tuple[bool, bool]:
    """Return whether the Claude CLI runs on (Bedrock, Vertex) for ``resolved_model``.

    The one routing decision: :func:`_build_env` sets the CLI's flags from it and
    :func:`claude_subagent_model` picks the subagent id from it, so the two agree.
    """
    model = (resolved_model or "").strip()
    lowered = model.lower()
    bedrock_id = os.environ.get("BEDROCK_MODEL_ID", "").strip()
    vertex_id = os.environ.get("VERTEX_MODEL_ID", "").strip()
    bedrock = bool(
        "bedrock" in lowered
        or os.environ.get("CLAUDE_CODE_USE_BEDROCK", "").strip()
        or (bedrock_id and model == bedrock_id)
    )
    vertex = bool(
        "vertex" in lowered
        or os.environ.get("CLAUDE_CODE_USE_VERTEX", "").strip()
        or (vertex_id and model == vertex_id)
    )
    return bedrock, vertex


def claude_subagent_model(resolved_model: str | None = None) -> str:
    """Return the model id the Claude reviewer, recall and verifier subagents run (#1330).

    The catalog's ``anthropic/claude-sonnet`` id on the first-party API; Claude
    Code's portable ``sonnet`` alias when the CLI is routed to Bedrock or Vertex,
    by the same signals :func:`_build_env` routes the CLI on.
    """
    if any(_claude_cloud_routes(resolved_model)):
        return _CLAUDE_PORTABLE_SUBAGENT_ALIAS
    return claude_catalog_subagent_model()


def build_agents_json(
    *,
    verifier_denied_tools: Sequence[str] = (),
    subagent_denied_tools: Sequence[str] = (),
    agents_json: str | None = None,
) -> str:
    """Return Claude ``--agents`` JSON for reviewer and verifier subagents.

    When ``agents_json`` is supplied (registry render from AP2), return it
    verbatim for backward-compatible call sites.
    """
    if agents_json is not None:
        return agents_json
    verifier: dict[str, Any] = {
        "description": (
            "Read-only verification subagent for Critical/Major analyzer, CI and "
            "agent-authored findings. Confirms, downgrades, or drops before "
            f"publication against rubric v{VERIFIER_RUBRIC_VERSION}."
        ),
        "prompt": VERIFIER_SYSTEM_PROMPT,
        # Pinned in agents/verifier.py so the judge model recorded with a
        # verdict and the judge model actually dispatched cannot diverge
        # (#45). Sonnet is deliberately a different tier from the
        # orchestrator that wrote the finding.
        "model": pinned_judge_model("claude") or claude_subagent_model(),
    }
    denied = [format_mcp_tool_ref("claude", name) for name in verifier_denied_tools]
    if denied:
        verifier["disallowedTools"] = denied
    reviewer: dict[str, Any] = {
        "description": (
            "Read-only review subagent for lens-based code review. "
            "Reads only — no writes, no state-changing shell or MCP calls."
        ),
        "prompt": REVIEWER_SYSTEM_PROMPT,
        "model": claude_subagent_model(),
    }
    reviewer_denied = [format_mcp_tool_ref("claude", name) for name in subagent_denied_tools]
    if reviewer_denied:
        reviewer["disallowedTools"] = reviewer_denied
    # AR4.2 / S7 — never emit a ``tools`` allow-list on these definitions. A
    # subagent spec with a ``tools`` allow-list would re-grant a tool the
    # top-level ``--disallowedTools`` denies; the subagents are read-only and
    # carry only a deny list.
    agents = {
        REVIEWER_AGENT_NAME: reviewer,
        VERIFIER_AGENT_NAME: verifier,
    }
    return json.dumps(agents)


async def _install(_token: str | None = None) -> str:
    path = shutil.which("claude")
    if path:
        return path
    # Prefer locally installed package binary if present
    local = Path(ctx_tmpdir_fallback()) / "node_modules" / ".bin" / "claude"
    if local.exists():
        return str(local)
    msg = (
        "claude CLI not found on PATH. Install @anthropic-ai/claude-code "
        "or ensure `claude` is available."
    )
    raise FileNotFoundError(msg)


def ctx_tmpdir_fallback() -> str:
    return os.environ.get("MERGECRAFT_TEMP_DIR") or "/tmp"


def _claude_unmovable_secret_paths(ctx: AgentRunContext) -> list[str]:
    """Return the run's credential paths Claude must be denied (HS4).

    The static set is the runner's mounts and kernel state the image cannot
    move. Every private run directory is appended, in its literal and resolved
    spelling (``run_private_path_forms``): this run's own MCP config directory,
    which the CLI loads and the reviewer has no reason to read, and the run
    directories of the other harnesses a chain shares the temp dir with. The
    run-specific Codex ``auth.json`` is named as well, because the image
    controls that file's mode and a ``Read`` would otherwise expose the
    subscription token to the reviewer.
    """
    paths = [*_CLAUDE_UNMOVABLE_SECRET_PATHS, *run_private_path_forms(ctx)]
    try:
        from mergecraft.agents.codex import _codex_home

        paths.append(str(_codex_home(ctx) / "auth.json"))
    except Exception as exc:  # pragma: no cover — env resolution only; never fail the spawn
        logger.debug("claude read scoping: could not resolve the Codex auth path: {}", exc)
    return paths


def _is_within(path: Path, root: Path) -> bool:
    """Return whether ``path`` resolves inside ``root`` (no symlink surprises)."""
    try:
        path.relative_to(root.resolve())
    except (OSError, ValueError):
        return False
    return True


def _read_paths_from_tool_input(tool_input: object, tool_name: str) -> list[str]:
    """Return the file/glob paths named by a Claude read tool's input."""
    if not isinstance(tool_input, dict):
        return []
    paths: list[str] = []
    for key in _CLAUDE_READ_PATH_KEYS:
        if key == "pattern" and tool_name not in _CLAUDE_PATH_PATTERN_TOOLS:
            continue
        value = tool_input.get(key)
        if isinstance(value, str) and value:
            paths.append(value)
    return paths


@dataclass(frozen=True, slots=True)
class ToolResultSpill:
    """Where the Claude Code CLI of one run saves tool results too large to show inline.

    The CLI writes them to ``<config_dir>/projects/<project>/<session_id>/tool-results/``
    and the model Reads them back. ``config_dir`` is ``$CLAUDE_CONFIG_DIR`` or
    ``$HOME/.claude`` of the environment the CLI runs with; ``session_id`` is
    the one the run's own ``system`` init event announces.
    """

    config_dir: Path
    session_id: str


def claude_config_dir(env: Mapping[str, str]) -> Path | None:
    """The config dir the CLI uses under ``env``; ``None`` when it cannot be told."""
    configured = (env.get("CLAUDE_CONFIG_DIR") or "").strip()
    if configured:
        path = Path(configured)
        return path if path.is_absolute() else None
    home = (env.get("HOME") or "").strip()
    if not home or not Path(home).is_absolute():
        return None
    return Path(home) / ".claude"


def _is_own_tool_result_spill(resolved: Path, spill: ToolResultSpill | None) -> bool:
    """True when ``resolved`` (a real path) lies inside this run's tool-result directory.

    Exactly ``<config>/projects/<one segment>/<session_id>/tool-results/<entry>``,
    compared on real paths, so a symlink out of it or a ``..`` escape is not
    inside. Transcripts, memory, settings and another session's directory are
    not exempt.
    """
    # The id is compared with one real path component, so an id that is not
    # one plain segment (``..``, ``a/b``, empty) can never match.
    if spill is None or not spill.session_id:
        return False
    try:
        projects = (spill.config_dir / "projects").resolve()
        parts = resolved.relative_to(projects).parts
    except (OSError, ValueError):
        return False
    return len(parts) >= 4 and parts[1] == spill.session_id and parts[2] == "tool-results"


def audit_read_boundary(
    records: Sequence[ToolCallRecord],
    *,
    checkout: Path,
    tmpdir: Path,
    tool_result_spill: ToolResultSpill | None = None,
) -> list[str]:
    """Return every read named by ``records`` that is outside the boundary (HS4).

    The boundary is **checkout union run tmpdir** — the two roots a review run
    is allowed to read. A ``Read`` / ``Glob`` / ``Grep`` call naming a path in
    neither is an out-of-scope read: the original path string is returned and
    each violation is logged as one run-record warning naming it. Only those
    three tools are audited; a ``Bash`` call's paths belong to the trajectory
    substrate, not this check. A relative path resolves against the checkout,
    so a ``..`` escape is reported.

    A read inside the run's own tool-result spill directory
    (``tool_result_spill``) is not a violation: the CLI saved a large result
    there and the model reads it back. It stays in ``records``; only the
    warning is not raised.

    Detection only, and total: it never raises into the run — a path that
    cannot be resolved is treated as out of boundary.
    """
    from mergecraft.security.review_integrity import assert_checkout_read_boundary

    checkout_root = Path(checkout)
    tmpdir_root = Path(tmpdir)
    violations: list[str] = []
    for record in records:
        if getattr(record, "tool", None) not in _CLAUDE_READ_AUDIT_TOOLS:
            continue
        for raw in getattr(record, "paths", None) or ():
            text = str(raw)
            candidate = Path(text)
            if not candidate.is_absolute():
                candidate = checkout_root / candidate
            try:
                resolved = candidate.resolve()
            except OSError:
                resolved = candidate
            if _is_within(resolved, tmpdir_root):
                continue
            if _is_own_tool_result_spill(resolved, tool_result_spill):
                continue
            try:
                assert_checkout_read_boundary(checkout_root, [resolved])
            except PermissionError:
                violations.append(text)
                logger.warning(
                    "claude read boundary: read of {!r} is outside the checkout and run "
                    "tmpdir; recorded as a run-record warning",
                    text,
                )
    return violations


_STDERR_TAIL_LINES = 20


def _claude_attempt_context(*, model: str | None, skip_permissions: bool) -> str:
    parts = [f"model={model or 'default'}"]
    if skip_permissions:
        parts.append("--dangerously-skip-permissions")
    if os.environ.get("CI") == "true":
        parts.append("CI=true")
    return ", ".join(parts)


def _build_claude_failure_error(
    *,
    returncode: int,
    stderr: str,
    model: str | None,
    skip_permissions: bool,
) -> str:
    context = _claude_attempt_context(model=model, skip_permissions=skip_permissions)
    stderr_lines = [line for line in (stderr or "").strip().splitlines() if line.strip()]
    if stderr_lines:
        tail = stderr_lines[-_STDERR_TAIL_LINES:]
        stderr_part = "; stderr tail: " + " | ".join(tail)
    else:
        stderr_part = " (no stderr output)"
    return f"claude exited {returncode} ({context}){stderr_part}"


def _build_env(ctx: AgentRunContext) -> dict[str, str]:
    extras: dict[str, str] = {"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
    if ctx.mcp_auth_token:
        # The value ``mcp.json`` references by name (``_claude_mcp_server_entry``).
        extras[_CLAUDE_MCP_TOKEN_ENV] = ctx.mcp_auth_token
    bedrock, vertex = _claude_cloud_routes(ctx.resolved_model)
    if bedrock:
        extras["CLAUDE_CODE_USE_BEDROCK"] = "1"
    if vertex:
        extras["CLAUDE_CODE_USE_VERTEX"] = "1"
    return build_agent_env("claude", extras, model=ctx.resolved_model)


def _capture_claude_assistant_message(
    event: dict[str, Any],
    open_pairs: dict[str, ProviderLLMPair | None],
    policy: ContentCapture,
) -> None:
    """Capture an ``assistant`` event's payloads on the open ``llm.call`` span (OB3).

    Claude's ``stream-json`` emits a full ``assistant`` message snapshot per
    turn — the only payload visibility a CLI harness gives mergeCraft (the
    raw API request/response is never seen; the note in
    ``agents/_stream_consumer.py`` records the per-harness coverage). Text
    blocks become ``gen_ai.output.messages`` and ``thinking`` blocks become
    ``mergecraft.thinking``, both through the OB2 content gate (D9 —
    reasoning inherits the prompt gate, never a looser one). A
    ``redacted_thinking`` block is marked ``provider_redacted`` so it reads
    differently from "no reasoning happened".

    Total and non-throwing (convention 3): any malformed shape degrades to
    no payload attrs, never an exception into the stream loop.
    """
    try:
        message = event.get("message")
        if not isinstance(message, dict):
            return
        content = message.get("content")
        if not isinstance(content, list):
            return
        message_id = str(message.get("id") or "")
        pair = open_pairs.get(message_id)
        if pair is None:
            # The stream does not always key cleanly — fall back to the
            # sole open pair (the typical shape is one message at a time).
            live = [candidate for candidate in open_pairs.values() if candidate is not None]
            pair = live[0] if len(live) == 1 else None
        if pair is None:
            return
        span = pair.llm
        texts = [
            block["text"]
            for block in content
            if isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
            and block.get("text")
        ]
        thinking = [
            block["thinking"]
            for block in content
            if isinstance(block, dict)
            and block.get("type") == "thinking"
            and isinstance(block.get("thinking"), str)
            and block.get("thinking")
        ]
        has_redacted_thinking = any(
            isinstance(block, dict) and block.get("type") == "redacted_thinking"
            for block in content
        )
        if texts:
            for key, value in output_messages_attrs(
                [{"role": "assistant", "content": text} for text in texts],
                policy=policy,
            ).items():
                span.set_attribute(key, value)
        if thinking:
            for key, value in thinking_attrs("\n\n".join(thinking), policy=policy).items():
                span.set_attribute(key, value)
        elif has_redacted_thinking:
            for key, value in thinking_attrs(None, policy=policy, provider_redacted=True).items():
                span.set_attribute(key, value)
    except Exception as exc:
        logger.debug("claude assistant payload capture failed: {}", exc)


def _claude_stream_event_handler(
    *,
    tracer: Tracer | None,
    parent_span_id: str | None,
    model_id: str,
    resolved_model: str | None = None,
    capture_policy: ContentCapture | None = None,
    input_prompt: str | None = None,
    read_records: list[ToolCallRecord] | None = None,
    tool_state: ToolState | None = None,
) -> tuple[Any, Callable[[], None]]:
    """Build a per-event handler that emits ``tool.call`` / ``llm.call`` spans.

    ``claude --print --output-format stream-json`` sends a ``system`` init,
    ``assistant`` message snapshots (a full message with ``content`` blocks
    and ``usage``; one API message can arrive as several snapshots with the
    same ``message.id``), ``user`` messages carrying ``tool_result`` blocks,
    and a final ``result``. With ``--include-partial-messages`` it also sends
    Anthropic's streaming-API events (``message_start``,
    ``content_block_start``, ``message_delta``, ``message_stop``) wrapped in
    ``stream_event``; the same events unwrapped, and a top-level
    ``tool_result``, are the older shape the W5 fixtures pin. Every form
    drives the same bookkeeping:

    - one ``provider.call`` / ``llm.call`` pair per ``message.id``, opened by
      whichever form names the message first and never opened twice; a
      sub-agent's message (``parent_tool_use_id`` naming an open tool call)
      parents on that ``tool.call``, every other message on the run's span;
    - per-message usage folded into the run accumulator by increase only, so
      a message seen as several snapshots, or in both forms, is counted once;
      a non-empty ``usage`` on the ``result`` event replaces the run totals,
      and usage reported after the ``result`` is ignored;
    - one ``tool.call`` span per ``tool_use`` id, a child of the ``llm.call``
      of the message that made it (calls of one message are siblings), closed
      by the matching ``tool_result`` (failed when ``is_error``);
    - one read-audit record per ``Read`` / ``Glob`` / ``Grep`` ``tool_use``
      id (HS4), whose paths are completed when a later form carries the input
      an earlier one left empty. Sub-agent calls (``parent_tool_use_id`` set)
      are recorded like the reviewer's own.

    Returns:
        tuple: ``(handler, close_all)`` where ``handler`` is the per-event
        callable and ``close_all`` is a no-arg function that closes any
        still-open spans in LIFO order. ``close_all`` MUST be called after
        ``consume_stream`` returns to avoid leaking ``_ACTIVE_SPAN`` between
        runs (the W5 fixture's event order can close an outer ``llm.call``
        span before an inner ``tool.call`` span, which would otherwise
        leave the tool span as the active span when the next test runs).
    """
    from mergecraft.evidence.trajectory import ToolCallRecord

    # W5 / H1 / M2 — one ``ProviderLLMPair`` per API message, not two
    # independent dicts keyed by the same id. Opening the provider span and
    # the LLM span is atomic: they share a ``parent_span_id`` and both
    # enter before the first event. The close path is symmetric: the inner
    # ``llm.call`` span closes first (LIFO), then the outer
    # ``provider.call`` span.
    open_pairs: dict[str, ProviderLLMPair | None] = {}
    # Messages in the order they opened (still open), every message id ever
    # opened (a later form of a closed message must not reopen it), and the
    # usage of each message already folded into the accumulator.
    open_messages: list[str] = []
    known_messages: set[str] = set()
    message_usage: dict[str, dict[str, int]] = {}
    # The tool calls each open message made; it closes once they are answered.
    message_tools: dict[str, list[str]] = {}
    unanswered_tools: set[str] = set()
    streamed_message: list[str] = []  # the last ``message_start`` id, if any
    # Set by the ``result`` event: its usage is the run's total, so a message
    # reported after it adds nothing.
    result_seen: list[bool] = []
    # The span the run's own messages parent on, read once from the active span
    # before any span of this handler exists (``parent_span_id`` wins).
    root_parent: list[str | None] = []
    # Messages whose pair is parented on the tool call that started them.
    parented_on_tool: set[str] = set()
    open_tool_spans: dict[str, Any] = {}
    tool_spans_with_input: set[str] = set()
    seen_tools: set[str] = set()
    from mergecraft.agents.read_receipts import NativeReads

    native_reads = NativeReads(tool_state)
    read_record_by_tool: dict[str, ToolCallRecord] = {}
    # #858 — Bash calls awaiting their result, by tool_use id.
    pending_execs: dict[str, str] = {}

    def _note_exec_use(block: object) -> None:
        if not isinstance(block, dict) or block.get("name") not in _CLAUDE_RECORDED_EXEC_TOOLS:
            return
        tool_input = block.get("input")
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
        tool_id = str(block.get("id") or "")
        if tool_id and isinstance(command, str) and command:
            pending_execs.setdefault(tool_id, command)

    def _note_read(tool_id: str, tool_name: str, tool_input: object) -> None:
        """HS4 — record a read tool's paths whether or not a tracer is live.

        The post-run audit (``audit_read_boundary``) consumes this list; it is
        detection over the reads that actually happened. One record per tool
        id: a later form of the same call adds the paths an earlier form did
        not carry (the streaming API announces a ``tool_use`` with an empty
        input). A call without an id cannot be matched and is always recorded.
        """
        if read_records is None or tool_name not in _CLAUDE_READ_AUDIT_TOOLS:
            return
        paths = _read_paths_from_tool_input(tool_input, tool_name)
        record = read_record_by_tool.get(tool_id) if tool_id else None
        if record is None:
            record = ToolCallRecord(
                sequence=len(read_records) + 1,
                tool=tool_name,
                signature=f"{tool_name}:{tool_id}",
                intent="read",
                ok=True,
                paths=paths,
            )
            read_records.append(record)
            if tool_id:
                read_record_by_tool[tool_id] = record
            return
        missing = [path for path in paths if path not in record.paths]
        if missing:
            record.paths = [*record.paths, *missing]

    def _stamp_tool_input(span: Any, tool_input: Any) -> None:
        span.set_attribute("tool.input", tool_input)
        enrich_tool_request(span, arguments=tool_input)
        span.set_attribute("gen_ai.tool.input", redact_tool_payload(tool_input))

    def _note_tool_use(
        block: dict[str, Any], message_id: str | None, *, read_noted: bool = False
    ) -> None:
        """Handle one ``tool_use`` block, from a snapshot or a ``content_block_start``."""
        tool_id = str(block.get("id") or "")
        tool_name = str(block.get("name") or "unknown")
        tool_input = block.get("input") or {}
        _note_exec_use(block)
        if not read_noted:
            _note_read(tool_id, tool_name, tool_input)
        if tool_id and tool_id in seen_tools:
            span = open_tool_spans.get(tool_id)
            if span is not None and tool_input and tool_id not in tool_spans_with_input:
                _stamp_tool_input(span, tool_input)
                tool_spans_with_input.add(tool_id)
            return
        if tool_id:
            seen_tools.add(tool_id)
            unanswered_tools.add(tool_id)
            if message_id is not None and message_id in message_tools:
                message_tools[message_id].append(tool_id)
        if tracer is None:
            return
        # A tool call is a child of the message that made it, so the calls of
        # one message are siblings. The span is not entered: nothing runs
        # in-process under it, and entering it would make it the default
        # parent of whatever opens next.
        message_pair = open_pairs.get(message_id) if message_id is not None else None
        span = tracer.start_span(
            "tool.call",
            parent_span_id=(
                message_pair.llm.span_id
                if isinstance(message_pair, ProviderLLMPair)
                else _root_parent()
            ),
        )
        span.set_attribute("tool.name", tool_name)
        span.set_attribute("tool.id", tool_id)
        span.set_attribute("tool.server", "claude")
        span.set_attribute("gen_ai.operation.name", "execute_tool")
        span.set_attribute("gen_ai.tool.name", tool_name)
        span.set_attribute("gen_ai.tool.call.id", tool_id)
        _stamp_tool_input(span, tool_input)
        if tool_input:
            tool_spans_with_input.add(tool_id)
        span.ts_start_ns = time.time_ns()
        open_tool_spans[tool_id] = span

    def _note_tool_result(tool_use_id: str, content: object, is_error: object) -> None:
        """Handle one ``tool_result``, from a ``user`` message or the older top-level event."""
        native_reads.finish(tool_use_id, content, success=is_error is None or is_error is False)
        _record_claude_exec_result(tool_state, pending_execs, tool_use_id, content, is_error)
        unanswered_tools.discard(tool_use_id)
        span = open_tool_spans.pop(tool_use_id, None)
        if span is None:
            return
        output = content or ""
        span.ts_end_ns = time.time_ns()
        enrich_tool_response(span, output=output)
        span.set_attribute("tool.output", output)
        span.set_attribute("gen_ai.tool.output", redact_tool_payload(output))
        # A failed call is a failed span, as in the other drivers. It is the
        # tool's failure, not the turn's: no stream error is set.
        if is_error is True:
            span.set_attribute("tool.exit_code", "error")
            span.set_status("error", "tool result reported failure")
        span.close()
        # T1 / D5 — known-verb tools also emit a verb-specific child
        # span (tool.browse for ``browser``, etc.) for finer-grained
        # Logfire grouping. Fire-and-forget; no new bookkeeping.
        tool_name = str(span._attrs.get("tool.name", "unknown"))
        emit_verb_subevent(
            tracer,
            parent_span_id=span.span_id,
            tool_name=tool_name,
            attrs=dict(span._attrs),
        )

    def _root_parent() -> str | None:
        if parent_span_id is not None:
            return parent_span_id
        if not root_parent:
            from mergecraft.tracing.tracer import _ACTIVE_SPAN, Span

            active = _ACTIVE_SPAN.get()
            root_parent.append(active.span_id if isinstance(active, Span) else None)
        return root_parent[0]

    def _fold_message_usage(
        accumulator: StreamSpanAccumulator, message_id: str, usage_payload: object
    ) -> dict[str, int]:
        """Fold a message's usage into the run totals by increase only.

        Each form of a message reports its usage so far (a later snapshot or
        ``message_delta`` repeats or extends it), so only the increase over
        what this message already contributed is absorbed: a message is
        counted once however many times, and in however many forms, it
        arrives.
        """
        seen = message_usage.setdefault(message_id, {})
        if not isinstance(usage_payload, dict) or result_seen:
            return seen
        increase: dict[str, int] = {}
        for key in _CLAUDE_MESSAGE_USAGE_COUNTERS:
            try:
                value = int(usage_payload.get(key) or 0)
            except (TypeError, ValueError, OverflowError):
                # ``Infinity`` / ``1e999`` parse as JSON; a counter that is no
                # integer is ignored, the rest of the event still handled.
                continue
            if value > seen.get(key, 0):
                increase[key] = value - seen.get(key, 0)
                seen[key] = value
        if increase:
            accumulator.absorb_usage(increase)
        return seen

    def _stamp_message_usage(message_id: str) -> None:
        pair = open_pairs.get(message_id)
        if not isinstance(pair, ProviderLLMPair):
            return
        seen = message_usage.get(message_id, {})
        tokens_in = seen.get("input_tokens", 0)
        tokens_out = seen.get("output_tokens", 0)
        pair.llm.set_attribute("cost.tokens_in", tokens_in)
        pair.llm.set_attribute("cost.tokens_out", tokens_out)
        pair.llm.set_attribute("gen_ai.usage.input_tokens", tokens_in)
        pair.llm.set_attribute("gen_ai.usage.output_tokens", tokens_out)

    def _open_message(
        message_id: str, *, model_event: str, parent_tool_use_id: object = None
    ) -> None:
        """Open the message's pair unless any form of it opened one already.

        A sub-agent's message (``parent_tool_use_id`` naming an open tool
        call) parents on that call; every other message on the run's span.
        """
        if message_id in known_messages:
            return
        known_messages.add(message_id)
        open_messages.append(message_id)
        message_tools[message_id] = []
        if tracer is None:
            return
        # T2 / D10 — ``provider.call`` is a real span kind, not an attr. It
        # opens with the message and closes when the message is done, so the
        # Logfire tree groups every Anthropic request under one row with its
        # transport family on it; the ``llm.call`` span emitted below becomes
        # the parent of any ``http.client.request`` row for visibility into
        # the actual wire call. W5 / H1 — open via the shared pair helper so
        # the provider + llm attrs + ts_start_ns + ``__enter__`` are applied
        # atomically; the resulting ``ProviderLLMPair`` is the single state
        # unit per attempt.
        parent_tool = (
            open_tool_spans.get(parent_tool_use_id) if isinstance(parent_tool_use_id, str) else None
        )
        if parent_tool is not None:
            parented_on_tool.add(message_id)
        pair = _open_provider_llm_pair(
            tracer,
            model_id=model_id,
            family="anthropic",
            provider_id="anthropic",
            parent_span_id=parent_tool.span_id if parent_tool is not None else _root_parent(),
        )
        span = pair.llm if pair is not None else None
        if span is not None:
            # W6 / L3 — ``_open_provider_llm_pair`` already stamps
            # ``model.id`` on the parent ``provider.call`` span (the
            # canonical home per the helper docstring). The llm span
            # inherits the value through the OTel/mergeCraft parent
            # chain; do not re-stamp here.
            span.set_attribute("model.event", model_event)
            span.set_attribute("gen_ai.operation.name", "chat")
            span.set_attribute("gen_ai.system", "anthropic")
            tracing_model = resolved_model or model_id
            span.set_attribute("gen_ai.request.model", tracing_model)
            for key, value in response_attrs(model=tracing_model).items():
                span.set_attribute(key, value)
            # O4 (OB3) — the one request knob the claude harness
            # exposes: the effort level mergeCraft itself passes as
            # ``--effort``. No stable OTel name → mergecraft.*.
            for attr_key, attr_value in request_attrs(
                model=None,
                params=ModelParams(reasoning_effort=_CLAUDE_EFFORT),
            ).items():
                span.set_attribute(attr_key, attr_value)
            if capture_policy is not None and input_prompt:
                for attr_key, attr_value in input_messages_attrs(
                    [{"role": "user", "content": input_prompt}],
                    policy=capture_policy,
                ).items():
                    span.set_attribute(attr_key, attr_value)
        open_pairs[message_id] = pair

    def _parent_on_task(message_id: str, parent_tool_use_id: object) -> None:
        """Parent an open pair on the tool call a later form of its message names.

        A pair opened by a ``stream_event`` ``message_start`` (whose envelope
        names no parent) learns its ``Task`` from the ``assistant`` snapshot.
        A span's parent is read when it closes, so an open pair can still
        move; a pair already parented on a tool call, or closed, stays.
        """
        if message_id in parented_on_tool or not isinstance(parent_tool_use_id, str):
            return
        pair = open_pairs.get(message_id)
        task = open_tool_spans.get(parent_tool_use_id)
        if isinstance(pair, ProviderLLMPair) and task is not None:
            pair.provider.parent_span_id = task.span_id
            parented_on_tool.add(message_id)

    def _close_message(message_id: str) -> None:
        if message_id in open_messages:
            open_messages.remove(message_id)
        message_tools.pop(message_id, None)
        # W4 / M6 — ``Span.close`` inside the helper owns end-time +
        # active-context reset.
        _close_provider_llm_pair(open_pairs.pop(message_id, None))

    def _close_answered_messages() -> None:
        """Close the most recently opened messages whose tool calls are all answered.

        Closing stops at the first message still waiting on a tool (a ``Task``
        whose sub-agent is running), so spans close in LIFO order and a
        sub-agent's messages nest under the tool call that started them.
        """
        for message_id in reversed(list(open_messages)):
            if any(tool_id in unanswered_tools for tool_id in message_tools.get(message_id, ())):
                return
            _close_message(message_id)

    def _snapshot_message_id(message: dict[str, Any]) -> str:
        raw = message.get("id")
        if isinstance(raw, str) and raw:
            return raw
        # No id to key on: the sole open message is the one it belongs to;
        # otherwise every id-less snapshot is one shared message. Two of them
        # can then never be counted twice (their usage folds by increase), at
        # the cost of one span for snapshots the CLI does not send without an id.
        return open_messages[0] if len(open_messages) == 1 else _UNIDENTIFIED_MESSAGE

    def _handle_snapshot(accumulator: StreamSpanAccumulator, event: dict[str, Any]) -> None:
        """An ``assistant`` message snapshot: the stream-json form of a model turn."""
        message = event.get("message")
        if not isinstance(message, dict):
            return
        blocks = message.get("content")
        blocks = blocks if isinstance(blocks, list) else []
        # HS4 first: the read audit must not depend on the span bookkeeping below.
        for block in blocks:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                if block.get("name") == "Read" and not event.get("parent_tool_use_id"):
                    native_reads.request(str(block.get("id") or ""), block.get("input"))
                _note_read(
                    str(block.get("id") or ""), str(block.get("name") or ""), block.get("input")
                )
        message_id = _snapshot_message_id(message)
        if message_id not in known_messages:
            _close_answered_messages()
            _open_message(
                message_id,
                model_event="assistant",
                parent_tool_use_id=event.get("parent_tool_use_id"),
            )
        else:
            _parent_on_task(message_id, event.get("parent_tool_use_id"))
        _fold_message_usage(accumulator, message_id, message.get("usage"))
        _stamp_message_usage(message_id)
        for block in blocks:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                _note_tool_use(block, message_id, read_noted=True)
        # O5/O6 (OB3) — full assistant message snapshot; the harness's
        # only payload visibility. ``capture_policy=None`` keeps the
        # pre-OB3 attribute surface byte-identical.
        if tracer is not None and capture_policy is not None:
            _capture_claude_assistant_message(
                event, {message_id: open_pairs.get(message_id)}, capture_policy
            )

    def _handle_user(event: dict[str, Any]) -> None:
        """A ``user`` message: the answers to earlier tool calls."""
        message = event.get("message")
        blocks = message.get("content") if isinstance(message, dict) else None
        if not isinstance(blocks, list):
            return
        for block in blocks:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                _note_tool_result(
                    str(block.get("tool_use_id") or ""), block.get("content"), block.get("is_error")
                )
        _close_answered_messages()

    def _streamed_message_id(event: dict[str, Any], hint: object) -> str | None:
        for candidate in (
            event.get("message_id"),
            (event.get("message") or {}).get("id")
            if isinstance(event.get("message"), dict)
            else None,
            hint,
        ):
            if isinstance(candidate, str) and candidate:
                return candidate
        if streamed_message:
            return streamed_message[-1]
        return open_messages[-1] if open_messages else None

    def _handle_streaming_api_event(
        accumulator: StreamSpanAccumulator,
        event: dict[str, Any],
        hint: object = None,
        *,
        parent_tool_use_id: object = None,
    ) -> None:
        """Anthropic's streaming-API events, top-level or unwrapped from ``stream_event``.

        The ``stream_event`` envelope's ``parent_tool_use_id`` is forwarded to
        the pair a ``message_start`` opens. The pinned CLI (2.1.330) writes
        ``null`` there on every envelope, so a sub-agent's pair is parented on
        its ``Task`` when the message's ``assistant`` snapshot names it.
        """
        event_type = event.get("type")

        if event_type == "message_start":
            message = event.get("message") or {}
            message_id = str(message.get("id") or "") or _UNIDENTIFIED_MESSAGE
            streamed_message[:] = [message_id]
            _open_message(
                message_id, model_event="message_start", parent_tool_use_id=parent_tool_use_id
            )
            _fold_message_usage(accumulator, message_id, message.get("usage"))
            _stamp_message_usage(message_id)
            return

        if event_type == "message_delta":
            # The usage sits beside ``delta`` in the streaming API; the W5
            # fixture puts it inside. The stream does not always carry the
            # message id; the message being streamed is the one it updates.
            delta = event.get("delta") or {}
            usage_payload = event.get("usage")
            if not isinstance(usage_payload, dict):
                usage_payload = delta.get("usage") if isinstance(delta, dict) else None
            streamed_id = _streamed_message_id(event, hint)
            if streamed_id is None:
                return
            _fold_message_usage(accumulator, streamed_id, usage_payload)
            _stamp_message_usage(streamed_id)
            return

        if event_type == "message_stop":
            # Close the in-flight pairs. The claude stream does not always
            # carry the message id on stop, so close all open pairs —
            # typical shape is one open message at a time. W5 / H1 — the
            # ``ProviderLLMPair`` owns the close discipline (inner llm span
            # first, outer provider span second).
            for message_id in reversed(list(open_messages)):
                _close_message(message_id)
            streamed_message.clear()
            return

        if event_type == "content_block_start":
            content_block = event.get("content_block") or {}
            if isinstance(content_block, dict) and content_block.get("type") == "tool_use":
                if content_block.get("name") == "Read" and not parent_tool_use_id:
                    native_reads.request(
                        str(content_block.get("id") or ""), content_block.get("input")
                    )
                _note_tool_use(content_block, _streamed_message_id(event, hint))
            return

        if event_type == "tool_result":
            # The older shape's top-level answer; stream-json carries it as a
            # block in a ``user`` message. ``content_block_stop`` closes
            # nothing: a block index does not name a tool id.
            _note_tool_result(
                str(event.get("tool_use_id") or ""), event.get("content"), event.get("is_error")
            )

    def _handler(accumulator: StreamSpanAccumulator, event: dict[str, Any]) -> None:
        event_type = event.get("type")

        if event_type == "assistant":
            _handle_snapshot(accumulator, event)
            return

        if event_type == "user":
            _handle_user(event)
            return

        if event_type == "stream_event":
            inner = event.get("event")
            if isinstance(inner, dict):
                _handle_streaming_api_event(
                    accumulator,
                    inner,
                    event.get("api_message_id"),
                    parent_tool_use_id=event.get("parent_tool_use_id"),
                )
            return

        if event_type in _CLAUDE_STREAMING_API_EVENTS:
            _handle_streaming_api_event(accumulator, event)
            return

        if event_type == "result":
            payload = event.get("result")
            if isinstance(payload, str):
                accumulator.set_output(payload)
            # ``is_error: true`` or an ``error*`` subtype is the provider saying
            # the turn failed, even when the CLI exits 0 (D4). Keep its message as
            # the attempt's stream error so ``classify`` fails the attempt and the
            # retry decision sees the real reason.
            subtype = event.get("subtype")
            error_subtype = isinstance(subtype, str) and subtype.strip().lower().startswith("error")
            if event.get("is_error") is True or error_subtype:
                message = (
                    payload
                    if isinstance(payload, str) and payload.strip()
                    else (
                        subtype if isinstance(subtype, str) and subtype.strip() else "error result"
                    )
                )
                accumulator.set_stream_error(message)
            # The ``result`` event's ``usage`` is the authoritative final
            # total — replacing (not absorbing) avoids double-counting the
            # token usage the per-message events already folded into the
            # accumulator. W5.7's equivalence test pins this: the streaming
            # ``AgentResult.usage`` must match the legacy blob parser's
            # last-line JSON parse. A result without usage (an error result)
            # keeps what the messages reported; a message after the result
            # adds nothing.
            final_usage = event.get("usage")
            if isinstance(final_usage, dict) and final_usage:
                accumulator.replace_usage(final_usage)
            result_seen.append(True)
            cost = event.get("total_cost_usd")
            if isinstance(cost, (int, float)):
                accumulator.cost_usd = float(cost)
            _close_answered_messages()

    def close_all() -> None:
        """Close any still-open spans in LIFO order.

        The streaming event order does not guarantee LIFO span closure
        (the W5 fixture's ``message_stop`` arrives before ``tool_result``
        for the message that owns the tool call). Calling ``__exit__``
        on the outer span first would reset ``_ACTIVE_SPAN`` to the
        value held before the outer span was entered, which can drop the
        inner span's token from the stack and leak the inner span into
        the next test's context. Closing in LIFO order — last opened,
        first closed — preserves the expected ``_ACTIVE_SPAN`` stack
        discipline and explicitly clears the slot when the run finishes.
        """
        from mergecraft.tracing.tracer import _ACTIVE_SPAN

        # Tool spans are inner-most; close them first. They are never entered,
        # so ``close`` only stamps the end and emits them.
        for tool_id in list(open_tool_spans.keys()):
            span = open_tool_spans.pop(tool_id)
            if span is not None:
                span.close()
        # W5 / H1 / M2 — one ``ProviderLLMPair`` per message owns both
        # the inner ``llm.call`` span and the outer ``provider.call`` span
        # close path. LIFO over the open messages mirrors the close
        # discipline the inner ``_close_provider_llm_pair`` already enforces.
        for message_id in reversed(list(open_messages)):
            _close_message(message_id)
        # Defensive: the streaming event order can leave ``_ACTIVE_SPAN``
        # pointing at a closed span because individual ``close`` calls
        # popped the wrong ContextVar frame. Clear the slot so the next
        # run starts from a known-clean state.
        active = _ACTIVE_SPAN.get()
        if active is not None and getattr(active, "_context_token", None) is None:
            _ACTIVE_SPAN.set(None)

    return _handler, close_all


def _claude_tool_result_spill(
    env: dict[str, str], init_session_ids: Sequence[str]
) -> ToolResultSpill | None:
    """The run's spill directory, from the environment the CLI really gets.

    ``spawn_agent_cli`` hands the CLI ``agent_subprocess_env(env)`` (it may
    move ``HOME`` to the agent user's home), so the config dir is read from
    that. No session id, or no config dir, means nothing is exempt.
    """
    if not init_session_ids or not init_session_ids[0]:
        return None
    try:
        from mergecraft.utils.privilege import agent_subprocess_env

        config_dir = claude_config_dir(agent_subprocess_env(env))
    except Exception as exc:
        logger.debug("claude read boundary: no config dir for the spill exemption: {}", exc)
        return None
    if config_dir is None:
        return None
    return ToolResultSpill(config_dir=config_dir, session_id=init_session_ids[0])


def _resolve_active_tracer() -> Tracer | None:
    """Resolve the tracer for per-event ``tool.call`` / ``llm.call`` spans.

    Prefer the in-flight run tracer so driver spans parent onto the same
    Logfire tree. Fall back to ``claim_sink`` for tests that pre-seed a
    pending MemorySink without opening a parent span.
    """
    from mergecraft.tracing import resolve_driver_tracer

    return resolve_driver_tracer()


def _run_claude_once(
    *,
    cli: str,
    prompt: str,
    ctx: AgentRunContext,
    mcp_config: str,
    continue_session: bool = False,
    session: dict[str, str] | None = None,
) -> AgentResult:
    """Run one ``claude --print`` turn; ``session`` carries the session id between turns.

    The first turn records the stream's ``session_id`` into ``session``; a
    resume names it with ``--resume`` instead of ``--continue`` ("the last
    conversation in this directory"), so concurrent runs never resume each
    other's conversation (#1327). The system prompt goes in a private file and
    the user prompt on stdin, never argv: either can pass the 128 KiB
    per-argument ``execve`` limit (#1329).
    """
    from mergecraft.agents.harness_render import (
        append_reviewer_dispatch_instructions,
        render_for_run,
    )

    harness_render = render_for_run(ctx, "claude")
    model = None
    if ctx.resolved_model:
        model = _strip_provider_prefix(ctx.resolved_model)
    agents_payload = (
        harness_render.payload
        if isinstance(harness_render.payload, str)
        else json.dumps(harness_render.payload)
    )
    # HS4 — the deny list is the execution-tool set plus a ``Read``/``Edit``
    # rule for every credential path the OS identity cannot move (the runner's
    # mounts, other processes' ``environ``, and the run's Codex ``auth.json``).
    # ``build_claude_native_fs_denies`` is the one builder; a lazy import keeps
    # its monkeypatchable module attribute live for the read-scope pin.
    from mergecraft.agents.gates import build_claude_native_fs_denies

    disallowed_tools = ",".join(
        [
            *CLAUDE_EXEC_TOOL_DENY_RULES,
            *build_claude_native_fs_denies(_claude_unmovable_secret_paths(ctx)),
        ]
    )
    cmd = [
        cli,
        "--print",
        # The CLI refuses `--print --output-format=stream-json` without
        # `--verbose` ("requires --verbose") and exits 1 before emitting a
        # single event, so the whole run reads as "no events". Keep these
        # three together; dropping --verbose silently kills the backstop.
        "--verbose",
        "--output-format",
        "stream-json",
        # The reviewed checkout is untrusted input: load only the run's own
        # user settings, never project or local setting sources (CLAUDE.md,
        # .claude/settings*.json, commands, agents, skills, output styles,
        # .mcp.json), and accept MCP servers only from --mcp-config below.
        *_claude_isolation_flags(),
        "--mcp-config",
        mcp_config,
        "--disallowedTools",
        disallowed_tools,
        "--agents",
        build_agents_json(
            verifier_denied_tools=ctx.verifier_denied_tools,
            subagent_denied_tools=ctx.subagent_denied_tools,
            agents_json=agents_payload,
        ),
        "--effort",
        _CLAUDE_EFFORT,
    ]
    if model:
        cmd.extend(["--model", model])
    if continue_session:
        session_id = (session or {}).get("session_id")
        cmd.extend(["--resume", session_id] if session_id else ["--continue"])
    # Permission mode: skip interactive prompts in CI. AR4.3 / AR-D7 — this
    # stays: headless CI cannot answer a prompt, so the boundary is the
    # ``--disallowedTools`` deny list above, not an interactive confirmation.
    skip_permissions = os.environ.get("CI") == "true"
    if skip_permissions:
        cmd.append("--dangerously-skip-permissions")

    system = append_reviewer_dispatch_instructions(
        ctx.instructions.system,
        harness_render.metadata,
    )
    user_prompt = prompt or ctx.instructions.user
    if system:
        cmd.extend(["--system-prompt-file", _write_claude_system_prompt(ctx, system)])

    logger.info("invoking claude CLI (model={})", model or "default")
    accumulator = StreamSpanAccumulator(agent_name="claude")

    tracer = _resolve_active_tracer()

    # OB3 — resolve the content-capture policy only when a tracer is live;
    # the trust tier is ``derive_trust_tier()``'s output carried on the tool
    # state, never an env fallback (D7 — the cap must not be env-defeatable).
    capture_policy = (
        resolve_capture_policy(ctx.tool_state.trust_tier) if tracer is not None else None
    )
    ctx.tool_state.driver_reports_reads = True
    read_records: list[ToolCallRecord] = []
    handler, close_all_open_spans = _claude_stream_event_handler(
        tracer=tracer,
        parent_span_id=None,
        model_id=model or "default",
        resolved_model=ctx.resolved_model,
        capture_policy=capture_policy,
        input_prompt=user_prompt,
        read_records=read_records,
        tool_state=ctx.tool_state,
    )

    # HS4 — the session id the run's own ``system`` init event announces names
    # its tool-result spill directory; no other event's id counts.
    init_session_ids: list[str] = []
    cli_env = _build_env(ctx)

    def session_handler(acc: StreamSpanAccumulator, event: dict[str, Any]) -> None:
        if (
            not init_session_ids
            and event.get("type") == "system"
            and event.get("subtype") == "init"
            and isinstance(event.get("session_id"), str)
        ):
            init_session_ids.append(event["session_id"].strip())
        if session is not None:
            session_id = event.get("session_id")
            if isinstance(session_id, str) and session_id.strip():
                session.setdefault("session_id", session_id.strip())
        handler(acc, event)

    def classify(returncode: int, stderr_text: str) -> AgentResult:
        # HS4 — detection over the reads that actually happened: any ``Read`` /
        # ``Glob`` / ``Grep`` path outside the checkout and run tmpdir becomes a
        # run-record warning naming it. Total and non-throwing — a detection
        # failure is a debug line, never a failed review.
        try:
            from mergecraft.mcp.tool_state import primary_repo_state

            audit_read_boundary(
                read_records,
                checkout=Path(primary_repo_state(ctx.tool_state).dir),
                tmpdir=Path(ctx.tmpdir),
                tool_result_spill=_claude_tool_result_spill(cli_env, init_session_ids),
            )
        except Exception as exc:
            logger.debug("claude read boundary audit failed: {}", exc)

        if returncode == 0 and stderr_text.strip():
            for line in stderr_text.strip().splitlines()[-_STDERR_TAIL_LINES:]:
                logger.debug("[claude] {}", line)

        # A stream-recorded error (``result`` with ``is_error: true``) fails the
        # attempt whatever the exit code; its message is the provider's own and
        # is what the retry classifier must read.
        stream_error = accumulator.stream_error
        if stream_error:
            kind = classify_provider_error_kind(
                f"{stream_error}\n{stderr_text}", returncode=returncode
            )
            logger.warning("claude reported an error (exit={}): {}", returncode, stream_error)
            return AgentResult(
                success=False,
                output=accumulator.final_output,
                error=f"claude reported an error: {stream_error}",
                usage=accumulator.to_usage(),
                metadata=provider_error_metadata(kind=kind, returncode=returncode),
            )

        # Parsed events supply canonical output and usage. An empty stream
        # follows the explicit failure path below.
        if accumulator.parsed_event_count > 0:
            if returncode != 0:
                logger.warning(
                    "claude CLI failed (exit={}); stderr={!r}",
                    returncode,
                    stderr_text,
                )
                kind = classify_provider_error_kind(stderr_text, returncode=returncode)
                return AgentResult(
                    success=False,
                    output=accumulator.final_output,
                    error=_build_claude_failure_error(
                        returncode=returncode,
                        stderr=stderr_text,
                        model=model,
                        skip_permissions=skip_permissions,
                    ),
                    usage=accumulator.to_usage(),
                    metadata=provider_error_metadata(kind=kind, returncode=returncode),
                )
            return AgentResult(
                success=True,
                output=accumulator.final_output,
                usage=accumulator.to_usage(),
            )

        # Zero parsed events is not the same as "nothing went wrong". The CLI can
        # exit immediately -- a rejected credential, an unrecognised flag, a broken
        # install -- with its explanation on stderr and a non-zero code. Both are
        # already in hand here, and both used to be dropped: the run reported only
        # "claude CLI produced no events", which names a symptom and deletes the
        # evidence for it. Observed on run 33208727218, where the Claude backstop
        # engaged correctly and then failed with nothing to diagnose from.
        #
        # It also skipped ``is_retryable_cli_failure`` entirely, so a transient
        # failure was classified non-retryable and the model chain abandoned the
        # rung after one attempt. Closed issue #445 is the same defect in the codex
        # driver ("stdout error and turn.failed events are discarded, masking the
        # real failure"); this is its Claude twin.
        if stderr_text.strip():
            for line in stderr_text.strip().splitlines()[-_STDERR_TAIL_LINES:]:
                logger.warning("[claude] {}", line)
        if returncode != 0:
            error = _build_claude_failure_error(
                returncode=returncode,
                stderr=stderr_text,
                model=model,
                skip_permissions=skip_permissions,
            )
        else:
            # Exited cleanly and said nothing. Rare, and worth distinguishing from
            # a crash so the reader does not go looking for an exit code.
            context = _claude_attempt_context(model=model, skip_permissions=skip_permissions)
            lines = [line for line in stderr_text.strip().splitlines() if line.strip()]
            detail = (
                "; stderr tail: " + " | ".join(lines[-_STDERR_TAIL_LINES:])
                if lines
                else " (no stderr output)"
            )
            error = f"claude CLI produced no events and exited 0 ({context}){detail}"
        if returncode != 0:
            kind = classify_provider_error_kind(stderr_text, returncode=returncode)
            metadata = provider_error_metadata(kind=kind, returncode=returncode)
        else:
            metadata = {}
        return AgentResult(
            success=False,
            error=error,
            usage=accumulator.to_usage(),
            metadata=metadata,
        )

    return run_cli_attempt(
        CliHarnessSpec(
            label="claude",
            command=cmd,
            env=cli_env,
            accumulator=accumulator,
            handler=session_handler,
            classify=classify,
            close_spans=close_all_open_spans,
            stdin_text=user_prompt,
        ),
        ctx,
    )


async def _run(ctx: AgentRunContext) -> AgentResult:
    try:
        cli = await _install(None)
    except FileNotFoundError as err:
        return AgentResult(success=False, error=str(err))

    mcp_config = write_mcp_config(ctx)
    # Blocking Popen/wait/stream consume runs in a worker thread so
    # ``asyncio.wait_for`` in ``main`` can preempt the coroutine (W9.2).
    session: dict[str, str] = {}
    initial = await asyncio.to_thread(
        _run_claude_once,
        cli=cli,
        prompt=ctx.instructions.user,
        ctx=ctx,
        mcp_config=mcp_config,
        session=session,
    )
    initial.prompt = ctx.instructions.user

    async def resume(prompt: str) -> AgentResult:
        result = await asyncio.to_thread(
            _run_claude_once,
            cli=cli,
            prompt=prompt,
            ctx=ctx,
            mcp_config=mcp_config,
            continue_session=True,
            session=session,
        )
        result.prompt = prompt
        return result

    result = await run_post_run_retry_loop(ctx, initial=initial, resume=resume)
    return await finalize_agent_result(ctx, result)


claude = agent(name="claude", install=_install, run=_run, build_env=_build_env, integrity_gate=True)
