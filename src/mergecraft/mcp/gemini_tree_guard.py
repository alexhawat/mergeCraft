"""Keep mergeCraft's own tools from bringing Gemini CLI context files into a running tree.

The Gemini CLI sends ``GEMINI_CALLER_HEADER`` beside its token on every MCP
call, on whichever route its role uses; the server binds such calls as Gemini
calls (:func:`bind_gemini_caller`). While Gemini runs are in progress
(``tool_state.gemini_tree_guards`` holds their working directories, counted per
run), every tool that changes files in such a tree checks the tree it is about
to produce against the rule in ``mergecraft.context.cli_context_files`` (a
checkout checks the target commit's tree by name and what stays on disk; a tool
whose result cannot be inspected beforehand trips the rule outright):

- a call from the Gemini run is refused as an ordinary tool error (the
  operation did not run, the tree is unchanged, the run goes on), except a
  ``checkout_pr`` whose target the rule refuses: the run cannot review that
  head, so it ends;
- a call from another reviewer working on the same tree proceeds, but first
  sets the run's Gemini refusal (``gemini_tree_refusal``), since the tree is no
  longer safe for the Gemini run.

Analyzers and static checks need no refusal. The Gemini caller's run with the
checkout read-only (the untrusted tier's isolation, repository-installed tools
withheld); another reviewer's run exactly as without a Gemini run, and when
they run in place they end the Gemini run (:func:`note_peer_in_place_run`).

Once that refusal is set it sticks: the Gemini run's result is discarded, the
driver stops the CLI, and every further tool call on the Gemini route is
refused (:func:`refused_gemini_call`), publishing tools included.
"""

from __future__ import annotations

import contextlib
import subprocess
import threading
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mergecraft.context.cli_context_files import (
    REFUSAL_PREFIX,
    names_refusal,
    repository_root,
    tree_refusal,
)
from mergecraft.utils.git_hardening import git_argv, hardened_git_env

if TYPE_CHECKING:
    from collections.abc import Iterator

    from mergecraft.mcp.context import ToolContext

_GEMINI_CALLER: ContextVar[bool] = ContextVar("mergecraft_gemini_caller", default=False)


@contextlib.contextmanager
def bind_gemini_caller() -> Iterator[None]:
    """Mark the calls served in this block as coming from the Gemini CLI."""
    token = _GEMINI_CALLER.set(True)
    try:
        yield
    finally:
        _GEMINI_CALLER.reset(token)


def caller_is_gemini() -> bool:
    """Whether the tool call being served came in on the Gemini CLI's route."""
    return _GEMINI_CALLER.get()


def refused_gemini_call(ctx: ToolContext | None, body: dict[str, Any]) -> dict[str, Any] | None:
    """The JSON-RPC answer refusing a Gemini tool call once the run's refusal is set."""
    if body.get("method") != "tools/call":
        return None
    refusal = ctx.tool_state.gemini_tree_refusal if ctx is not None else None
    if not refusal:
        return None
    return {
        "jsonrpc": "2.0",
        "id": body.get("id"),
        "result": {"content": [{"type": "text", "text": f"Error: {refusal}"}], "isError": True},
    }


def enter_gemini_run(tool_state: Any, workdir: Path) -> str:
    """Guard ``workdir`` for one more Gemini run; return the key to leave with."""
    key = str(workdir)
    tool_state.gemini_tree_guards[key] = tool_state.gemini_tree_guards.get(key, 0) + 1
    return key


def leave_gemini_run(tool_state: Any, key: str) -> None:
    """End one Gemini run's guard; the tree stays guarded while others use it."""
    remaining = tool_state.gemini_tree_guards.get(key, 0) - 1
    if remaining > 0:
        tool_state.gemini_tree_guards[key] = remaining
    else:
        tool_state.gemini_tree_guards.pop(key, None)


def _record(ctx: ToolContext, reason: str) -> str:
    if not ctx.tool_state.gemini_tree_refusal:
        ctx.tool_state.gemini_tree_refusal = reason
    return reason


def _gemini_workdirs(ctx: ToolContext) -> list[Path]:
    """The trees Gemini CLIs run in, or ``[]`` when no Gemini call is concerned.

    A call marked as a Gemini call with no run in progress is checked against
    the primary checkout, so it is never let through unchecked.
    """
    guarded = [Path(key) for key in ctx.tool_state.gemini_tree_guards]
    if guarded:
        return guarded
    if caller_is_gemini():
        from mergecraft.mcp.tool_state import primary_repo_state

        return [Path(primary_repo_state(ctx.tool_state).dir or ".")]
    return []


def _same_tree(first: Path, second: Path) -> bool:
    first_root = repository_root(first) or first
    second_root = repository_root(second) or second
    try:
        return first_root.resolve() == second_root.resolve()
    except (OSError, ValueError):
        return True


def _decide(ctx: ToolContext, reason: str, *, gemini_run_ends: bool = False) -> None:
    """Refuse a Gemini caller; let another reviewer proceed after ending the Gemini run.

    A refusal to the Gemini caller is an ordinary tool error: the operation did
    not run and the tree is unchanged, so the run goes on. It ends the run
    (``gemini_run_ends``) only when the run cannot continue safely, as when the
    head it must review would bring such a file in. Another caller's operation
    proceeds and may write into the guarded tree, so it always ends the run.
    """
    if caller_is_gemini():
        if gemini_run_ends:
            _record(ctx, reason)
        raise RuntimeError(reason)
    _record(ctx, reason)


# Why repository-installed tools are not used for a Gemini caller's analyzers.
GEMINI_READ_ONLY_REASON = (
    "withheld: the Gemini reviewer runs analyzers with a read-only checkout, so tools "
    "installed in the repository are not used"
)


def gemini_reads_only() -> bool:
    """Whether the call being served must run analyzers and gates read-only.

    Only the Gemini caller does: its analyzers run at the untrusted tier's
    isolation and its gates in the copy-on-write view, so nothing they do
    lands in the tree. Other reviewers' tools run exactly as without a
    Gemini run (see :func:`note_peer_in_place_run`).
    """
    return caller_is_gemini()


def note_peer_in_place_run(ctx: ToolContext, path: Path, operation: str) -> None:
    """Record that another reviewer is about to write into a tree a Gemini run uses.

    Called by tools that run in place (writable checkout) for a caller that is
    not the Gemini run; the operation proceeds unchanged, and the Gemini run
    ends because its tree may now change.
    """
    if caller_is_gemini():
        return
    if any(_same_tree(path, Path(workdir)) for workdir in ctx.tool_state.gemini_tree_guards):
        _record(
            ctx,
            f"{REFUSAL_PREFIX} another reviewer ran {operation} in place on the tree the "
            "Gemini CLI runs in, so the tree may now hold files the CLI would load as its "
            "own instructions",
        )


_IN_PLACE_LOCK = threading.Lock()
_IN_FLIGHT_WAIT_S = 600.0
_IN_FLIGHT_POLL_S = 0.1


def _live_background_processes(tool_state: Any) -> bool:
    import os

    for proc in list(getattr(tool_state, "background_processes", {}).values()):
        pid = getattr(proc, "pid", None)
        if not isinstance(pid, int):
            continue
        try:
            os.kill(pid, 0)
        except (ProcessLookupError, PermissionError):
            continue
        except OSError:
            return True
        return True
    return False


async def settle_in_place_operations(
    tool_state: Any, *, timeout_s: float | None = None
) -> str | None:
    """Wait for in-place operations begun before a Gemini run took its guard.

    Returns ``None`` once none is running, or the refusal text when one is
    still running after the wait, or when a background process another
    reviewer started may still be writing (it cannot be waited for).
    """
    import asyncio
    import time

    if _live_background_processes(tool_state):
        return (
            f"{REFUSAL_PREFIX} a background process another reviewer started is still "
            "running in the tree, so the tree cannot be checked before the Gemini run"
        )
    deadline = time.monotonic() + (_IN_FLIGHT_WAIT_S if timeout_s is None else timeout_s)
    while tool_state.in_place_operations > 0:
        if time.monotonic() > deadline:
            return (
                f"{REFUSAL_PREFIX} another reviewer's operation that writes into the tree "
                "is still running, so the tree cannot be checked before the Gemini run"
            )
        await asyncio.sleep(_IN_FLIGHT_POLL_S)
    return None


@contextlib.contextmanager
def in_place_operation(ctx: ToolContext) -> Iterator[None]:
    """Count an operation that may write into the checkout while it runs.

    A Gemini run registers its guard first and then waits for the count to
    drop to zero before its pre-run check, so an operation that started
    before the guard existed has finished, and its writes are seen.
    """
    with _IN_PLACE_LOCK:
        ctx.tool_state.in_place_operations += 1
    try:
        yield
    finally:
        with _IN_PLACE_LOCK:
            ctx.tool_state.in_place_operations -= 1


def refuse_uninspectable(ctx: ToolContext, operation: str) -> None:
    """Handle an operation whose effect on the tree cannot be checked beforehand.

    Raises:
        RuntimeError: For a Gemini caller, whenever a Gemini run is concerned.
    """
    if not _gemini_workdirs(ctx):
        return
    _decide(
        ctx,
        f"{REFUSAL_PREFIX} {operation} can change files in the tree the Gemini CLI runs "
        "in, and what it writes cannot be checked beforehand for files the CLI would "
        "load as its own instructions or configuration",
    )


def _commit_tree_names(cwd: str, commit: str) -> list[str] | None:
    """Repository-relative names of every entry in ``commit``'s tree, or ``None``."""
    try:
        completed = subprocess.run(
            git_argv(["ls-tree", "-r", "-t", "--full-tree", "--name-only", "-z", commit]),
            cwd=cwd,
            env=hardened_git_env(),
            capture_output=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return [
        name.decode("utf-8", "surrogateescape") for name in completed.stdout.split(b"\0") if name
    ]


def refuse_checkout_target(ctx: ToolContext, *, cwd: str, commit: str) -> None:
    """Check a checkout of ``commit`` in ``cwd`` against the rule.

    Checks the commit's tree by name, then what is on disk now (untracked and
    ignored files stay through a checkout). A tree that cannot be listed
    counts as tripping the rule. A checkout of another tree than the Gemini
    run's is not concerned.

    Raises:
        RuntimeError: For a Gemini caller, when the rule trips.
    """
    for workdir in _gemini_workdirs(ctx):
        if not caller_is_gemini() and not _same_tree(Path(cwd), workdir):
            continue
        reason = _checkout_reason(ctx, workdir, cwd=cwd, commit=commit)
        if reason is not None:
            # The Gemini run cannot review a head it may not check out.
            _decide(ctx, reason, gemini_run_ends=True)
            return


def _checkout_reason(ctx: ToolContext, workdir: Path, *, cwd: str, commit: str) -> str | None:
    root = repository_root(workdir)
    names = _commit_tree_names(cwd, commit)
    if root is None or names is None:
        return (
            f"{REFUSAL_PREFIX} the tree of {commit} could not be checked for files the "
            "Gemini CLI would load as its own instructions or configuration"
        )
    try:
        workdir_rel = workdir.resolve().relative_to(root).as_posix()
    except (OSError, ValueError):
        return f"{REFUSAL_PREFIX} the working directory lies outside its repository"
    reason = names_refusal(names, "" if workdir_rel == "." else workdir_rel)
    return reason if reason is not None else tree_refusal(workdir, Path(ctx.tmpdir))


def refuse_checkout_into_tree(ctx: ToolContext, target: Path) -> None:
    """Check a clone into ``target`` when it lies in the tree the Gemini CLI runs in.

    Raises:
        RuntimeError: For a Gemini caller, when ``target`` is inside that tree.
    """
    for workdir in _gemini_workdirs(ctx):
        root = repository_root(workdir) or workdir
        try:
            target.resolve().relative_to(root.resolve())
        except ValueError:
            continue
        except OSError:
            pass
        _decide(
            ctx,
            f"{REFUSAL_PREFIX} a repository cloned inside the tree the Gemini CLI runs in "
            "cannot be checked beforehand for files the CLI would load as its own "
            "instructions",
        )
        return
