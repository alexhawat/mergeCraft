"""Exercise the actual SDK runner, HTTP MCP server and reviewer protocol without spending credit."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from openai import AsyncOpenAI

from mergecraft.agents import resolve_agent
from mergecraft.agents.gates import subagent_denied_tool_names
from mergecraft.agents.shared import AgentRunContext, ResolvedInstructions
from mergecraft.mcp.context_factory import minimal_tool_context
from mergecraft.mcp.server import start_mcp_http_server
from mergecraft.mcp.tool_state import primary_repo_state

if TYPE_CHECKING:
    from pathlib import Path

pytest.importorskip("agents")


@pytest.mark.asyncio
async def test_sdk_records_diff_and_mediated_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.agents_sdk import driver

    tools_seen: list[set[str]] = []
    calls = iter(
        [("read_review_diff", {"first_line": 1, "lines": 10}), ("git", {"command": "status"}), None]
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
    primary_repo_state(tool_context.tool_state).diff_path = str(patch)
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
    assert (result.usage.input_tokens, result.usage.output_tokens) == (30, 9)
    assert ctx.stream_charges.input_tokens == 30
    assert {
        "read_review_diff",
        "git",
        "submit_review_verdict",
        "mergecraft-verifier",
    } <= tools_seen[0]
    assert "run_workspace_check" not in tools_seen[0]
    assert [row.tool for row in ctx.tool_state.tool_calls][-1] == "git"
    assert any(row.diff_read_path for row in ctx.tool_state.tool_calls)
