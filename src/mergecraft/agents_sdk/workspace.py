"""Native SDK tools for reading the review diff and running isolated checks."""

from __future__ import annotations

import asyncio
import shlex
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from agents import FunctionTool, function_tool
from mergecraft.agents.shared import payload_shell_mode
from mergecraft.analyzers.run import MAX_OUTPUT_CHARS
from mergecraft.analyzers.sandbox import plan_sandbox
from mergecraft.evidence.trajectory import record_driver_exec, record_driver_read, record_tool_call
from mergecraft.mcp.tool_state import primary_repo_state
from mergecraft.review_checks import StaticCheck, run_checks

if TYPE_CHECKING:
    from mergecraft.agents.shared import AgentRunContext


def workspace_tools(ctx: AgentRunContext, *, primary: bool) -> list[FunctionTool]:
    @function_tool
    async def read_review_diff(first_line: int = 1, lines: int = 120) -> str:
        """Read numbered lines of the authoritative diff. Use the git tool to read tracked files."""
        repo = primary_repo_state(ctx.tool_state)
        path = (
            repo.incremental_diff_path
            if ctx.tool_state.selected_mode == "IncrementalReview"
            else None
        )
        path = path or repo.diff_path
        if not path or first_line < 1 or not 1 <= lines <= 200:
            return "Diff unavailable or invalid line range (1-200 lines per call)."

        def excerpt() -> tuple[list[str], bool]:
            from itertools import islice

            with Path(path).open(encoding="utf-8", errors="replace", newline="\n") as handle:
                rows = list(islice(handle, first_line - 1, first_line - 1 + lines))
            return [line[:2000].removesuffix("\n") for line in rows], any(
                len(line) > 2000 for line in rows
            )

        rows, truncated = await asyncio.to_thread(excerpt)
        # A specialist reading the patch cannot fulfill the primary reviewer's coverage.
        if primary and rows and not truncated:
            record_driver_read(
                ctx.tool_state,
                path=path,
                span=(first_line, first_line + len(rows) - 1),
                returned=rows,
            )
        return "".join(f"{n}: {row}\n" for n, row in enumerate(rows, first_line))

    @function_tool
    async def run_workspace_check(command: str) -> str:
        """Run a verification command inside an isolated disposable checkout and return its output."""
        arguments = {"command": command}
        root = Path(primary_repo_state(ctx.tool_state).dir)
        if payload_shell_mode(ctx) == "disabled":
            record_driver_exec(ctx.tool_state, command=command, declined=True)
            return "Shell disabled by review policy."
        argv = shlex.split(command)
        if not argv:
            return "A command is required."
        with tempfile.TemporaryDirectory(prefix="sdk-check-", dir=ctx.tmpdir) as scratch:
            plan = await asyncio.to_thread(
                plan_sandbox,
                repo_root=root,
                scratch_dir=Path(scratch),
                tier="untrusted",
                copy_on_write_repo=True,
            )
            if not plan.can_run or plan.context is None:
                reason = plan.skip_reason or "Sandbox unavailable"
                record_tool_call(
                    ctx.tool_state,
                    tool="shell",
                    arguments=arguments,
                    ok=False,
                    outcome_ok=False,
                    error=reason,
                    failure_class="environment",
                )
                return reason
            check = StaticCheck("sdk-check", tuple(argv))
            (outcome,) = await asyncio.to_thread(
                run_checks, [check], root=root, tier="untrusted", sandbox_context=plan.context
            )
        record_driver_exec(
            ctx.tool_state,
            command=command,
            exit_code=outcome.exit_code,
            failed=not outcome.passed,
            output=outcome.output,
            timed_out=outcome.status == "timed_out",
            output_cut=len(outcome.output) > MAX_OUTPUT_CHARS,
        )
        return f"{outcome.status}: {outcome.output}"

    return (
        [read_review_diff, run_workspace_check]
        if primary and payload_shell_mode(ctx) != "disabled"
        else [read_review_diff]
    )
