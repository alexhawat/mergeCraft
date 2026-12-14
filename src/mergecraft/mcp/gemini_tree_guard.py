"""Keep mergeCraft's own tools from bringing Gemini CLI context files into a running tree.

The Gemini CLI reaches mergeCraft's MCP server on its own route
(``MCP_GEMINI_ENDPOINT``); every call on it is bound as a Gemini call
(:func:`bind_gemini_caller`). While a Gemini run is in progress
(``tool_state.gemini_tree_guard`` holds its working directory), every tool that
changes files in that tree checks the tree it is about to produce against the
rule in ``mergecraft.context.cli_context_files`` (a checkout checks the target
commit's tree by name and what stays on disk; a tool whose result cannot be
inspected beforehand trips the rule outright):

- a call from the Gemini run is refused;
- a call from another reviewer working on the same tree proceeds, but first
  sets the run's Gemini refusal (``gemini_tree_refusal``), since the tree is no
  longer safe for the Gemini run.

Once that refusal is set it sticks: the Gemini run's result is discarded, the
driver stops the CLI, and every further tool call on the Gemini route is
refused (:func:`refused_gemini_call`), publishing tools included.
"""

from __future__ import annotations

import contextlib
import subprocess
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


def _record(ctx: ToolContext, reason: str) -> str:
    if not ctx.tool_state.gemini_tree_refusal:
        ctx.tool_state.gemini_tree_refusal = reason
    return reason


def _gemini_workdir(ctx: ToolContext) -> Path | None:
    """The tree the Gemini CLI runs in, or ``None`` when no Gemini call is concerned.

    A call on the Gemini route with no run in progress is checked against the
    primary checkout, so it is never let through unchecked.
    """
    guard = ctx.tool_state.gemini_tree_guard
    if guard:
        return Path(guard)
    if caller_is_gemini():
        from mergecraft.mcp.tool_state import primary_repo_state

        return Path(primary_repo_state(ctx.tool_state).dir or ".")
    return None


def _same_tree(first: Path, second: Path) -> bool:
    first_root = repository_root(first) or first
    second_root = repository_root(second) or second
    try:
        return first_root.resolve() == second_root.resolve()
    except (OSError, ValueError):
        return True


def _decide(ctx: ToolContext, reason: str) -> None:
    """Refuse a Gemini caller; let another reviewer proceed after ending the Gemini run."""
    _record(ctx, reason)
    if caller_is_gemini():
        raise RuntimeError(reason)


def refuse_uninspectable(ctx: ToolContext, operation: str) -> None:
    """Handle an operation whose effect on the tree cannot be checked beforehand.

    Raises:
        RuntimeError: For a Gemini caller, whenever a Gemini run is concerned.
    """
    if _gemini_workdir(ctx) is None:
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
    workdir = _gemini_workdir(ctx)
    if workdir is None:
        return
    if not caller_is_gemini() and not _same_tree(Path(cwd), workdir):
        return
    root = repository_root(workdir)
    names = _commit_tree_names(cwd, commit)
    reason: str | None
    if root is None or names is None:
        reason = (
            f"{REFUSAL_PREFIX} the tree of {commit} could not be checked for files the "
            "Gemini CLI would load as its own instructions or configuration"
        )
    else:
        try:
            workdir_rel: str | None = workdir.resolve().relative_to(root).as_posix()
        except (OSError, ValueError):
            workdir_rel = None
        if workdir_rel is None:
            reason = f"{REFUSAL_PREFIX} the working directory lies outside its repository"
        else:
            reason = names_refusal(names, "" if workdir_rel == "." else workdir_rel)
            if reason is None:
                reason = tree_refusal(workdir, Path(ctx.tmpdir))
    if reason is not None:
        _decide(ctx, reason)


def refuse_checkout_into_tree(ctx: ToolContext, target: Path) -> None:
    """Check a clone into ``target`` when it lies in the tree the Gemini CLI runs in.

    Raises:
        RuntimeError: For a Gemini caller, when ``target`` is inside that tree.
    """
    workdir = _gemini_workdir(ctx)
    if workdir is None:
        return
    root = repository_root(workdir) or workdir
    try:
        target.resolve().relative_to(root.resolve())
    except ValueError:
        return
    except OSError:
        pass
    _decide(
        ctx,
        f"{REFUSAL_PREFIX} a repository cloned inside the tree the Gemini CLI runs in "
        "cannot be checked beforehand for files the CLI would load as its own instructions",
    )
