"""Gemini CLI agent harness — invokes ``gemini`` with MCP settings."""

from __future__ import annotations

import asyncio
import functools
import json
import os
import secrets
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger

from mergecraft.agents.cli_runner import CliHarnessSpec, cli_working_directory, run_cli_attempt
from mergecraft.agents.post_run import finalize_agent_result, run_post_run_retry_loop
from mergecraft.agents.reviewer import REVIEWER_AGENT_NAME, REVIEWER_SYSTEM_PROMPT
from mergecraft.agents.shared import (
    AgentResult,
    AgentRunContext,
    AgentUsage,
    agent,
    log_token_table,
    mcp_auth_headers,
    provider_error_metadata,
    stderr_tail_for_error,
    with_prompt,
)
from mergecraft.agents.verifier import VERIFIER_AGENT_NAME, VERIFIER_SYSTEM_PROMPT
from mergecraft.tracing._tool_attrs import (
    emit_verb_subevent,
    enrich_tool_request,
    enrich_tool_response,
)
from mergecraft.tracing.genai import (
    input_messages_attrs,
    output_messages_attrs,
    resolve_capture_policy,
)
from mergecraft.tracing.redaction import redact_tool_payload
from mergecraft.tracing.tracer import (
    ProviderLLMPair,
    _close_provider_llm_pair,
    _open_provider_llm_pair,
)
from mergecraft.types import MERGECRAFT_MCP_NAME, format_mcp_tool_ref
from mergecraft.utils.provider_failure import is_retryable_cli_failure
from mergecraft.utils.secrets import build_agent_env

if TYPE_CHECKING:
    from collections.abc import Callable, Collection

    from mergecraft.agents._stream_consumer import StreamSpanAccumulator
    from mergecraft.tracing.content import ContentCapture
    from mergecraft.tracing.tracer import Tracer

GEMINI_API_KEY_ENV = "GEMINI_API_KEY"
GOOGLE_GENERATIVE_AI_API_KEY_ENV = "GOOGLE_GENERATIVE_AI_API_KEY"

# S7 / AR-D16 — the Gemini sibling of the Claude deny list. Every production
# mode is non-committing, so the reviewer never needs Gemini's *built-in*
# write, shell or web tools; they are excluded unconditionally in the written
# settings. The pinned CLI reads ``tools.exclude`` (it feeds the tool registry
# and a deny rule per tool); older CLIs read a top-level ``excludeTools``, so
# both carry the list. ``-y`` below removes the interactive prompt in headless
# CI, so this exclusion list is the boundary. The names are unchanged on the
# pinned CLI in ``docker/agent-clis/package.json``.
GEMINI_BUILTIN_DENIED_TOOLS = (
    "write_file",
    "replace",
    "run_shell_command",
    "web_fetch",
    "google_web_search",
)

# The Gemini CLI version the checkout-isolation properties below were verified
# on, by reading its source and running it against planted configuration.
# ``--skip-trust`` is safe there only because the CLI reads its settings
# before it parses the flag, so the checkout's ``.gemini/settings.json`` stays
# unloaded. A test fails when ``docker/agent-clis/package.json`` pins another
# version; re-verify before changing this constant.
GEMINI_CLI_VERIFIED_VERSION = "0.70.0"
_CLI_VERSION_TIMEOUT_S = 60

# Trusts the working directory for this session only. The settings, the
# environment checks and the refusals below keep the checkout's configuration
# out of the run; the environment variable, a trusted-folders file and
# switching folder trust off would each load the checkout's settings as well.
GEMINI_TRUST_FLAG = "--skip-trust"

# The CLI always loads files of this name as context, in addition to the
# configured ``context.fileName``; no setting removes it.
GEMINI_CLI_CONTEXT_FILE = "GEMINI.md"


def _strip_provider_prefix(specifier: str) -> str:
    slash = specifier.find("/")
    return specifier[slash + 1 :] if slash > 0 else specifier


def _gemini_home(ctx: AgentRunContext) -> Path:
    return Path(ctx.tmpdir) / ".gemini"


def _context_file_name() -> str:
    """Return a per-run ``context.fileName`` that names no file anywhere.

    The CLI loads every file of the configured name it finds, in the run's
    ``HOME`` and in the reviewed checkout, and expands ``@path`` imports inside
    them. mergeCraft writes no context file (the instructions go on stdin), and
    a random name cannot be planted in a repository, so the setting adds
    nothing to what the CLI loads. ``GEMINI.md`` stays loaded whatever is set;
    ``_checkout_refusal`` covers it.
    """
    return f"mergecraft-{secrets.token_hex(16)}.md"


def _escape_prompt_references(text: str) -> str:
    """Escape every ``@`` so the CLI expands no reference in the prompt.

    In headless mode the CLI reads ``@path`` (and agent and MCP resource
    names) in the prompt and inlines what they name, searching the workspace
    when a path does not exist. The prompt carries text from the pull
    request, so nothing in it may pull files into the context. The CLI skips
    an ``@`` with a backslash before it and passes the text on unchanged.
    """
    return text.replace("@", "\\@")


def _build_subagent_instructions(subagent_block: str | None = None) -> str:
    if subagent_block is not None:
        return subagent_block
    return "\n\n".join(
        [
            "Registered read-only subagents (spawn when needed):",
            f"## {REVIEWER_AGENT_NAME}",
            REVIEWER_SYSTEM_PROMPT,
            f"## {VERIFIER_AGENT_NAME}",
            VERIFIER_SYSTEM_PROMPT,
        ]
    )


def _build_instruction_text(ctx: AgentRunContext, *, subagent_block: str | None = None) -> str:
    instructions_parts: list[str] = []
    if ctx.instructions.system:
        instructions_parts.append(ctx.instructions.system)
    instructions_parts.append(_build_subagent_instructions(subagent_block))
    return "\n\n".join(instructions_parts)


def _build_gemini_prompt(
    ctx: AgentRunContext, prompt: str, *, subagent_block: str | None = None
) -> str:
    """Return the stdin prompt: instructions, roster and request, references escaped."""
    sections = [_build_instruction_text(ctx, subagent_block=subagent_block)]
    user = (prompt or ctx.instructions.user or "").strip()
    if user:
        sections.append(user)
    return _escape_prompt_references("\n\n".join(sections))


def write_mcp_config(ctx: AgentRunContext) -> str:
    """Write Gemini ``settings.json`` under the run temp dir and return its path.

    No context file is written: the CLI expands ``@path`` imports in context
    files, and the instructions carry text from the pull request.
    """
    gemini_home = _gemini_home(ctx)
    gemini_home.mkdir(parents=True, exist_ok=True)
    context_file_name = _context_file_name()

    server_config: dict[str, object] = {
        "httpUrl": ctx.mcp_server_url,
        "trust": True,
    }
    # D10 (OB4) — forward the dispatch-issued agent id as a header on every
    # MCP call so the server can attribute this agent's tool.call spans.
    from mergecraft.tracing.signals import current_agent_id

    agent_id = current_agent_id()
    headers: dict[str, str] = {**mcp_auth_headers(ctx)}
    if agent_id:
        headers["X-MergeCraft-Agent-Id"] = agent_id
    if headers:
        server_config["headers"] = headers
    # T9 / DC-D12 — the per-server exclusion list must carry the documented
    # Gemini CLI spelling (``mcp_<server>_<tool>``), not just the bare MCP name,
    # or the CLI never matches it. The bare name stays beside it so the
    # existing contents are unchanged; the formatted ref is what the subagent
    # actually has to be denied.
    excluded_tools: list[str] = []
    for name in ctx.subagent_denied_tools:
        bare = str(name)
        excluded_tools.append(bare)
        documented_ref = format_mcp_tool_ref("gemini", bare)
        if documented_ref != bare:
            excluded_tools.append(documented_ref)
    if excluded_tools:
        server_config["excludeTools"] = excluded_tools

    # The CLI runs in the reviewed checkout and reads project configuration
    # from it. These user settings switch off the parts the review never
    # needs; the checkout's own settings file is not loaded (see
    # ``GEMINI_TRUST_FLAG``), and what no setting reaches is refused before
    # the run (``_checkout_refusal``).
    settings = {
        "mcpServers": {
            MERGECRAFT_MCP_NAME: server_config,
        },
        # ``mcp.allowed`` is intersected across every settings scope, so no
        # other scope or extension can add a server to the run.
        "mcp": {
            "allowed": [MERGECRAFT_MCP_NAME],
        },
        "context": {
            "fileName": context_file_name,
            # Ignore files in the checkout would otherwise hide files from the
            # built-in read and search tools; every file stays readable.
            "fileFiltering": {
                "respectGitIgnore": False,
                "respectGeminiIgnore": False,
            },
        },
        # S7 / AR-D16 — Gemini's built-in tools. The per-MCP-server
        # ``excludeTools`` above only filters that server's MCP tools, so the
        # built-ins are named here: ``tools.exclude`` for the pinned CLI, the
        # top-level key for older ones.
        "tools": {
            "exclude": list(GEMINI_BUILTIN_DENIED_TOOLS),
        },
        "excludeTools": list(GEMINI_BUILTIN_DENIED_TOOLS),
        # Project ``.env`` files can set provider variables (an API base URL,
        # a system prompt file); the run's environment comes from mergeCraft.
        "advanced": {
            "ignoreLocalEnv": True,
        },
        # Skills are read from the checkout's skill directories; hooks run
        # commands. The review uses neither.
        "skills": {
            "enabled": False,
        },
        "hooksConfig": {
            "enabled": False,
        },
    }
    config_path = gemini_home / "settings.json"
    config_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    # write_mcp_config runs in the root orchestrator, before the privilege
    # drop wraps the actual gemini subprocess in setpriv — a plain mkdir()
    # here creates gemini_home owned by root regardless of its parent's
    # permissions, so the dropped-to agent user cannot write under it later
    # (same bug class as codex.py's $CODEX_HOME).
    from mergecraft.utils.privilege import prepare_workspace_for_agent

    prepare_workspace_for_agent(str(gemini_home))
    return str(config_path)


async def _install(_token: str | None = None) -> str:
    path = shutil.which("gemini")
    if path:
        return path
    local = Path(ctx_tmpdir_fallback()) / "node_modules" / ".bin" / "gemini"
    if local.exists():
        return str(local)
    msg = (
        "gemini CLI not found on PATH. Install @google/gemini-cli or ensure `gemini` is available."
    )
    raise FileNotFoundError(msg)


def ctx_tmpdir_fallback() -> str:
    return os.environ.get("MERGECRAFT_TEMP_DIR") or "/tmp"


def _normalize_gemini_api_key(env: dict[str, str]) -> None:
    if env.get(GEMINI_API_KEY_ENV, "").strip():
        return
    alt = env.get(GOOGLE_GENERATIVE_AI_API_KEY_ENV, "").strip()
    if alt:
        env[GEMINI_API_KEY_ENV] = alt


def _build_env(ctx: AgentRunContext) -> dict[str, str]:
    env = build_agent_env("gemini", {"HOME": str(Path(ctx.tmpdir))}, model=ctx.resolved_model)
    _normalize_gemini_api_key(env)
    return env


def _parse_gemini_payload(data: dict[str, Any]) -> tuple[str, AgentUsage | None]:
    output = str(data.get("result") or data.get("output") or data.get("response") or "")
    usage_raw = data.get("usage") or {}
    usage: AgentUsage | None = None
    if usage_raw or data.get("total_cost_usd") is not None:
        input_tokens = int(usage_raw.get("input_tokens") or usage_raw.get("inputTokens") or 0)
        output_tokens = int(usage_raw.get("output_tokens") or usage_raw.get("outputTokens") or 0)
        cache_read = int(
            usage_raw.get("cache_read_input_tokens") or usage_raw.get("cacheReadTokens") or 0
        )
        cache_write = int(
            usage_raw.get("cache_creation_input_tokens") or usage_raw.get("cacheWriteTokens") or 0
        )
        cost = data.get("total_cost_usd")
        usage = AgentUsage(
            agent="gemini",
            input_tokens=input_tokens + cache_read + cache_write,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read or None,
            cache_write_tokens=cache_write or None,
            cost_usd=float(cost) if cost is not None else None,
        )
        log_token_table(
            input_tokens=input_tokens,
            cache_read=cache_read,
            cache_write=cache_write,
            output=output_tokens,
            cost_usd=usage.cost_usd,
        )
    return output, usage


def _stat_count(stats: dict[str, Any], key: str) -> int | None:
    """Return one ``stats`` token count, or ``None`` when the field is unusable.

    Only a non-negative integer (or an integral float) counts. A boolean, a
    string, a negative or fractional number, or any other value is ignored:
    that field alone, so one bad field never costs the run its other counts.
    """
    value = stats.get(key)
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float) and value.is_integer() and value >= 0:
        return int(value)
    return None


def _usage_from_result_stats(stats: object) -> dict[str, Any] | None:
    """Return a ``usage`` mapping for a ``stream-json`` ``result`` event's ``stats``.

    The CLI reports a turn's tokens as ``stats`` (``total_tokens``,
    ``input_tokens``, ``output_tokens``, ``cached``), not as ``usage``.
    ``input_tokens`` already counts the cached tokens, so ``cached`` is passed
    in the OpenAI-style details form that the accumulator treats as part of the
    input total. ``output_tokens`` leaves out the tokens the model spent
    thinking: when ``total_tokens - input_tokens`` exceeds it, the difference
    is spent output too. The output count then includes it, as Codex and
    Claude Code report reasoning inside their output, and the remainder is
    passed as ``output_tokens_details.reasoning_tokens`` for the span only.

    The stats carry no separate thinking count (``models`` repeats the same
    fields per model), so the remainder is charged at the output rate and
    labelled reasoning. If the CLI folds other tokens into the total (tool-use
    prompt tokens, say), they are in the remainder too: it is an upper bound
    for thinking, and the charge errs high, never low.
    """
    if not isinstance(stats, dict):
        return None
    input_tokens = _stat_count(stats, "input_tokens")
    output_tokens = _stat_count(stats, "output_tokens")
    total_tokens = _stat_count(stats, "total_tokens")
    cached = _stat_count(stats, "cached")
    if input_tokens is None and output_tokens is None and not cached:
        return None
    usage: dict[str, Any] = {"input_tokens": input_tokens or 0}
    spent_output = output_tokens or 0
    if total_tokens is not None and input_tokens is not None:
        produced = total_tokens - input_tokens
        if produced > spent_output:
            usage["output_tokens_details"] = {"reasoning_tokens": produced - spent_output}
            spent_output = produced
    usage["output_tokens"] = spent_output
    if cached:
        usage["input_tokens_details"] = {"cached_tokens": cached}
    return usage


def _reasoning_tokens(usage: dict[str, Any] | None) -> int | None:
    details = usage.get("output_tokens_details") if usage is not None else None
    tokens = details.get("reasoning_tokens") if isinstance(details, dict) else None
    return tokens if isinstance(tokens, int) else None


def _result_error_message(event: dict[str, Any]) -> str | None:
    """Return the message of a ``result`` event whose ``status`` is ``error``."""
    if event.get("status") != "error":
        return None
    error = event.get("error")
    message = error.get("message") if isinstance(error, dict) else None
    if isinstance(message, str) and message.strip():
        return message
    return "error result"


# Appended by ``gemini -p`` to the prompt it reads from stdin.
GEMINI_STDIN_PROMPT_TRAILER = "Follow the instructions above."


def _env_file_locations(workdir: Path, home: Path) -> list[Path]:
    """Return every ``.gemini/.env`` the CLI looks for, outside the run's own ``HOME``.

    The CLI walks from its working directory up to the filesystem root. Both
    the given path and its resolved form are walked.
    """
    try:
        home_key = home.resolve()
    except OSError:
        home_key = home
    seen: set[Path] = set()
    locations: list[Path] = []
    for start in (workdir, workdir.resolve()):
        for directory in (start, *start.parents):
            if directory in seen:
                continue
            seen.add(directory)
            try:
                same_as_home = directory.resolve() == home_key
            except OSError:
                same_as_home = False
            if not same_as_home:
                locations.append(directory / ".gemini" / ".env")
    return locations


def _same_directory(first: Path, second: Path) -> bool:
    try:
        return first.resolve() == second.resolve()
    except OSError:
        return False


def _checkout_refusal(ctx: AgentRunContext) -> str | None:
    """Return why the CLI must not run on this checkout, or ``None``.

    Once the working directory is trusted, the CLI loads two things from it
    that no setting turns off: any ``.gemini/.env`` on its path, into its
    environment, and every ``GEMINI.md`` it reaches, as instructions, with the
    files those import. A present environment file is refused whoever wrote
    it. So is a project settings file: a start-up slower than the CLI's
    settings cache reloads it as trusted, over mergeCraft's settings. A
    context file is refused when the pull request added or changed it, a link
    it is read through or a file it imports, or when the run cannot prove which
    files changed, because mergeCraft shows such instruction files only as
    evidence. A change under the working directory's ``.gemini/`` directory,
    where the CLI keeps its project configuration, is refused too. Paths are
    matched against the listing from the repository root, whichever directory
    the CLI runs in; a run that cannot map them, a run below the ``trusted``
    tier, and a run whose listing was never computed are all unprovable.
    """
    workdir = Path(cli_working_directory(ctx))
    home = Path(ctx.tmpdir)
    for location in _env_file_locations(workdir, home):
        if os.path.lexists(location):
            return (
                f"gemini run refused: {location} exists, and the Gemini CLI would load it "
                "into its environment; remove it or review with another agent"
            )
    # In the run's own HOME, ``.gemini/`` is mergeCraft's own, and the CLI
    # loads no project settings there.
    project_dir = None if _same_directory(workdir, home) else workdir / ".gemini"
    if project_dir is not None and os.path.lexists(project_dir / "settings.json"):
        return (
            "gemini run refused: the checkout carries a Gemini CLI project settings file "
            "(.gemini/settings.json), which the CLI can apply over mergeCraft's settings "
            "for the run; review it with another agent"
        )
    listing = _gemini_evidence_listing(ctx)
    if not listing:
        return None
    from mergecraft.context.instruction_discovery import git_root_of

    root = git_root_of(workdir)
    if not _listing_maps_onto(root, workdir):
        listing = "*"
    scan_root = root if root is not None else workdir
    if listing == "*":
        if project_dir is not None and os.path.lexists(project_dir):
            return (
                "gemini run refused: the run cannot prove which files the pull request "
                "changed, and the checkout carries Gemini CLI project configuration (.gemini/)"
            )
    elif project_dir is not None and _listing_touches(listing, scan_root, project_dir):
        return (
            "gemini run refused: the pull request changes Gemini CLI project "
            "configuration (.gemini/); review it with another agent"
        )
    return _context_file_refusal(scan_root, listing)


def _gemini_evidence_listing(ctx: AgentRunContext) -> Collection[str] | str:
    """Return the repository-relative paths this run must treat as evidence, or ``"*"``.

    Only the operator's own trusted workspace, or a run whose pull-request
    listing was computed, can list nothing. A run below the ``trusted`` tier,
    or one whose listing was never computed (``None``), is ``"*"``.
    """
    state = ctx.tool_state
    if state.trust_tier != "trusted":
        return "*"
    listing = state.pr_untrusted_instruction_paths
    if listing is None:
        return "*"
    return listing


def _listing_maps_onto(root: Path | None, workdir: Path) -> bool:
    """Whether repository-relative paths can be mapped onto this run with certainty."""
    from mergecraft.context.instruction_discovery import _is_repository_root

    if root is None or not _is_repository_root(root):
        return False
    try:
        workdir.resolve().relative_to(root)
    except (OSError, ValueError):
        return False
    return True


def _listing_touches(listing: Collection[str], root: Path, directory: Path) -> bool:
    """Whether a listed path is ``directory``, lies under it, or holds it."""
    try:
        target = directory.resolve().relative_to(root).as_posix()
    except (OSError, ValueError):
        return True
    for listed in listing:
        path = listed.strip("/")
        if path == target or path.startswith(target + "/") or target.startswith(path + "/"):
            return True
    return False


def _context_file_refusal(repo_root: Path, listing: Collection[str] | str) -> str | None:
    """Refuse when a ``GEMINI.md`` the CLI could load is evidence for this run.

    The CLI loads every ``GEMINI.md`` from its working directory up to the
    repository root and on access below it, with the files they import. The
    whole repository is scanned with repository-relative paths. This is the
    single place that decides on context files: refusing whenever the
    repository holds any ``GEMINI.md`` would replace the body with a walk for
    the name alone.
    """
    from mergecraft.context.instruction_discovery import (
        ContextScanUnprovable,
        untrusted_context_files,
    )

    try:
        changed = untrusted_context_files(repo_root, listing, (GEMINI_CLI_CONTEXT_FILE,))
    except ContextScanUnprovable as exc:
        return (
            f"gemini run refused: the repository's GEMINI.md files and their imports could "
            f"not be checked ({exc}); review it with another agent"
        )
    if not changed:
        return None
    shown = ", ".join(changed[:5]) + (", ..." if len(changed) > 5 else "")
    return (
        f"gemini run refused: the Gemini CLI would load {shown} as instructions, and "
        "this pull request added or changed it or a file it imports (or the run cannot "
        "prove it did not); mergeCraft shows such files only as evidence. Review it "
        "with another agent"
    )


@functools.lru_cache(maxsize=8)
def _cli_version(cli: str) -> str | None:
    """Return what ``<cli> --version`` prints, once per CLI path and process.

    It runs in an empty directory with an empty ``HOME``, so no settings or
    project files take part. ``None`` when it cannot be read.
    """
    with tempfile.TemporaryDirectory(prefix="mergecraft-gemini-version-") as scratch:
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
    lines = [line.strip() for line in completed.stdout.splitlines() if line.strip()]
    if completed.returncode != 0 or not lines:
        return None
    return lines[-1]


def _version_refusal(cli: str) -> str | None:
    """Refuse a CLI other than the one the checkout isolation was verified on."""
    version = _cli_version(cli)
    if version == GEMINI_CLI_VERIFIED_VERSION:
        return None
    found = f"reports {version!r}" if version else "did not report a version"
    return (
        f"gemini run refused: the Gemini CLI at {cli} {found}; mergeCraft runs only "
        f"Gemini CLI {GEMINI_CLI_VERIFIED_VERSION}, the version its isolation of the "
        "reviewed checkout was verified on"
    )


def _refused_result(reason: str) -> AgentResult:
    logger.warning("{}", reason)
    return AgentResult(success=False, error=reason, metadata={"retryable": False})


def _run_gemini_once(
    *,
    cli: str,
    prompt: str,
    ctx: AgentRunContext,
    mcp_config: str,
    continue_session: bool = False,
    subagent_block: str | None = None,
) -> AgentResult:
    del mcp_config  # MCP lives in $HOME/.gemini/settings.json from write_mcp_config()
    refusal = _checkout_refusal(ctx)
    if refusal is not None:
        return with_prompt(_refused_result(refusal), prompt)
    model = None
    if ctx.resolved_model:
        model = _strip_provider_prefix(ctx.resolved_model)

    user_prompt = _build_gemini_prompt(ctx, prompt, subagent_block=subagent_block)
    # #1329 — the prompt goes on stdin; ``-p`` (headless mode) only carries a
    # short trailer, which the CLI appends to the stdin input. One argv string
    # past 128 KiB cannot be passed to ``execve`` at all.
    cmd = [
        cli,
        "-p",
        GEMINI_STDIN_PROMPT_TRAILER,
        "--output-format",
        "stream-json",
        GEMINI_TRUST_FLAG,
    ]
    if model:
        cmd.extend(["-m", model])
    if continue_session:
        cmd.extend(["--resume", "latest"])
    if os.environ.get("CI") == "true":
        cmd.append("-y")

    logger.info("invoking gemini CLI (model={})", model or "default")

    # W6 migration: switch to ``subprocess.Popen`` and consume the
    # ``stream-json`` output through ``consume_stream`` so per-event
    # ``tool.call`` / ``llm.call`` spans are emitted via the W4 tracer.
    return _run_gemini_streaming(
        cmd=cmd,
        ctx=ctx,
        model=model,
        prompt=user_prompt,
        stdin_text=user_prompt,
    )


def _run_gemini_streaming(
    *,
    cmd: list[str],
    ctx: AgentRunContext,
    model: str | None,
    prompt: str | None = None,
    stdin_text: str | None = None,
) -> AgentResult:
    """Streaming read loop for ``gemini --output-format stream-json`` (W6)."""
    from mergecraft.agents._stream_consumer import (
        StreamSpanAccumulator,
    )
    from mergecraft.tracing import resolve_driver_tracer

    accumulator = StreamSpanAccumulator(agent_name="gemini")
    tracer: Tracer | None = None
    try:
        tracer = resolve_driver_tracer()
    except Exception as exc:
        logger.debug("gemini stream tracer resolution failed: {}", exc)

    # OB3 — see codex: the trust tier is ``derive_trust_tier()``'s output
    # from the tool state, never an env fallback (D7).
    capture_policy = (
        resolve_capture_policy(ctx.tool_state.trust_tier) if tracer is not None else None
    )
    handler, close_all_open_spans = _gemini_stream_event_handler(
        tracer=tracer,
        model_id=model or "default",
        capture_policy=capture_policy,
        input_prompt=prompt,
    )

    def classify(returncode: int, stderr_text: str) -> AgentResult:
        if stderr_text.strip():
            for line in stderr_text.strip().splitlines()[-20:]:
                logger.debug("[gemini] {}", line)

        output = accumulator.final_output
        usage = accumulator.to_usage()

        # Gemini reports a failed turn on stdout (a ``result`` with ``status:
        # "error"``, or an ``error`` event of severity ``error``), so the
        # exit code alone is not the verdict: a recorded stream error fails the
        # attempt at any exit code, and its message is what decides the retry.
        stream_error = accumulator.stream_error
        if stream_error:
            retryable = is_retryable_cli_failure(
                returncode=returncode,
                stderr=f"{stream_error}\n{stderr_text}",
            )
            return with_prompt(
                AgentResult(
                    success=False,
                    output=output or None,
                    error=f"gemini reported an error: {stream_error}",
                    usage=usage,
                    metadata=provider_error_metadata(returncode=returncode, retryable=retryable),
                ),
                prompt,
            )

        if returncode != 0:
            retryable = is_retryable_cli_failure(returncode=returncode, stderr=stderr_text)
            return with_prompt(
                AgentResult(
                    success=False,
                    output=output or None,
                    error=stderr_tail_for_error(stderr_text) or f"gemini exited {returncode}",
                    usage=usage,
                    metadata={"retryable": True} if retryable else {},
                ),
                prompt,
            )
        return with_prompt(AgentResult(success=True, output=output or None, usage=usage), prompt)

    return run_cli_attempt(
        CliHarnessSpec(
            label="gemini",
            command=cmd,
            env=_build_env(ctx),
            accumulator=accumulator,
            handler=handler,
            classify=classify,
            close_spans=close_all_open_spans,
            stdin_text=stdin_text,
            prompt=prompt,
        ),
        ctx,
    )


def _gemini_stream_event_handler(
    *,
    tracer: Tracer | None,
    model_id: str,
    capture_policy: ContentCapture | None = None,
    input_prompt: str | None = None,
) -> tuple[
    Callable[[StreamSpanAccumulator, dict[str, Any]], None],
    Callable[[], None],
]:
    """Build a ``consume_stream`` handler for gemini ``stream-json`` events (W6).

    Gemini emits a sequence of NDJSON events with a ``type`` field:
    ``init``, ``message`` (with optional ``role``), ``tool_use``,
    ``tool_result``, ``error``, ``result``. Each event drives a span
    emission through ``consume_stream``; the resulting ``AgentUsage``
    matches the legacy last-line parser.
    """
    # W5 / H1 / M2 — one ``ProviderLLMPair`` per attempt, not two
    # independent dicts keyed by the same id. Opening the provider span and
    # the LLM span is atomic: they share a ``parent_span_id`` and both
    # enter before the first event. The close path is symmetric: the inner
    # ``llm.call`` span closes first (LIFO), then the outer
    # ``provider.call`` span.
    open_tool_spans: dict[str, dict[str, Any]] = {}
    open_pairs: dict[str, ProviderLLMPair | None] = {}
    open_pair_bookkeeping: dict[str, dict[str, Any]] = {}
    # The chunks of the assistant message being streamed (``"delta": true``).
    # Any event other than an assistant delta ends the message: a message that
    # is not a delta (even an empty one), a user message, a tool call, a
    # ``result`` and an ``error`` of any severity. No recorded stream shows a
    # warning inside a streamed message, so a warning ends it too: two
    # messages are never joined.
    assistant_chunks: list[str] = []

    def handler(
        accumulator: StreamSpanAccumulator,
        event: dict[str, Any],
    ) -> None:
        event_type = str(event.get("type") or "")

        # Legacy single-blob shape — a final result JSON with no ``type``
        # field. The pre-streaming parser used ``_parse_gemini_payload`` to
        # extract ``result`` / ``output`` / ``response`` and ``usage``;
        # replay that shape here so the equivalence contract holds for
        # older Gemini CLI builds or test fixtures.
        if not event_type:
            output, usage = _parse_gemini_payload(event)
            if output:
                accumulator.set_output(output)
            if usage is not None:
                accumulator.replace_usage(
                    {
                        "input_tokens": usage.input_tokens,
                        "output_tokens": usage.output_tokens,
                        "total_cost_usd": usage.cost_usd,
                    }
                )
            return

        if event_type == "init":
            if tracer is not None:
                # T2 / D10 — ``provider.call`` is a real span kind, not an
                # attr. Opens on ``init`` and closes on the terminal
                # ``result`` / ``error`` event; the ``llm.call`` span
                # becomes its child so Logfire groups every Gemini
                # chat-completions request under one row. W5 / H1 — open
                # via the shared pair helper so the provider + llm attrs
                # + ``__enter__`` are applied atomically; the resulting
                # ``ProviderLLMPair`` is the single state unit per attempt.
                pair = _open_provider_llm_pair(
                    tracer,
                    model_id=model_id,
                    family="chat_completions",
                    provider_id="google_gemini",
                )
                if pair is not None:
                    # W6 / L3 — ``_open_provider_llm_pair`` already stamps
                    # ``model.id`` on the parent ``provider.call`` span (the
                    # canonical home per the helper docstring). The llm span
                    # inherits the value through the OTel/mergeCraft parent
                    # chain; do not re-stamp here.
                    pair.llm.set_attribute("model.event", "init")
                    pair.llm.set_attribute("gen_ai.system", "google")
                    pair.llm.set_attribute("gen_ai.operation.name", "chat")
                    pair.llm.set_attribute("gen_ai.request.model", model_id)
                    pair.llm.set_attribute("gen_ai.response.model", model_id)
                    if capture_policy is not None and input_prompt:
                        for attr_key, attr_value in input_messages_attrs(
                            [{"role": "user", "content": input_prompt}],
                            policy=capture_policy,
                        ).items():
                            pair.llm.set_attribute(attr_key, attr_value)
                open_pairs["default"] = pair
                open_pair_bookkeeping["default"] = {"tokens_in": 0, "tokens_out": 0}
            return

        if event_type == "message":
            content = event.get("content")
            role = event.get("role")
            if role != "assistant" or event.get("delta") is not True:
                assistant_chunks.clear()
            if role == "assistant" and isinstance(content, str) and content:
                assistant_chunks.append(content)
                text = "".join(assistant_chunks)
                accumulator.set_output(text)
                # O5 (OB3) — the assistant message text is the completion
                # payload; capture it on the open llm span under the content
                # policy. ``capture_policy=None`` keeps the pre-OB3 surface.
                if capture_policy is not None:
                    pair = open_pairs.get("default")
                    if pair is not None:
                        for attr_key, attr_value in output_messages_attrs(
                            [{"role": "assistant", "content": text}],
                            policy=capture_policy,
                        ).items():
                            pair.llm.set_attribute(attr_key, attr_value)
            return

        if event_type in {"tool_use", "tool_result", "result", "error"}:
            assistant_chunks.clear()

        if event_type == "tool_use":
            # The CLI names the call ``tool_id`` / ``tool_name`` and its
            # arguments ``parameters``; ``id`` / ``name`` / ``input`` are read
            # as a fallback for other emitters.
            tool_id = str(event.get("tool_id") or event.get("id") or "")
            tool_name = str(event.get("tool_name") or event.get("name") or "unknown")
            if not tool_id:
                return
            if tool_id in open_tool_spans:
                return
            if tracer is not None:
                span = tracer.start_span("tool.call")
                span.__enter__()
                span.set_attribute("tool.id", tool_id)
                span.set_attribute("tool.name", tool_name)
                span.set_attribute("tool.server", "gemini")
                span.set_attribute("gen_ai.operation.name", "execute_tool")
                span.set_attribute("gen_ai.tool.name", tool_name)
                span.set_attribute("gen_ai.tool.call.id", tool_id)
                tool_input = event.get("parameters")
                if tool_input is None:
                    tool_input = event.get("input")
                if tool_input is not None:
                    # T1 / D5 / W4 — request-side enrichment via the shared helper.
                    enrich_tool_request(span, arguments=tool_input)
                    span.set_attribute("tool.input", tool_input)
                    span.set_attribute("gen_ai.tool.input", redact_tool_payload(tool_input))
                open_tool_spans[tool_id] = {"span": span, "name": tool_name}
            return

        if event_type == "tool_result":
            tool_id = str(event.get("tool_id") or event.get("tool_use_id") or "")
            entry = open_tool_spans.pop(tool_id, None)
            if entry is None:
                return
            span_obj = entry.get("span")
            if span_obj is not None:
                tool_output = str(event.get("output") or "")
                # T1 / D5 / W4 — response-side enrichment via the shared helper.
                enrich_tool_response(span_obj, output=tool_output)
                span_obj.set_attribute("tool.output", tool_output)
                span_obj.set_attribute("gen_ai.tool.output", redact_tool_payload(tool_output))
                # A failed call (``status: "error"``) is a failed span. It is
                # the tool's failure, not the turn's: no stream error is set.
                if event.get("status") == "error":
                    span_obj.set_attribute("tool.exit_code", "error")
                    error = event.get("error")
                    error_type = error.get("type") if isinstance(error, dict) else None
                    if isinstance(error_type, str) and error_type:
                        span_obj.set_attribute("tool.error_class", error_type)
                    span_obj.set_status("error", "tool result reported failure")
                # W4 / M6 — ``Span.close`` owns end-time + active-context reset.
                span_obj.close()
                # T1 / D5 — known-verb tools also emit a verb-specific
                # child span (tool.browse for ``browser``, etc.) for
                # finer-grained Logfire grouping. Fire-and-forget; no new
                # bookkeeping state.
                emit_verb_subevent(
                    tracer,
                    parent_span_id=span_obj.span_id,
                    tool_name=entry.get("name", "unknown"),
                    attrs=dict(span_obj._attrs),
                )
            return

        if event_type == "result":
            reported_usage = event.get("usage")
            result_usage = (
                reported_usage
                if isinstance(reported_usage, dict)
                else _usage_from_result_stats(event.get("stats"))
            )
            # A failed turn ends with ``status: "error"`` and an ``error``
            # object on this event (an invalid key, for one), whatever the
            # exit code; it is the attempt's stream error.
            result_error = _result_error_message(event)
            if result_error is not None:
                accumulator.set_stream_error(result_error)
            if result_usage is not None:
                accumulator.replace_usage(result_usage)
                from mergecraft.agents.stream_bookkeeping import sync_open_pair_bookkeeping

                sync_open_pair_bookkeeping(
                    open_pair_bookkeeping,
                    result_usage,
                    active_key="default",
                )
            response = event.get("response")
            if isinstance(response, str) and response:
                accumulator.set_output(response)
            # W5 / H1 / M2 — one ``ProviderLLMPair`` per attempt owns the
            # close discipline. Stamp cost + usage attrs on the inner llm
            # span before closing so the per-message totals land on the row.
            reasoning_tokens = _reasoning_tokens(result_usage)
            for key in list(open_pairs.keys()):
                pair = open_pairs[key]
                bookkeeping = open_pair_bookkeeping.get(key, {})
                if pair is not None:
                    pair.llm.set_attribute("cost.tokens_in", bookkeeping.get("tokens_in", 0))
                    pair.llm.set_attribute("cost.tokens_out", bookkeeping.get("tokens_out", 0))
                    pair.llm.set_attribute(
                        "gen_ai.usage.input_tokens", bookkeeping.get("tokens_in", 0)
                    )
                    pair.llm.set_attribute(
                        "gen_ai.usage.output_tokens", bookkeeping.get("tokens_out", 0)
                    )
                    # Informational, as for Codex: already inside the output
                    # count above, never added to a total.
                    if reasoning_tokens is not None:
                        pair.llm.set_attribute(
                            "mergecraft.usage.reasoning_tokens", reasoning_tokens
                        )
            for key in list(open_pairs.keys()):
                _close_provider_llm_pair(open_pairs.pop(key))
            open_pair_bookkeeping.clear()
            return

        if event_type == "error":
            # surface the error message into the accumulator's output so
            # callers see the failure context, then close any open spans
            err = event.get("message")
            if isinstance(err, str):
                accumulator.set_output(err)
            # A diagnostic whose severity is anything but ``error`` is not a
            # failed turn; only a real error event records the stream error
            # that ``classify`` turns into a failed attempt.
            severity = event.get("severity")
            if (severity is None or severity == "error") and isinstance(err, str):
                accumulator.set_stream_error(err)
            for entry in list(open_tool_spans.values()):
                span_obj = entry.get("span")
                if span_obj is not None:
                    span_obj.close()
            open_tool_spans.clear()
            # W5 / H1 / M2 — one ``ProviderLLMPair`` per attempt; close
            # via the shared helper to preserve the LIFO discipline.
            for key in list(open_pairs.keys()):
                _close_provider_llm_pair(open_pairs.pop(key))
            open_pair_bookkeeping.clear()
            return

    def close_all() -> None:
        for entry in list(open_tool_spans.values()):
            span_obj = entry.get("span")
            if span_obj is not None:
                span_obj.ts_end_ns = time.time_ns()
                span_obj.__exit__(None, None, None)
        open_tool_spans.clear()
        # W5 / H1 / M2 — one ``ProviderLLMPair`` per attempt; the inner
        # ``_close_provider_llm_pair`` enforces the LIFO close discipline.
        for key in list(reversed(list(open_pairs.keys()))):
            _close_provider_llm_pair(open_pairs.pop(key))
        open_pair_bookkeeping.clear()

    return handler, close_all


async def _run(ctx: AgentRunContext) -> AgentResult:
    from mergecraft.agents.harness_render import merge_manifest_metadata, render_for_run

    try:
        cli = await _install(None)
    except FileNotFoundError as err:
        return AgentResult(success=False, error=str(err))

    refusal = _version_refusal(cli) or _checkout_refusal(ctx)
    if refusal is not None:
        return _refused_result(refusal)

    render_result = render_for_run(ctx, "gemini")
    subagent_block = render_result.payload if isinstance(render_result.payload, str) else None
    write_mcp_config(ctx)
    # Blocking Popen/wait/stream consume runs in a worker thread so
    # ``asyncio.wait_for`` in ``main`` can preempt the coroutine (W9.2).
    initial = await asyncio.to_thread(
        _run_gemini_once,
        cli=cli,
        prompt=ctx.instructions.user,
        ctx=ctx,
        mcp_config="",
        subagent_block=subagent_block,
    )

    async def resume(prompt: str) -> AgentResult:
        return await asyncio.to_thread(
            _run_gemini_once,
            cli=cli,
            prompt=prompt,
            ctx=ctx,
            mcp_config="",
            continue_session=True,
            subagent_block=subagent_block,
        )

    result = await run_post_run_retry_loop(ctx, initial=initial, resume=resume)
    finalized = await finalize_agent_result(ctx, result)
    return merge_manifest_metadata(finalized, render_result)


gemini = agent(name="gemini", install=_install, run=_run, build_env=_build_env, integrity_gate=True)
