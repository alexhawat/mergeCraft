"""Keep mergeCraft's own tools from bringing Gemini CLI context files into a running tree.

While a Gemini CLI run is in progress (``tool_state.gemini_tree_guard`` holds its
working directory), every tool that changes files in that tree first checks the
tree it is about to produce against the rule in
``mergecraft.context.cli_context_files``. A checkout checks the target commit's
tree (its file names, from git) and what stays on disk; a tool whose result
cannot be inspected beforehand is refused for the run. A refusal sticks on the
tool state (``gemini_tree_refusal``), so the Gemini run ends refused whatever the
model does next.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from mergecraft.context.cli_context_files import (
    REFUSAL_PREFIX,
    names_refusal,
    repository_root,
    tree_refusal,
)
from mergecraft.utils.git_hardening import git_argv, hardened_git_env

if TYPE_CHECKING:
    from mergecraft.mcp.context import ToolContext


def _record(ctx: ToolContext, reason: str) -> str:
    if not ctx.tool_state.gemini_tree_refusal:
        ctx.tool_state.gemini_tree_refusal = reason
    return reason


def gemini_run_active(ctx: ToolContext) -> bool:
    """Whether a Gemini CLI run is in progress on this tool state."""
    return bool(ctx.tool_state.gemini_tree_guard)


def refuse_uninspectable(ctx: ToolContext, operation: str) -> None:
    """Refuse an operation whose effect on the tree cannot be checked beforehand.

    Raises:
        RuntimeError: During a Gemini run, always.
    """
    if not gemini_run_active(ctx):
        return
    raise RuntimeError(
        _record(
            ctx,
            f"{REFUSAL_PREFIX} {operation} can change files in the tree the Gemini CLI runs "
            "in, and what it writes cannot be checked beforehand for files the CLI would "
            "load as its own instructions or configuration",
        )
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
    """Refuse a checkout of ``commit`` in ``cwd`` that would give the CLI such a file.

    Checks the commit's tree by name, then what is on disk now (untracked and
    ignored files stay through a checkout). A tree that cannot be listed is
    refused.

    Raises:
        RuntimeError: During a Gemini run, when the rule trips or the tree
            cannot be listed.
    """
    guard = ctx.tool_state.gemini_tree_guard
    if not guard:
        return
    workdir = Path(guard)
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
            workdir_rel = workdir.resolve().relative_to(root).as_posix()
        except (OSError, ValueError):
            workdir_rel = None
        if workdir_rel is None:
            reason = f"{REFUSAL_PREFIX} the working directory lies outside its repository"
        else:
            reason = names_refusal(names, "" if workdir_rel == "." else workdir_rel)
            if reason is None:
                reason = tree_refusal(workdir, Path(ctx.tmpdir))
    if reason is not None:
        raise RuntimeError(_record(ctx, reason))


def refuse_checkout_into_tree(ctx: ToolContext, target: Path) -> None:
    """Refuse a clone into ``target`` when it lies in the tree the CLI runs in.

    Raises:
        RuntimeError: During a Gemini run, when ``target`` is inside that tree.
    """
    guard = ctx.tool_state.gemini_tree_guard
    if not guard:
        return
    workdir = Path(guard)
    root = repository_root(workdir) or workdir
    try:
        target.resolve().relative_to(root.resolve())
    except ValueError:
        return
    except OSError:
        pass
    raise RuntimeError(
        _record(
            ctx,
            f"{REFUSAL_PREFIX} a repository cloned inside the tree the Gemini CLI runs in "
            "cannot be checked beforehand for files the CLI would load as its own instructions",
        )
    )
