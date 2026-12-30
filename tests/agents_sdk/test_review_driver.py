"""Exercise the actual SDK runner, HTTP MCP server and reviewer protocol without spending credit."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from unittest.mock import Mock

import pytest

from mergecraft.agents import resolve_agent
from mergecraft.agents.gates import subagent_denied_tool_names
from mergecraft.agents.shared import AgentRunContext, ResolvedInstructions
from mergecraft.mcp.context_factory import minimal_tool_context
from mergecraft.mcp.server import start_mcp_http_server
from mergecraft.mcp.verdict import establish_offline_review_scope

if TYPE_CHECKING:
    from pathlib import Path

pytest.importorskip("agents")


@pytest.mark.asyncio
async def test_sdk_records_diff_and_mediated_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx2 as httpx
    from openai import AsyncOpenAI

    from mergecraft.agents_sdk import driver

    tools_seen: list[set[str]] = []
    calls = iter(
        [
            ("select_mode", {"mode": "Review"}),
            ("read_review_diff", {"first_line": 1, "lines": 10}),
            ("mergecraft-verifier", {"input": "Check the change"}),
            ("git", {"command": "status"}),
            None,
            None,
            (
                "submit_review_verdict",
                {"verdict": "approve", "summary": "Reviewed", "findings": []},
            ),
            None,
        ]
    )

    def complete(request: httpx.Request) -> httpx.Response:
        packet = json.loads(request.content)
        tools_seen.append({tool["function"]["name"] for tool in packet["tools"]})
        call = next(calls)
        msg: dict[str, Any] = {"role": "assistant", "content": "Finished review"}
        if call:
            msg.update(
                content=None,
                tool_calls=[
                    {
                        "id": f"call_{len(tools_seen)}",
                        "type": "function",
                        "function": {"name": call[0], "arguments": json.dumps(call[1])},
                    }
                ],
            )
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-demo",
                "object": "chat.completion",
                "created": 1,
                "model": packet["model"],
                "choices": [
                    {"index": 0, "message": msg, "finish_reason": "tool_calls" if call else "stop"}
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13},
            },
        )

    def fake_client(**kwargs: Any) -> AsyncOpenAI:
        return AsyncOpenAI(
            **kwargs, http_client=httpx.AsyncClient(transport=httpx.MockTransport(complete))
        )

    monkeypatch.setattr(driver, "AsyncOpenAI", fake_client)
    monkeypatch.setenv("OPENAI_API_KEY", "unused-offline-test")
    tool_context = minimal_tool_context(str(tmp_path))
    tool_context.agent_id = "agents-sdk"
    patch = tmp_path / "patch.diff"
    patch.write_text("+changed line\n", encoding="utf-8")
    establish_offline_review_scope(tool_context.tool_state, diff_path=str(patch))
    url, stop = start_mcp_http_server(tool_context)
    ctx = AgentRunContext(
        payload={"shell": "disabled"},
        mcp_server_url=url,
        tmpdir=str(tmp_path),
        tool_state=tool_context.tool_state,
        mcp_auth_token=tool_context.mcp_auth_token,
        subagent_denied_tools=subagent_denied_tool_names(tool_context),
        resolved_model="openai/gpt-4o-mini",
        instructions=ResolvedInstructions(system="Review", user="Read this diff"),
    )
    try:
        result = await resolve_agent("agents-sdk").run(ctx)
    finally:
        stop()
    assert result.success, result.error
    assert result.output == "Finished review"
    assert result.usage is not None
    assert (result.usage.input_tokens, result.usage.output_tokens) == (80, 24)
    assert ctx.stream_charges.input_tokens == 80
    assert {
        "read_review_diff",
        "git",
        "submit_review_verdict",
        "mergecraft-verifier",
    } <= tools_seen[0]
    assert "run_workspace_check" not in tools_seen[0]
    assert result.terminal_submission_received
    assert "submit_review_verdict" not in tools_seen[3]
    assert "mergecraft-verifier" not in tools_seen[3]
    assert [row.tool for row in ctx.tool_state.tool_calls][-1] == "submit_review_verdict"
    assert any(row.diff_read_path for row in ctx.tool_state.tool_calls)


@pytest.mark.asyncio
async def test_workspace_check_records_isolation_and_command_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agents.tool_context import ToolContext

    from mergecraft.agents_sdk import workspace
    from mergecraft.analyzers.sandbox import SandboxContext, SandboxPlan
    from mergecraft.review_checks import StaticCheck, StaticCheckOutcome

    state = minimal_tool_context(str(tmp_path)).tool_state
    ctx = AgentRunContext(
        payload={"shell": "restricted"},
        mcp_server_url="",
        tmpdir=str(tmp_path),
        subagent_denied_tools=(),
        instructions=None,
        tool_state=state,
    )
    check = next(
        t for t in workspace.workspace_tools(ctx, primary=True) if t.name == "run_workspace_check"
    )
    assert check.name not in {t.name for t in workspace.workspace_tools(ctx, primary=False)}
    args = json.dumps({"command": "pytest -q"})
    invocation = ToolContext(
        context=None, tool_call_id="1", tool_name=check.name, tool_arguments=args
    )
    sandbox = Mock(spec=SandboxContext)
    plan = Mock(
        side_effect=[
            SandboxPlan(False, skip_reason="Isolation unavailable"),
            SandboxPlan(True, context=sandbox),
        ]
    )
    execute = Mock(
        return_value=[StaticCheckOutcome("sdk-check", "pytest -q", "failed", "1 test failed", 1)]
    )
    monkeypatch.setattr(workspace, "plan_sandbox", plan)
    monkeypatch.setattr(workspace, "run_checks", execute)

    assert await check.on_invoke_tool(invocation, args) == "Isolation unavailable"
    execute.assert_not_called()
    unavailable = state.tool_calls[-1]
    assert (unavailable.ok, unavailable.outcome_ok, unavailable.failure_class) == (
        False,
        False,
        "environment",
    )

    assert await check.on_invoke_tool(invocation, args) == "failed: 1 test failed"
    assert plan.call_args.kwargs["copy_on_write_repo"] is True
    execute.assert_called_once_with(
        [StaticCheck("sdk-check", ("pytest", "-q"))],
        root=tmp_path,
        tier="untrusted",
        sandbox_context=sandbox,
    )
    failed = state.tool_calls[-1]
    assert (failed.ok, failed.outcome_ok) == (True, False)


@pytest.mark.asyncio
async def test_bound_primary_diff_read_keeps_exact_rows(tmp_path: Path) -> None:
    from agents.tool_context import ToolContext
    from tests.support.policy_fixtures import commit_all, git, init_git_repo

    from mergecraft.agents_sdk.workspace import workspace_tools
    from mergecraft.mcp.tool_state import primary_repo_state

    repo = init_git_repo(tmp_path / "checkout")
    (repo / "app.py").write_text("before\n")
    commit_all(repo, "base")
    (repo / "app.py").write_text("  first  \n  second\t\n")
    commit = commit_all(repo, "review")
    patch = tmp_path / "scope.diff"
    text = git(repo, "diff", "HEAD^", "HEAD", "--", "app.py")
    patch.write_text(text)
    state = minimal_tool_context(str(repo)).tool_state
    primary = primary_repo_state(state)
    primary.checkout_sha = commit
    primary.diff_path = str(patch)
    state.coverage.delivered_diffs[str(patch)] = text
    ctx = AgentRunContext(
        payload={"shell": "disabled"},
        mcp_server_url="",
        tmpdir=str(tmp_path),
        subagent_denied_tools=(),
        instructions=None,
        tool_state=state,
    )
    tool = next(t for t in workspace_tools(ctx, primary=True) if t.name == "read_review_diff")
    first = text.split("\n").index("+  first  ") + 1
    args = json.dumps({"first_line": first, "lines": 2})
    invocation = ToolContext(
        context=None, tool_call_id="1", tool_name=tool.name, tool_arguments=args
    )
    shown = await tool.on_invoke_tool(invocation, args)
    assert f"{first}: +  first  \n" in shown
    assert state.tool_calls[-1].diff_read == (first, first + 1)
