"""Agent protocol and shared helpers (ported from agents/shared.ts)."""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import threading
from collections import deque
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Literal, NamedTuple, Protocol
from uuid import uuid4

from loguru import logger

from mergecraft.agents.activity_watchdog import DEFAULT_IDLE_TIMEOUT_S
from mergecraft.errors import ConfigurationError
from mergecraft.mcp.endpoints import mcp_role_url as _mcp_role_url
from mergecraft.utils.git_setup import ASKPASS_CREDENTIALS_DIRNAME
from mergecraft.utils.run_bounds import StreamCharges

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable, Sequence

    from mergecraft.mcp.tool_state import ToolState
    from mergecraft.security.review_integrity import TreeBaseline
    from mergecraft.types import AgentId

# AR-D3 — the concurrent stderr drain keeps at most this many lines (tail-kept,
# oldest dropped). 2,000 is well above the 20-line diagnostic tail the drivers
# log and what ``is_retryable_cli_failure`` scans, while bounding memory on a
# child that floods stderr.
STDERR_DRAIN_MAX_LINES = 2000
# Bounded wait for the drain reader after the child (or its group) is gone. The
# pipe reaches EOF promptly once the process exits; a grandchild holding it open
# must not stall the driver, so the join is always bounded.
STDERR_DRAIN_JOIN_TIMEOUT_S = 5.0
MAX_POST_RUN_RETRIES = 3


class AgentProcessScope:
    """The CLI processes one ``Agent.run`` spawned, so they can be killed with it.

    Drivers run the blocking CLI loop in ``asyncio.to_thread``. Cancelling the
    coroutine (a roster or file-group ``wait_for`` timeout, an outer cancel)
    does not stop that worker thread or its child, so without this the child
    keeps running, spending tokens and calling the run's MCP server after the
    dispatcher has recorded it as timed out.

    :func:`spawn_agent_cli` adds every child to the scope bound in the current
    context (``asyncio.to_thread`` copies the context into the worker), and
    :meth:`AgentImpl.run` closes the scope when the run returns, raises or is
    cancelled. Closing kills the group of every child still alive and refuses
    any later spawn in the scope, so a worker thread that outlives the cancel
    cannot start a resume turn.
    """

    __slots__ = ("_closed", "_lock", "_processes")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._processes: list[subprocess.Popen[str]] = []
        self._closed = False

    @property
    def closed(self) -> bool:
        """Return whether the scope was closed (its owner run finished)."""
        return self._closed

    def add(self, process: subprocess.Popen[str]) -> bool:
        """Track ``process``; return ``False`` (caller must kill it) once closed."""
        with self._lock:
            if self._closed:
                return False
            self._processes.append(process)
            return True

    def live_pids(self) -> list[int]:
        """Return the pids of tracked children that have not exited."""
        with self._lock:
            processes = list(self._processes)
        pids: list[int] = []
        for process in processes:
            pid = getattr(process, "pid", None)
            if isinstance(pid, int) and process.poll() is None:
                pids.append(pid)
        return pids

    def close(self) -> None:
        """Refuse new spawns and kill the process group of every live child.

        Only children that have not exited are signalled: a reaped leader's pid
        may already belong to an unrelated process.
        """
        from mergecraft.utils.process_group import kill_process_groups

        with self._lock:
            self._closed = True
        pids = self.live_pids()
        if not pids:
            return
        logger.warning("killing {} agent process group(s) left by a finished run", len(pids))
        kill_process_groups(set(pids))


_PROCESS_SCOPE: ContextVar[AgentProcessScope | None] = ContextVar(
    "mergecraft_agent_process_scope", default=None
)


def current_agent_process_scope() -> AgentProcessScope | None:
    """Return the process scope bound to the current run, if any."""
    return _PROCESS_SCOPE.get()


def spawn_agent_cli(
    cmd: list[str],
    *,
    env: dict[str, str],
    cwd: str | None = None,
    stdin_text: str | None = None,
    errors: str | None = None,
) -> subprocess.Popen[str]:
    """Wrap argv with privilege drop and open a session-leader agent process.

    ``stdin_text``, when given, is written to the child's stdin from a daemon
    thread and stdin is then closed. Drivers send the prompt this way rather
    than as one argv string, which ``execve`` rejects (``E2BIG``) past the
    128 KiB per-argument limit on Linux (#1329).

    ``errors`` selects the text decoder policy when a backend emits arbitrary
    diagnostic bytes; ``None`` preserves Python's default strict decoding.

    Shared by Claude/Codex/Gemini/OpenCode so wrap + pipes + ``start_new_session``
    stay one place (W9 / Final CQ). Callers own streaming and
    :func:`wait_or_kill_process_group`.

    Wraps argv with :func:`wrap_agent_command` *before* patching ``env`` with
    :func:`agent_subprocess_env` — both resolve the same agent user
    independently and fail closed the same way, but ordering them this way
    means a fail-closed ``setpriv``/user error surfaces at the argv wrap
    (matching every existing test's expectations) rather than only after the
    env has already been rebuilt.

    O2 (OB1) — after the privilege-drop env patch, the bound review identity
    (``MERGECRAFT_REVIEW_ID`` + ``MERGECRAFT_REVIEW_CORRELATION_KEY``) is
    exported into the child via ``setdefault``, so the subprocess joins the
    parent's review while a driver-pinned value always wins. This is the
    single choke point shared by all five drivers, and the injection is
    deliberately last so a fail-closed setpriv error can never be masked by
    a review-env failure.

    D10 (OB4) — the dispatch-issued agent identity (``MERGECRAFT_AGENT_ID``,
    from the bound ``agent_run_span``) rides the same setdefault handoff so
    the harness subprocess's MCP calls can be attributed to their agent.

    The child joins the current :class:`AgentProcessScope`, so it is killed
    when its owning ``Agent.run`` is cancelled. A spawn in a scope that is
    already closed (the run was cancelled while this worker thread was still
    going) kills the child at once and raises ``RuntimeError``.
    """
    scope = _PROCESS_SCOPE.get()
    if scope is not None and scope.closed:
        msg = "agent run was cancelled; refusing to spawn another agent CLI"
        raise RuntimeError(msg)
    from mergecraft.tracing.review_context import review_env_for_subprocess
    from mergecraft.tracing.signals import AGENT_ID_ENV_VAR, current_agent_id
    from mergecraft.utils.privilege import agent_subprocess_env, wrap_agent_command

    wrapped_cmd = wrap_agent_command(cmd)
    resolved_env = agent_subprocess_env(env)
    try:
        for key, value in review_env_for_subprocess().items():
            resolved_env.setdefault(key, value)
        agent_id = current_agent_id()
        if agent_id:
            resolved_env.setdefault(AGENT_ID_ENV_VAR, agent_id)
    except Exception as exc:
        # Tracing must never fail a review (convention 3) — a review-env
        # failure degrades to an uncorrelated child, never a failed spawn.
        logger.warning("review env export for agent subprocess failed: {}", exc)

    process = subprocess.Popen(
        wrapped_cmd,
        cwd=cwd if cwd is not None else os.getcwd(),
        env=resolved_env,
        stdin=subprocess.PIPE if stdin_text is not None else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors=errors,
        bufsize=1,
        start_new_session=True,
    )
    stdin_stream = getattr(process, "stdin", None)
    if stdin_text is not None and stdin_stream is not None:
        _start_stdin_feed(stdin_stream, stdin_text)
    if scope is not None and not scope.add(process):
        from mergecraft.utils.process_group import kill_process_group

        kill_process_group(process.pid)
        msg = "agent run was cancelled; refusing to spawn another agent CLI"
        raise RuntimeError(msg)
    return process


def _start_stdin_feed(stream: Any, text: str) -> threading.Thread:
    """Write ``text`` to a child's stdin on a daemon thread, then close it.

    A thread, not an inline write: a prompt larger than the pipe buffer blocks
    the writer until the child reads it, and the child may first fill stdout,
    which only the driver's read loop drains.
    """

    def _feed() -> None:
        try:
            stream.write(text)
        except (BrokenPipeError, OSError, ValueError) as exc:
            # The child exited (or was killed) before reading all of it; its
            # exit status and stderr carry the real failure.
            logger.debug("agent stdin feed stopped early: {}", exc)
        finally:
            try:
                stream.close()
            except (BrokenPipeError, OSError, ValueError):
                pass

    thread = threading.Thread(target=_feed, name="agent-stdin-feed", daemon=True)
    thread.start()
    return thread


@dataclass(slots=True)
class StderrDrain:
    """Handle for a concurrent, bounded stderr reader (AR-D2 / AR-D3).

    Returned by :func:`start_stderr_drain`. :meth:`join` waits for the reader
    thread (optionally bounded); :meth:`text` returns the buffered tail — the
    oldest lines are dropped once ``max_lines`` is exceeded.
    """

    _thread: threading.Thread
    _lines: deque[str]
    _lock: threading.Lock

    def join(self, timeout: float | None = None) -> None:
        """Wait up to ``timeout`` seconds for the reader thread to finish."""
        self._thread.join(timeout)

    def text(self) -> str:
        """Return the drained stderr tail as one string (may be empty).

        The snapshot is taken under the buffer lock: :meth:`join` may return
        while the daemon reader is still appending (a grandchild can keep the
        pipe open), and iterating a ``deque`` concurrently with mutation
        raises ``RuntimeError: deque mutated during iteration``. The lock
        makes the timeout path return the tail instead of crashing.
        """
        with self._lock:
            return "".join(self._lines)


def start_stderr_drain(stream: Any, *, max_lines: int = STDERR_DRAIN_MAX_LINES) -> StderrDrain:
    """Drain a child's ``stderr`` on a daemon thread from spawn (AR-D2).

    P4: a driver that reads stdout to EOF before touching stderr deadlocks a
    child that fills the platform pipe buffer in ``write()``. The fix is to
    *read* stderr concurrently — a deadline is not a drain. Callers start this
    before ``consume_stream`` and collect :meth:`StderrDrain.text` after the
    wait; the pipes stay separate so the stdout stream-json parse is untouched.

    The buffer is bounded and tail-kept (AR-D3): at most ``max_lines`` lines
    survive, oldest dropped, so a flood cannot grow memory without limit. The
    reader tolerates a pipe closed mid-read (the thread ends, keeping what it
    read) and accepts both ``readline``-capable streams (real pipes,
    ``io.StringIO``) and ``read``-only fakes.
    """
    lines: deque[str] = deque(maxlen=max_lines)
    lock = threading.Lock()
    readline: Any = getattr(stream, "readline", None)
    read: Any = getattr(stream, "read", None)

    def _pump() -> None:
        try:
            if readline is not None:
                while True:
                    line = readline()
                    if not line:
                        break
                    with lock:
                        lines.append(str(line))
                return
            if read is not None:
                text = str(read() or "")
                with lock:
                    lines.extend(text.splitlines(keepends=True))
        except Exception as exc:
            # A pipe closed under us (or an exhausted fake) ends the drain; the
            # lines already read stay in the buffer. Never re-raised: the drain
            # must not outlive the process group as a crash.
            logger.debug("agent stderr drain stopped early: {}", exc)

    thread = threading.Thread(target=_pump, name="agent-stderr-drain", daemon=True)
    thread.start()
    return StderrDrain(_thread=thread, _lines=lines, _lock=lock)


STDERR_ERROR_TAIL_LINES: Final[int] = 20
"""Lines of child stderr a failed attempt's ``AgentResult.error`` carries."""


def stderr_tail_for_error(text: str, *, lines: int = STDERR_ERROR_TAIL_LINES) -> str:
    """Return the redacted last ``lines`` non-blank lines of a child's stderr.

    The one shape every driver puts into ``AgentResult.error`` (#1328): the run
    record and check summary carry that text, and stderr can echo the
    credential that failed, so the kept lines are redacted. The cut is by whole
    lines, so it never splits a credential, and only the kept tail is
    redacted: a flooding child must not make the failure path slow.
    """
    from mergecraft.analyzers.redact import redact_secrets

    kept = [line for line in (text or "").splitlines() if line.strip()][-lines:]
    return redact_secrets("\n".join(kept))


@dataclass(slots=True)
class SummaryStale:
    file_path: str


@dataclass(slots=True)
class PostRunIssues:
    summary_stale: SummaryStale | None = None
    unsubmitted_review: str | None = None  # "Review" | "IncrementalReview"
    retryable: bool = True


def has_post_run_issues(issues: PostRunIssues) -> bool:
    return issues.summary_stale is not None or issues.unsubmitted_review is not None


@dataclass(slots=True)
class AgentUsage:
    agent: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    cost_usd: float | None = None
    cost_note: str | None = None


INFRA_REASON_KEY: Final[str] = "infra_reason"
UNUSABLE_WINNER_KEY: Final[str] = "unusable_winner"
"""Metadata key naming the fallback reason an attempt was unusable at the chain tail."""
"""``AgentResult.metadata`` key a driver sets when a failure is the reviewer's
infrastructure rather than the review (an expired credential, say). The run
classifies such a failure as ``RunOutcome.infra_error`` instead of ``failed``."""

FAILOVER_ELIGIBLE_KEY: Final[str] = "failover_eligible"
"""``AgentResult.metadata`` key a driver sets (``True``) when a failure means
*move to the next vendor*, as distinct from ``retryable`` (*re-issue the call
against the same login*). An expired subscription login is the case it exists
for (#1009): no retry of that login can succeed, but the next vendor's
credential is independent of it, so the cascade must still fail over."""


ProviderErrorKind = Literal["auth", "rate_limit", "quota", "server", "other"]

#: One table for every CLI's provider-error prose. Order is precedence: a
#: message carrying both a rate-limit status and a quota word is a rate limit
#: (``429 RESOURCE_EXHAUSTED: quota exceeded``), and auth wording wins over a
#: generic server phrase. Patterns are plain prose or status-like context, never
#: a bare number, so an issue number or a line number is not a provider error.
_PROVIDER_ERROR_PATTERNS: Final[dict[ProviderErrorKind, tuple[re.Pattern[str], ...]]] = {
    "auth": (
        re.compile(
            r"invalid api key|api key (?:is )?not valid|missing api key|invalid x-api-key"
            r"|authentication[_ ]failed|authentication_failed|unauthenticated|unauthorized"
            r"|not authorized|expired (?:login|credential|token)|credential expired"
        ),
    ),
    "rate_limit": (
        re.compile(
            r"rate[ _-]?limit|too many requests|resource[_ ]exhausted|overloaded"
            r"|over capacity|slow down"
            r"|(?:http(?:/\d(?:\.\d)?)?|status(?:[ _-]?code)?|api[ _-]?error|error(?:[ _-]?code)?)"
            r"\s*[:=]?\s*\(?429\b"
        ),
    ),
    "quota": (
        re.compile(
            r"quota|usage limit|insufficient_quota|credit balance|credits? exhausted"
            r"|exceeded your (?:current )?(?:quota|usage)"
            r"|\b(?:credits?|balance|billing)\b"
        ),
    ),
    "server": (
        re.compile(
            r"internal server error|service unavailable|bad gateway|gateway timeout"
            r"|server error|connection error|connection reset|connection refused"
            r"|econnreset|econnrefused|etimedout|stream disconnected"
            r"|(?:http(?:/\d(?:\.\d)?)?|status(?:[ _-]?code)?|api[ _-]?error|error(?:[ _-]?code)?)"
            r"\s*[:=]?\s*\(?5\d\d\b"
        ),
    ),
    "other": (),
}

#: Context that marks a provider refusal as an HTTP 404 (plain prose or a
#: structured payload's ``statusCode``). Used only with the legacy billing
#: class, so a billing 404 keeps its retryable failover decision.
_HTTP_404_CONTEXT: Final[re.Pattern[str]] = re.compile(
    r"\bhttp(?:/\d(?:\.\d)?)?(?:[ =:]+)404\b"
    r"|\bstatus(?:[ _-]?code)?\"?\s*[:=]\s*\(?404\b"
    r"|\bstatus(?:[ _-]?code)?\s+404\b"
    r"|\b404\s+not found\b",
    re.IGNORECASE,
)


def classify_provider_error_kind(
    message: str, *, status_code: int | None = None, returncode: int | None = None
) -> ProviderErrorKind:
    """Map one provider error message, optional HTTP status and exit code to its kind (D2).

    Without ``status_code``, the ``statusCode`` of a JSON error in ``message`` is used:
    the prose patterns below do not read a quoted JSON key.
    """
    from mergecraft.utils.json_load import try_load_json_object
    from mergecraft.utils.provider_failure import (
        ProviderFailureClass,
        classify_provider_failure,
        structured_status_code,
    )

    if status_code is None:
        status_code = structured_status_code(try_load_json_object(message))
    if status_code == 401:
        return "auth"
    if status_code == 429 or returncode in {429, 498}:
        return "rate_limit"
    if status_code == 404:
        # OpenCode passes the structured error's status separately and a plain
        # unwrapped message. A non-unknown-model 404 stays retryable (#466).
        return "other" if "does not exist" in message.casefold() else "server"
    if status_code is not None and 500 <= status_code <= 599:
        return "server"
    # #466 — a parsed, non-unknown-model HTTP 404 is retryable failover. The
    # legacy classifier owns that distinction (unknown-model 404 stays other).
    legacy = classify_provider_failure(message, status_code=status_code)
    if legacy is ProviderFailureClass.UNKNOWN_MODEL:
        return "other"
    if legacy is ProviderFailureClass.HTTP_404:
        return "server"
    if legacy is ProviderFailureClass.BILLING and _HTTP_404_CONTEXT.search(message):
        return "server"
    lowered = message.casefold()
    for kind in ("auth", "rate_limit", "quota", "server"):
        if any(pattern.search(lowered) for pattern in _PROVIDER_ERROR_PATTERNS[kind]):
            return kind
    return "other"


def provider_error_metadata(
    *, kind: ProviderErrorKind, returncode: int, retryable_hint: bool = False
) -> dict[str, Any]:
    """Metadata for a failed provider attempt, decided by error kind (D3).

    ``auth`` is not retryable and is failover-eligible at any exit code; a
    fresh credential for the next vendor is independent of this one. Rate
    limits and server/transport failures are retryable. Quota exhaustion is
    failover-eligible, not retried against the same login. ``other`` keeps the
    previous exit-code rule: an exit-zero provider error is failover-eligible,
    a non-zero one is not.
    """
    if kind == "auth":
        return {"retryable": False, FAILOVER_ELIGIBLE_KEY: True}
    if kind in {"rate_limit", "server"}:
        return {"retryable": True}
    if kind == "quota":
        return {"retryable": False, FAILOVER_ELIGIBLE_KEY: True}
    if retryable_hint:
        return {"retryable": True}
    metadata: dict[str, Any] = {}
    if returncode == 0:
        metadata[FAILOVER_ELIGIBLE_KEY] = True
    return metadata


@dataclass(slots=True)
class AgentResult:
    success: bool
    output: str | None = None
    error: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    usage: AgentUsage | None = None
    terminal_submission_received: bool = False
    terminal_submission_id: str | None = None
    diagnostics: dict[str, Any] = field(default_factory=dict)
    prompt: str | None = None


def with_prompt(result: AgentResult, prompt: str | None) -> AgentResult:
    """Attach the prompt this harness sent; used by chain-level ``llm.call`` capture."""
    result.prompt = prompt
    return result


def refused_result(reason: str, *, usage: AgentUsage | None = None) -> AgentResult:
    """A failed result that carries no verdict and lets the chain advance."""
    logger.warning("{}", reason)
    return AgentResult(
        success=False,
        error=reason,
        usage=usage,
        metadata={"retryable": False, FAILOVER_ELIGIBLE_KEY: True},
    )


@dataclass(slots=True)
class ResolvedInstructions:
    """Agent prompt bundle — mirrors ``utils.instructions.ResolvedInstructions``."""

    full: str = ""
    system: str = ""
    user: str = ""
    event_instructions: str = ""
    event: str = ""
    runtime: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class AgentRunContext:
    codex_home_id: str = field(default_factory=lambda: uuid4().hex, init=False)
    payload: Any
    mcp_server_url: str
    tmpdir: str
    subagent_denied_tools: Sequence[str]
    instructions: Any
    tool_state: ToolState
    api_token: str = ""
    mcp_auth_token: str = ""
    resolved_model: str | None = None
    verifier_denied_tools: Sequence[str] = ()
    # Slice 6 — no-output watchdog interval for this attempt. ``0`` disables it.
    idle_timeout_s: float = DEFAULT_IDLE_TIMEOUT_S
    budget_tracker: Any | None = None
    # This dispatch's own streamed total. ``replace`` copies the reference, so
    # every dispatch must replace it with a fresh one.
    stream_charges: StreamCharges = field(default_factory=StreamCharges)


def mcp_auth_headers(ctx: AgentRunContext) -> dict[str, str]:
    """Return ``Authorization: Bearer`` header dict for MCP calls.

    Returns an empty dict when no per-run token was issued (dev/test
    runs that start the server without ``start_mcp_http_server``).
    """
    if ctx.mcp_auth_token:
        return {"Authorization": f"Bearer {ctx.mcp_auth_token}"}
    return {}


def mcp_http_server_entry(ctx: AgentRunContext, agent_id: str | None) -> dict[str, Any]:
    """Build the ``type: http`` MCP server entry for agent drivers (D10/OB4).

    Merges auth headers with the optional agent-id attribution header and
    attaches the role-specific URL derived from ``ctx.mcp_server_url``.
    """
    entry: dict[str, Any] = {
        "type": "http",
        "url": _mcp_role_url(ctx.mcp_server_url, agent_id),
    }
    headers: dict[str, str] = {**mcp_auth_headers(ctx)}
    if agent_id:
        headers["X-MergeCraft-Agent-Id"] = agent_id
    if headers:
        entry["headers"] = headers
    return entry


# The children of the run temp dir that hold a harness's run config, login or
# scratch home, plus the git credential helper directory. A harness chain shares
# one temp dir, so every driver's file rules deny all of them, not only its own.
# This is the one definition: a driver names its directory through
# :func:`run_private_dir`, which refuses a child that is not listed here, and
# builds its deny rules from :func:`run_private_dirs`.
RUN_PRIVATE_CHILDREN: Final[tuple[str, ...]] = (
    ".claude",
    ".codex",
    ".gemini",
    "opencode-run-config",
    "opencode-xdg-config",
    "opencode-xdg-data",
    "home",
    ASKPASS_CREDENTIALS_DIRNAME,
)


def run_private_dir(tmpdir: str | Path, child: str) -> Path:
    """Return the private child *child* of the run temp dir *tmpdir*.

    Args:
        tmpdir (str | Path): The run temp dir.
        child (str): One of :data:`RUN_PRIVATE_CHILDREN`.

    Returns:
        Path: ``<tmpdir>/<child>``; the directory is not created.

    Raises:
        ValueError: When *child* is not listed in :data:`RUN_PRIVATE_CHILDREN`,
            so a new harness directory cannot exist without its deny rules.
    """
    if child not in RUN_PRIVATE_CHILDREN:
        msg = (
            f"{child!r} is not a private run directory; "
            "list it in RUN_PRIVATE_CHILDREN before a driver writes into it"
        )
        raise ValueError(msg)
    return Path(tmpdir) / child


def run_private_dirs(
    ctx: AgentRunContext, *, extra_temp_dirs: Iterable[str | Path] = ()
) -> tuple[Path, ...]:
    """Return every directory of the run that no reviewer file tool may open.

    Each listed child of the run temp dir (and of every temp dir in
    *extra_temp_dirs*, for a caller that grants more than one), plus the
    directory that holds the Codex run homes when Codex relocated it outside
    the temp dir.

    Args:
        ctx (AgentRunContext): The run.
        extra_temp_dirs (Iterable[str | Path]): Further temp dirs whose listed
            children are private too.

    Returns:
        tuple[Path, ...]: The directories, without duplicates, in a stable order.
    """
    dirs: dict[Path, None] = {}
    for tmpdir in (ctx.tmpdir, *extra_temp_dirs):
        for child in RUN_PRIVATE_CHILDREN:
            dirs.setdefault(run_private_dir(tmpdir, child))
    try:
        from mergecraft.agents.codex import codex_home_root

        dirs.setdefault(codex_home_root(ctx))
    except OSError as exc:
        # The temp-dir children above are denied whatever happens here; a Codex
        # run fails on the same error before it writes anything elsewhere.
        logger.debug("could not resolve the relocated Codex home root: {}", exc)
    return tuple(dirs)


def run_private_path_forms(
    ctx: AgentRunContext, *, extra_temp_dirs: Iterable[str | Path] = ()
) -> list[str]:
    """Return :func:`run_private_dirs` as POSIX strings, literal and resolved.

    A reviewer may name either spelling (``/var`` and ``/private/var`` on
    macOS, or a temp dir reached through a link), so rules list both.
    """
    forms: dict[str, None] = {}
    for path in run_private_dirs(ctx, extra_temp_dirs=extra_temp_dirs):
        forms.setdefault(path.as_posix())
        forms.setdefault(path.resolve().as_posix())
    return list(forms)


def payload_shell_mode(ctx: AgentRunContext) -> str:
    """Read ``shell`` from dict or dataclass payloads (Action uses a dict)."""
    payload = ctx.payload
    shell = payload.get("shell") if isinstance(payload, dict) else getattr(payload, "shell", None)
    return str(shell or "restricted")


def _event_payload(ctx: AgentRunContext) -> Any:
    payload = ctx.payload
    return payload.get("event") if isinstance(payload, dict) else getattr(payload, "event", None)


def payload_event_branch(ctx: AgentRunContext) -> str | None:
    """Read PR head branch from dict or dataclass event payloads."""
    event = _event_payload(ctx)
    if isinstance(event, dict):
        branch = event.get("branch")
    elif event is not None:
        branch = getattr(event, "branch", None)
    else:
        branch = None
    if isinstance(branch, str) and branch.strip():
        return branch.strip()
    return None


def payload_event_is_pr(ctx: AgentRunContext) -> bool | None:
    """Return the payload event's explicit ``is_pr`` flag, or ``None`` if absent."""
    event = _event_payload(ctx)
    if isinstance(event, dict):
        value = event.get("is_pr")
    elif event is None:
        return None
    else:
        value = getattr(event, "is_pr", None)
    return value if isinstance(value, bool) else None


class Agent(Protocol):
    name: AgentId

    async def install(self, token: str | None = None) -> str: ...

    async def run(self, ctx: AgentRunContext) -> AgentResult: ...


@dataclass(slots=True)
class AgentImpl:
    name: AgentId
    _install: Callable[[str | None], Awaitable[str]]
    _run: Callable[[AgentRunContext], Awaitable[AgentResult]]
    _build_env: Callable[[AgentRunContext], dict[str, str]] | None = field(default=None, repr=False)
    _module_file: str | None = field(default=None, repr=False)
    # #1329 — hash the checkout around the run and fail it closed when the
    # tree changed. Set for the local CLI harnesses; OpenCode gates its own
    # attempts, and a cloud harness never touches the local checkout.
    integrity_gate: bool = field(default=False, repr=False)

    async def install(self, token: str | None = None) -> str:
        return await self._install(token)

    async def run(self, ctx: AgentRunContext) -> AgentResult:
        logger.debug("payload: {}", ctx.payload)
        from mergecraft.agents.token_budget import (
            apply_kill_switch,
            current_run_budget,
            record_provider_usage,
        )

        budget = current_run_budget()
        if budget is not None and apply_kill_switch(budget) == "kill_switch":
            logger.warning("provider kill-switch armed agent={}", self.name)
            return AgentResult(
                success=False,
                error="kill_switch",
                diagnostics={"reason": "kill_switch"},
            )
        gated, baseline = (
            await asyncio.to_thread(_gate_baseline_for_run, ctx)
            if self.integrity_gate
            else (False, None)
        )
        if gated and baseline is None:
            # An unhashable checkout leaves the read-only guarantee unverified;
            # the attempt fails closed, as OpenCode's own gate does.
            return AgentResult(
                success=False,
                error=(
                    "checkout integrity failure: the review baseline could not be "
                    "captured, so the read-only check cannot run"
                ),
            )
        # Every CLI this run spawns joins its own scope; closing it on the way
        # out (return, raise or cancel) kills any child still alive (#1326).
        scope = AgentProcessScope()
        token = _PROCESS_SCOPE.set(scope)
        try:
            result = await self._run(ctx)
        except Exception as exc:
            if _is_run_abort(exc):
                raise
            # #1328 — a driver crash (a dead serve process, a non-JSON reply,
            # an OS error at spawn) is this attempt's failure, not the run's:
            # it goes to the chain as a retryable crash so the next model runs.
            logger.warning("agent {} raised {}: {}", self.name, type(exc).__name__, exc)
            result = AgentResult(
                success=False,
                error=f"{self.name} driver crashed: {type(exc).__name__}: {exc}",
                metadata={"retryable": True, "crash": True},
            )
            # A crash after the reviewer submitted keeps that verdict: the
            # chain classifier reads it from the terminal-submission fields.
            from mergecraft.agents.post_run import finalize_agent_result

            result = await finalize_agent_result(ctx, result)
        finally:
            _PROCESS_SCOPE.reset(token)
            scope.close()
        if baseline is not None:
            result = await asyncio.to_thread(apply_integrity_gate, result, baseline)
        if budget is not None and result.usage is not None:
            record_provider_usage(
                budget,
                input_tokens=result.usage.input_tokens,
                output_tokens=result.usage.output_tokens,
            )
        return result

    @property
    def __file__(self) -> str:
        """Source path for AST pins that import AgentImpl via the package export.

        ``from mergecraft.agents import opencode`` resolves to this object, not
        the module — ``tests/security/test_credentials.py`` reads ``.__file__``
        to AST-parse the real opencode driver. Not dead magic.
        """
        if self._module_file is None:
            msg = "no source module registered for this agent"
            raise AttributeError(msg)
        return self._module_file


def capture_integrity_baseline(ctx: AgentRunContext) -> TreeBaseline | None:
    """Hash the checkout before a read-only review and pin it on the tool state.

    mergeCraft's own tools that legitimately rewrite the tree re-pin the
    baseline at their boundary (``security.review_integrity.TreeBaseline``).
    An unreadable tree logs an error and returns ``None``.
    """
    from mergecraft.mcp.tool_state import primary_repo_state
    from mergecraft.security.review_integrity import TreeBaseline

    checkout = Path(primary_repo_state(ctx.tool_state).dir or os.getcwd()).resolve()
    try:
        baseline = TreeBaseline.capture(checkout)
    except OSError as exc:
        logger.error("review integrity baseline failed for {}: {}", checkout, exc)
        return None
    ctx.tool_state.review_tree_baseline = baseline
    return baseline


def apply_integrity_gate(result: AgentResult, baseline: TreeBaseline | None) -> AgentResult:
    """Fail the attempt closed when the checkout changed during the review."""
    if baseline is None:
        return result
    try:
        baseline.verify()
    except RuntimeError as exc:
        metadata = dict(result.metadata)
        metadata["retryable"] = False
        return AgentResult(
            success=False,
            error=str(exc),
            usage=result.usage,
            metadata=metadata,
        )
    return result


def _gate_baseline_for_run(ctx: AgentRunContext) -> tuple[bool, TreeBaseline | None]:
    """Return ``(gated, baseline)`` for a CLI run.

    ``gated`` is false only when the gate deliberately does not apply; a gated
    run whose baseline is ``None`` could not hash the checkout and fails closed.

    The run writes its own config (MCP config, system prompt, Codex home) under
    ``ctx.tmpdir``. When that directory sits inside the checkout, every review
    would fail on mergeCraft's own files, so the gate is skipped there with a
    warning; in Actions the tmpdir is ``RUNNER_TEMP``, outside the checkout.
    """
    from mergecraft.mcp.tool_state import primary_repo_state

    checkout = Path(primary_repo_state(ctx.tool_state).dir or os.getcwd()).resolve()
    tmpdir = Path(ctx.tmpdir).resolve()
    if tmpdir == checkout or checkout in tmpdir.parents:
        logger.warning(
            "review integrity gate skipped: the run tmpdir {} is inside the checkout {}",
            tmpdir,
            checkout,
        )
        return False, None
    return True, capture_integrity_baseline(ctx)


def _is_run_abort(exc: Exception) -> bool:
    """Return whether ``exc`` must end the run rather than fail one attempt.

    A configuration error (privilege drop refused, say) fails the same way on
    every chain entry, and the chain's own policy and budget errors are
    decisions about the whole run; all three keep propagating.
    """
    from mergecraft.errors import ModelFallbackPolicyError
    from mergecraft.utils.run_bounds import BudgetExhausted

    return isinstance(exc, ModelFallbackPolicyError | BudgetExhausted | ConfigurationError)


def agent(
    *,
    name: AgentId,
    install: Callable[[str | None], Awaitable[str]],
    run: Callable[[AgentRunContext], Awaitable[AgentResult]],
    build_env: Callable[[AgentRunContext], dict[str, str]] | None = None,
    module_file: str | None = None,
    integrity_gate: bool = False,
) -> AgentImpl:
    return AgentImpl(
        name=name,
        _install=install,
        _run=run,
        _build_env=build_env,
        _module_file=module_file,
        integrity_gate=integrity_gate,
    )


def format_cost_usd(cost_usd: float) -> str:
    return f"{cost_usd:.4f}"


def merge_agent_usage(a: AgentUsage | None, b: AgentUsage | None) -> AgentUsage | None:
    if a is None and b is None:
        return None
    if a is None:
        assert b is not None
        return AgentUsage(
            agent=b.agent,
            input_tokens=b.input_tokens,
            output_tokens=b.output_tokens,
            cache_read_tokens=b.cache_read_tokens,
            cache_write_tokens=b.cache_write_tokens,
            cost_usd=b.cost_usd,
            cost_note=b.cost_note,
        )
    if b is None:
        return AgentUsage(
            agent=a.agent,
            input_tokens=a.input_tokens,
            output_tokens=a.output_tokens,
            cache_read_tokens=a.cache_read_tokens,
            cache_write_tokens=a.cache_write_tokens,
            cost_usd=a.cost_usd,
            cost_note=a.cost_note,
        )
    cache_read = (a.cache_read_tokens or 0) + (b.cache_read_tokens or 0)
    cache_write = (a.cache_write_tokens or 0) + (b.cache_write_tokens or 0)
    cost = (a.cost_usd or 0) + (b.cost_usd or 0)
    return AgentUsage(
        agent=a.agent,
        input_tokens=a.input_tokens + b.input_tokens,
        output_tokens=a.output_tokens + b.output_tokens,
        cache_read_tokens=cache_read or None,
        cache_write_tokens=cache_write or None,
        cost_usd=cost or None,
        cost_note="; ".join(dict.fromkeys(note for note in (a.cost_note, b.cost_note) if note))
        or None,
    )


def log_token_table(
    *,
    input_tokens: int,
    cache_read: int,
    cache_write: int,
    output: int,
    cost_usd: float | None = None,
) -> None:
    total = input_tokens + cache_read + cache_write + output
    row = (
        f"Input={input_tokens} CacheRead={cache_read} CacheWrite={cache_write} "
        f"Output={output} Total={total}"
    )
    if cost_usd is not None and cost_usd > 0:
        row += f" Cost($)={format_cost_usd(cost_usd)}"
    logger.info("token usage: {}", row)


def wrap_agent_subprocess(cmd: list[str]) -> list[str]:
    """Prefix argv with ``setpriv`` so agent CLIs run as the ``mergecraft`` user (W3.4).

    Back-compat alias for :func:`mergecraft.utils.privilege.wrap_agent_command`.
    Agent spawn sites import ``wrap_agent_command`` directly; this name remains
    for tests and any external callers that still use the agents-package facade.
    """
    from mergecraft.utils.privilege import wrap_agent_command

    return wrap_agent_command(cmd)


class CacheReadTokens(NamedTuple):
    """Cached-input tokens: what to report, and what to add to the input count.

    Anthropic-native ``cache_read_input_tokens`` / ``cacheReadTokens`` are
    **disjoint** from the reported ``input_tokens``, so they must be added to
    it. OpenAI-style ``*_tokens_details.cached_tokens`` are a **subset** of it
    and must not be (#273, D16).

    Carrying the additive number rather than an "is inclusive" flag keeps that
    arithmetic in one place instead of at every caller, and lets counts from
    events of different provenance simply sum — with a flag, one event's
    provenance relabelled another event's already-accumulated total.
    """

    reported: int
    additive: int


def _extract_openai_cached_tokens(usage_payload: Mapping[str, Any]) -> int:
    """Return the cached-input count from an OpenAI-style usage dict.

    The recognised shapes are ``prompt_tokens_details.cached_tokens`` (Chat
    Completions), ``input_tokens_details.cached_tokens`` (Responses) and the
    flattened ``cached_input_tokens`` Codex emits on ``turn.completed``.
    Returns ``0`` when none is present or the payload is not a mapping — the
    helper is intentionally non-raising so a malformed stream event cannot
    poison an accumulator.
    """
    if not isinstance(usage_payload, Mapping):
        return 0
    for outer_key in ("prompt_tokens_details", "input_tokens_details"):
        details = usage_payload.get(outer_key)
        if isinstance(details, Mapping):
            cached = details.get("cached_tokens")
            if isinstance(cached, (int, float)):
                return int(cached)
    flattened = usage_payload.get("cached_input_tokens")
    return int(flattened) if isinstance(flattened, (int, float)) else 0


def resolve_cache_read(usage_payload: Mapping[str, Any]) -> CacheReadTokens:
    """Resolve one usage payload's cached-input tokens and their provenance.

    The Anthropic-native fields are consulted first, so a payload carrying both
    shapes is read as disjoint (#273, D16).
    """
    native = int(
        usage_payload.get("cache_read_input_tokens") or usage_payload.get("cacheReadTokens") or 0
    )
    if native:
        return CacheReadTokens(reported=native, additive=native)
    return CacheReadTokens(reported=_extract_openai_cached_tokens(usage_payload), additive=0)
