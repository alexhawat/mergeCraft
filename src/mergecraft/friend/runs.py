"""Run ``mergecraft review`` as a local child and stream what it prints.

The editor never re-implements review: one run is the real command, started
with a fixed argv list in its own process group, with the unsaved pipeline
handed over through the config-file mechanism the CLI already reads
(``MERGECRAFT_CONFIG``) and every output line passed through the log redactor
before it is stored or sent. A real review is the offline review, which never
posts to GitHub, and it only ever runs on the document saved on disk.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import secrets
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from mergecraft.analyzers.redact import redact_secrets
from mergecraft.config.compat import migrate_config
from mergecraft.config.layered import load_layered_config_dict
from mergecraft.utils.git_hardening import git_argv
from mergecraft.utils.process_group import (
    kill_process_group,
    register_process_group,
    unregister_process_group,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Mapping, Sequence

MODE_DRY_RUN = "dry-run"
MODE_REVIEW = "review"
DIFF_WORKTREE = "worktree"
DIFF_BRANCH = "branch"
DIFF_PATCH = "patch"

#: Longest single output line kept, in bytes.
DEFAULT_MAX_LINE_BYTES = 8 * 1024
#: Lines kept per run before the rest is dropped but still drained.
DEFAULT_MAX_LINES = 20_000
#: Wall-clock budget for each mode, in seconds.
DEFAULT_DRY_RUN_TIMEOUT = 120.0
DEFAULT_REVIEW_TIMEOUT = 1_800.0
#: How long a stopped child may take to exit before it is killed.
DEFAULT_GRACE_SECONDS = 5.0
#: Silence before the stream carries a keep-alive comment.
DEFAULT_KEEP_ALIVE_SECONDS = 15.0
#: Finished runs kept so a late reader can replay them.
DEFAULT_HISTORY = 5
#: Largest patch text accepted from the page, in bytes.
MAX_PATCH_BYTES = 1024 * 1024
#: Most branch names the refs route returns.
MAX_REFS = 200
#: How often the supervisor checks whether the child exited.
EXIT_POLL_SECONDS = 0.05
#: Placeholder stored in place of a line the redactor failed on.
WITHHELD_LINE = "[line withheld]"
#: One line announcing that the line budget was reached.
TRUNCATED_LINE = "output truncated"

DEFAULT_ARGV_PREFIX: tuple[str, ...] = (sys.executable, "-m", "mergecraft")


class RunRefused(Exception):
    """A start, stop or stream request the server refuses with a status and code."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int = 400,
        run_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.run_id = run_id


@dataclass(frozen=True, slots=True)
class DiffSelection:
    """What a run reviews: the working tree, a branch base or a posted patch."""

    kind: str = DIFF_WORKTREE
    base: str | None = None
    text: str | None = None


@dataclass(frozen=True, slots=True)
class RunRequest:
    """One run the page asked for."""

    workspace_root: Path
    mode: str
    document: Mapping[str, Any] = field(default_factory=dict)
    diff: DiffSelection = DiffSelection()
    confirm: bool = False


@dataclass(slots=True)
class _Run:
    """The live state of one child process and its buffered output."""

    id: str
    process: asyncio.subprocess.Process
    timeout: float
    events: list[dict[str, Any]] = field(default_factory=list)
    subscribers: set[asyncio.Queue[dict[str, Any] | None]] = field(default_factory=set)
    readers: list[asyncio.Task[None]] = field(default_factory=list)
    temporary: list[tempfile.TemporaryDirectory[str]] = field(default_factory=list)
    patch_temporary: list[tempfile.TemporaryDirectory[str]] = field(default_factory=list)
    line_count: int = 0
    truncated: bool = False
    stop_reason: str | None = None
    finished: bool = False
    supervisor: asyncio.Task[None] | None = None


def _frame(event: dict[str, Any]) -> str:
    """Return *event* as one server-sent-events data frame."""
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


def _write_temporary(directory: tempfile.TemporaryDirectory[str], name: str, text: str) -> Path:
    """Write *text* to *name* inside *directory*, readable by its owner only."""
    path = Path(directory.name) / name
    path.write_text(text, encoding="utf-8")
    os.chmod(path, 0o600)
    return path


def _safe_branch(base: str | None, refs: Sequence[str]) -> str:
    """Return *base* when it is a plain ref name the repository lists."""
    if not base or base.startswith("-") or any(character.isspace() for character in base):
        msg = "the branch name is not a plain ref name"
        raise RunRefused("bad-diff", msg)
    if base not in refs:
        msg = "the branch is not in this checkout"
        raise RunRefused("bad-diff", msg)
    return base


def _saved_document(root: Path) -> dict[str, Any] | None:
    """Return the pipeline a child would load at *root*, including any overlay.

    The comparison is against the effective config, not only the committed file:
    a ``config.local.yaml`` overlay or an inherited ``MERGECRAFT_CONFIG`` must
    not let a review run a pipeline the page never showed and nobody confirmed.
    """
    try:
        return load_layered_config_dict(root=root)
    except (OSError, ValueError, yaml.YAMLError):
        return None


def _require_saved(root: Path, document: Mapping[str, Any]) -> None:
    """Refuse a real review unless *document* is exactly the file on disk."""
    disk = _saved_document(root)
    if disk is None:
        msg = "the saved pipeline could not be read"
        raise RunRefused("save-first", msg, status=409)
    if migrate_config(dict(document)) != disk:
        msg = "save the pipeline to this checkout before running a review"
        raise RunRefused("save-first", msg, status=409)


def _matches_saved(root: Path, document: Mapping[str, Any]) -> bool:
    """Return whether *document* holds the same parsed values as the saved file."""
    disk = _saved_document(root)
    return disk is not None and migrate_config(dict(document)) == disk


async def list_refs(root: Path) -> list[str]:
    """Return the branch names of the checkout at *root*, at most :data:`MAX_REFS`."""
    argv = git_argv(["for-each-ref", "--format=%(refname:short)", "refs/heads", "refs/remotes"])
    try:
        process = await asyncio.create_subprocess_exec(
            *argv,
            cwd=str(root),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await process.communicate()
    except OSError:
        return []
    if process.returncode != 0:
        return []
    names = [line.strip() for line in stdout.decode("utf-8", "replace").split("\n")]
    return [name for name in names if name][:MAX_REFS]


class RunManager:
    """At most one active review child, its redacted output and its last runs."""

    def __init__(
        self,
        *,
        argv_prefix: Sequence[str] | None = None,
        dry_run_timeout: float = DEFAULT_DRY_RUN_TIMEOUT,
        review_timeout: float = DEFAULT_REVIEW_TIMEOUT,
        keep_alive_interval: float = DEFAULT_KEEP_ALIVE_SECONDS,
        grace_seconds: float = DEFAULT_GRACE_SECONDS,
        max_line_bytes: int = DEFAULT_MAX_LINE_BYTES,
        max_lines: int = DEFAULT_MAX_LINES,
        history: int = DEFAULT_HISTORY,
    ) -> None:
        self._argv_prefix = list(argv_prefix or DEFAULT_ARGV_PREFIX)
        self._dry_run_timeout = dry_run_timeout
        self._review_timeout = review_timeout
        self._keep_alive_interval = keep_alive_interval
        self._grace_seconds = grace_seconds
        self._max_line_bytes = max_line_bytes
        self._max_lines = max_lines
        self._history = history
        self._runs: dict[str, _Run] = {}
        self._finished: list[str] = []
        self._active: _Run | None = None
        self._sequence = 0
        self._lock = asyncio.Lock()

    @contextlib.asynccontextmanager
    async def save_slot(self) -> AsyncIterator[bool]:
        """Serialize editor saves with each other and with starting a run."""
        async with self._lock:
            yield self._active is None or self._active.finished

    def has_run(self, run_id: str) -> bool:
        """Return whether *run_id* names a run this manager kept."""
        return run_id in self._runs

    async def start(self, request: RunRequest) -> str:
        """Start one child for *request* and return its run id."""
        async with self._lock:
            if self._active is not None and not self._active.finished:
                msg = "another run is active"
                raise RunRefused("busy", msg, status=409, run_id=self._active.id)
            if request.mode not in {MODE_DRY_RUN, MODE_REVIEW}:
                msg = "mode must be dry-run or review"
                raise RunRefused("bad-mode", msg)
            if request.mode == MODE_REVIEW:
                if not request.confirm:
                    msg = "a real review needs confirmation"
                    raise RunRefused("confirm-required", msg)
                _require_saved(request.workspace_root, request.document)

            argv = [*self._argv_prefix, "review", "--cwd", str(request.workspace_root)]
            if request.mode == MODE_DRY_RUN:
                argv.append("--dry-run")
            temporary: list[tempfile.TemporaryDirectory[str]] = []
            patch_temporary: list[tempfile.TemporaryDirectory[str]] = []
            argv.extend(await self._diff_arguments(request, patch_temporary))

            environment = {**os.environ, "NO_COLOR": "1", "COLUMNS": "120"}
            unsaved = bool(request.document) and not _matches_saved(
                request.workspace_root, request.document
            )
            if request.mode == MODE_DRY_RUN and unsaved:
                named = tempfile.TemporaryDirectory(prefix="mergecraft-friend-run-")
                temporary.append(named)
                path = _write_temporary(
                    named,
                    "config.yaml",
                    yaml.safe_dump(dict(request.document), sort_keys=False),
                )
                environment["MERGECRAFT_CONFIG"] = str(path)

            try:
                process = await asyncio.create_subprocess_exec(
                    *argv,
                    cwd=str(request.workspace_root),
                    env=environment,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    start_new_session=True,
                )
            except BaseException:
                for directory in [*temporary, *patch_temporary]:
                    directory.cleanup()
                raise

            self._sequence += 1
            timeout = (
                self._dry_run_timeout if request.mode == MODE_DRY_RUN else self._review_timeout
            )
            run = _Run(
                id=f"run-{self._sequence}-{secrets.token_hex(4)}",
                process=process,
                timeout=timeout,
                temporary=temporary,
                patch_temporary=patch_temporary,
            )
            assert process.stdout is not None
            assert process.stderr is not None
            run.readers = [
                asyncio.create_task(self._pump(run, "stdout", process.stdout)),
                asyncio.create_task(self._pump(run, "stderr", process.stderr)),
            ]
            register_process_group(process.pid)
            run.supervisor = asyncio.create_task(self._supervise(run))
            self._runs[run.id] = run
            self._active = run
            return run.id

    async def _diff_arguments(
        self, request: RunRequest, temporary: list[tempfile.TemporaryDirectory[str]]
    ) -> list[str]:
        """Return the diff-selector argv for *request* and hold any patch file."""
        diff = request.diff
        if diff.kind == DIFF_WORKTREE:
            return []
        if diff.kind == DIFF_BRANCH:
            return ["--base", _safe_branch(diff.base, await list_refs(request.workspace_root))]
        if diff.kind == DIFF_PATCH:
            text = diff.text
            if not isinstance(text, str):
                msg = "the patch text is missing"
                raise RunRefused("bad-diff", msg)
            if len(text.encode("utf-8")) > MAX_PATCH_BYTES:
                msg = "the patch is too large"
                raise RunRefused("patch-too-large", msg, status=413)
            directory = tempfile.TemporaryDirectory(prefix="mergecraft-friend-patch-")
            temporary.append(directory)
            path = _write_temporary(directory, "review.patch", text)
            return ["--diff", str(path)]
        msg = "diff kind must be worktree, branch or patch"
        raise RunRefused("bad-diff", msg)

    async def _pump(self, run: _Run, stream: str, reader: asyncio.StreamReader) -> None:
        """Read *stream* to EOF and emit each complete line as it arrives."""
        buffer = b""
        discarding = False
        while True:
            chunk = await reader.read(65_536)
            if not chunk:
                break
            buffer += chunk
            while b"\n" in buffer:
                raw, buffer = buffer.split(b"\n", 1)
                if discarding:
                    discarding = False
                    continue
                self._emit_line(run, stream, raw)
            if discarding:
                buffer = b""
            elif len(buffer) > self._max_line_bytes:
                # A line with no newline in sight must not grow the buffer: keep
                # its head (truncated), then drop the rest until the line ends.
                self._emit_line(run, stream, buffer)
                buffer = b""
                discarding = True
        if buffer and not discarding:
            self._emit_line(run, stream, buffer)

    def _emit_line(self, run: _Run, stream: str, raw: bytes) -> None:
        """Truncate, redact and store one output line of *run*."""
        if run.line_count >= self._max_lines:
            if not run.truncated:
                run.truncated = True
                self._emit(run, {"stream": stream, "line": TRUNCATED_LINE})
            return
        text = raw[: self._max_line_bytes].decode("utf-8", "replace").rstrip("\r")
        try:
            redacted = redact_secrets(text)
        except Exception:  # the redactor is fail-closed: never send the raw line
            redacted = WITHHELD_LINE
        run.line_count += 1
        self._emit(run, {"stream": stream, "line": redacted})

    def _emit(self, run: _Run, event: dict[str, Any]) -> None:
        """Store *event* and hand it to every attached reader."""
        run.events.append(event)
        for queue in list(run.subscribers):
            queue.put_nowait(event)

    async def _supervise(self, run: _Run) -> None:
        """Wait for one child, enforce its time limit and emit its exit event."""
        reason: str | None = None
        code = await self._wait_exit(run)
        if code is None:
            reason = "timeout"
            await self._terminate(run)
            code = await self._wait_exit(run, self._grace_seconds + 2.0) or -1
        drain_deadline = max(self._grace_seconds, 1.0) + 5.0
        try:
            await asyncio.wait_for(
                asyncio.gather(*run.readers, return_exceptions=True), drain_deadline
            )
        except TimeoutError:
            # A descendant that inherited the pipes can keep them open after the
            # child died; stop waiting so the run never wedges the manager.
            for task in run.readers:
                task.cancel()
            await asyncio.gather(*run.readers, return_exceptions=True)
            self._close_pipes(run)
        if run.stop_reason is not None:
            reason = run.stop_reason
        event: dict[str, Any] = (
            {"exit": None, "reason": reason} if reason is not None else {"exit": code}
        )
        self._finish(run, event)

    async def _wait_exit(self, run: _Run, limit: float | None = None) -> int | None:
        """Wait for the child itself to exit, without waiting for its pipes.

        ``asyncio``'s transport only finishes once every holder of the pipe is
        gone, so a descendant that inherited stdout would otherwise keep a
        finished run looking active. The transport exposes no exit event until
        the pipes close, so the leader's return code is polled instead.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + (run.timeout if limit is None else limit)
        while run.process.returncode is None:
            remaining = deadline - loop.time()
            if remaining <= 0:
                return None
            await asyncio.sleep(min(EXIT_POLL_SECONDS, remaining))
        return run.process.returncode

    async def _terminate(self, run: _Run) -> None:
        """Send SIGTERM to the child's group, then SIGKILL after the grace period."""
        process = run.process
        if process.returncode is not None:
            return
        await asyncio.to_thread(kill_process_group, process.pid, grace_s=self._grace_seconds)

    @staticmethod
    def _close_pipes(run: _Run) -> None:
        """Close our read ends when a surviving descendant holds them open."""
        transport = getattr(run.process, "_transport", None)
        if transport is not None:
            with contextlib.suppress(Exception):
                transport.close()

    def _finish(self, run: _Run, event: dict[str, Any]) -> None:
        """Mark *run* finished, publish its exit event and release its files."""
        if run.finished:
            return
        run.finished = True
        run.events.append(event)
        for queue in list(run.subscribers):
            queue.put_nowait(event)
            queue.put_nowait(None)
        run.subscribers.clear()
        if self._active is run:
            self._active = None
        self._finished.append(run.id)
        while len(self._finished) > self._history:
            evicted = self._finished.pop(0)
            self._release(self._runs.pop(evicted))
        unregister_process_group(run.process.pid)
        self._close_pipes(run)
        self._release_patch(run)

    @staticmethod
    def _release_patch(run: _Run) -> None:
        """Remove the posted patch file once the child that read it exited."""
        for directory in run.patch_temporary:
            directory.cleanup()
        run.patch_temporary.clear()

    @staticmethod
    def _release(run: _Run) -> None:
        """Remove every temporary directory a run owned."""
        for directory in [*run.temporary, *run.patch_temporary]:
            directory.cleanup()
        run.temporary.clear()
        run.patch_temporary.clear()

    async def stop(self, run_id: str) -> bool:
        """Stop *run_id*; return ``True`` when a live child was ended."""
        run = self._runs.get(run_id)
        if run is None:
            msg = "unknown run"
            raise RunRefused("unknown-run", msg, status=404)
        if run.finished:
            return False
        run.stop_reason = "stopped"
        await self._terminate(run)
        if run.supervisor is not None:
            await run.supervisor
        return True

    async def events(self, run_id: str) -> AsyncIterator[str]:
        """Yield the server-sent-events frames of *run_id*, replaying a kept run."""
        run = self._runs.get(run_id)
        if run is None:
            msg = "unknown run"
            raise RunRefused("unknown-run", msg, status=404)
        if run.finished:
            for event in run.events:
                yield _frame(event)
            return
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        buffered = list(run.events)
        run.subscribers.add(queue)
        try:
            for event in buffered:
                yield _frame(event)
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), self._keep_alive_interval)
                except TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                if item is None:
                    return
                yield _frame(item)
        finally:
            run.subscribers.discard(queue)

    async def close(self) -> None:
        """End the active run, if any, and release every run's files."""
        run = self._active
        if run is not None and not run.finished:
            run.stop_reason = "stopped"
            await self._terminate(run)
            if run.supervisor is not None:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(run.supervisor, self._grace_seconds + 5.0)
        for kept in list(self._runs.values()):
            self._release(kept)
        self._runs.clear()
        self._finished.clear()
        self._active = None


__all__ = [
    "DEFAULT_ARGV_PREFIX",
    "DIFF_BRANCH",
    "DIFF_PATCH",
    "DIFF_WORKTREE",
    "MAX_PATCH_BYTES",
    "MAX_REFS",
    "MODE_DRY_RUN",
    "MODE_REVIEW",
    "DiffSelection",
    "RunManager",
    "RunRefused",
    "RunRequest",
    "list_refs",
]
