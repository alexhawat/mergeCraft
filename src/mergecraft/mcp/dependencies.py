"""Dependency installation tools."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from mergecraft.mcp.shared import EMPTY_SCHEMA, ToolClass, execute, tool
from mergecraft.mcp.tool_state import DependencyInstallationState
from mergecraft.modes._api_only_scope import API_ONLY_SCOPE, API_ONLY_SCOPE_GUIDANCE
from mergecraft.prep import (
    PrepOptions,
    PrepResult,
    PrepRun,
    is_prep_install_failure,
    run_prep_phase,
)

if TYPE_CHECKING:
    from mergecraft.mcp.context import ToolContext
    from mergecraft.mcp.shared import ToolSpec


def _format_prep_results(results: list[PrepResult], *, scope_notice: str | None = None) -> str:
    if not results:
        body = (
            "No supported language detected in this repository "
            "(checked for package.json, requirements.txt, pyproject.toml, etc.).\n\n"
            "Inspect the repository structure to determine how dependencies should be "
            "installed, then use shell to install them."
        )
    else:
        lines: list[str] = []
        for result in results:
            if result.language == "unknown":
                continue
            lang = "Node.js" if result.language == "node" else "Python"
            if result.dependencies_installed:
                lines.append(
                    f"{lang} dependencies installed successfully via {result.package_manager}."
                )
            elif result.skipped:
                reason = result.issues[0] if result.issues else "skipped by policy"
                lines.append(f"{lang} dependency installation skipped: {reason}")
            else:
                err = "\n".join(result.issues) if result.issues else "unknown error"
                lines.append(f"{lang} dependency installation failed.\n\nError:\n{err}")
        body = "\n\n".join(lines) if lines else _format_prep_results([], scope_notice=scope_notice)
    if scope_notice:
        return f"{scope_notice}\n\n{body}"
    return body


def _prep_scope_notice(ctx: ToolContext) -> str | None:
    if ctx.tool_state.review_scope == API_ONLY_SCOPE:
        return API_ONLY_SCOPE_GUIDANCE
    return None


def start_installation(ctx: ToolContext) -> None:
    if ctx.tool_state.dependency_installation is not None:
        return
    # An install writes into the checkout; during a Gemini CLI run what it
    # writes cannot be checked beforehand. It registers first and decides on
    # the guards seen at registration; it stays registered until it ends, so
    # a Gemini run that starts meanwhile waits for it before its check.
    from mergecraft.mcp.gemini_tree_guard import (
        begin_in_place,
        end_in_place,
        refuse_uninspectable,
    )

    guards = begin_in_place(ctx)
    try:
        refuse_uninspectable(ctx, "dependency installation", guards)
        # The agent works in this checkout while prep runs, so prep never restores
        # files after its install (it could revert the agent's edits).
        options = PrepOptions(
            ignore_scripts=ctx.trust_tier == "untrusted" or ctx.payload.shell == "disabled",
            agent_owned_tree=True,
            local_review=ctx.local_review,
        )
        task = asyncio.ensure_future(run_prep_phase(options))
    except BaseException:
        end_in_place(ctx)
        raise
    task.add_done_callback(lambda _task: end_in_place(ctx))
    # ``PrepRun`` is awaitable from any loop: the MCP tools below run on the
    # server's own loop, not the loop that started the install.
    ctx.tool_state.dependency_installation = DependencyInstallationState(
        status="in_progress",
        promise=PrepRun(task),
        results=None,
    )

    def _done(task: asyncio.Future[list[PrepResult]]) -> None:
        state = ctx.tool_state.dependency_installation
        if state is None:
            return
        if task.cancelled():
            state.status = "failed"
            return
        try:
            results = task.result()
            # W6.1 — surface install failure on the state; ``main()`` maps
            # ``status="failed"`` to ``RunOutcome.inconclusive`` (not silent
            # continue). The MCP tools still return the formatted summary so
            # the agent can see the reason.
            has_failure = any(is_prep_install_failure(r) for r in results)
            state.status = "failed" if has_failure else "completed"
            state.results = results
        except Exception:
            state.status = "failed"

    task.add_done_callback(_done)


def start_dependency_installation_tool(ctx: ToolContext) -> ToolSpec:
    async def _run(_params: dict[str, Any]) -> dict[str, str]:
        state = ctx.tool_state.dependency_installation
        if state and state.status in {"completed", "failed"}:
            return {
                "status": state.status,
                "message": "Dependency installation already completed.",
                "summary": _format_prep_results(
                    state.results or [], scope_notice=_prep_scope_notice(ctx)
                ),
            }
        if state and state.status == "in_progress":
            return {
                "status": "in_progress",
                "message": (
                    "Dependency installation is already in progress. "
                    "Call await_dependency_installation when you need to use them."
                ),
            }
        start_installation(ctx)
        return {
            "status": "started",
            "message": (
                "Dependency installation started in background. Continue with other "
                "tasks and call await_dependency_installation when you need dependencies."
            ),
        }

    return tool(
        name="start_dependency_installation",
        tool_class=ToolClass.ANALYSIS,
        mutates=True,
        description=(
            "Start installing project dependencies in the background. Non-blocking and idempotent."
        ),
        input_schema=EMPTY_SCHEMA,
        execute=execute(_run, "start_dependency_installation"),
    )


def await_dependency_installation_tool(ctx: ToolContext) -> ToolSpec:
    async def _run(_params: dict[str, Any]) -> dict[str, str]:
        if ctx.tool_state.dependency_installation is None:
            start_installation(ctx)
        state = ctx.tool_state.dependency_installation
        if state is None:
            msg = "failed to initialize dependency installation state"
            raise RuntimeError(msg)
        if state.status in {"completed", "failed"}:
            return {
                "status": state.status,
                "message": _format_prep_results(
                    state.results or [], scope_notice=_prep_scope_notice(ctx)
                ),
            }
        if state.promise is None:
            msg = "dependency installation state is corrupted - no promise found"
            raise RuntimeError(msg)
        results = await state.promise
        return {
            "status": state.status,
            "message": _format_prep_results(results, scope_notice=_prep_scope_notice(ctx)),
        }

    return tool(
        name="await_dependency_installation",
        tool_class=ToolClass.ANALYSIS,
        description=(
            "Wait for dependency installation to complete and get the results. "
            "Auto-starts if not yet started."
        ),
        input_schema=EMPTY_SCHEMA,
        execute=execute(_run, "await_dependency_installation"),
    )
