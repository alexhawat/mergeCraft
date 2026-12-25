"""The Gemini CLI reaches its role's own MCP route with real tokens, marked as a Gemini caller.

The Gemini driver keeps the route, tool set and token its role always had (the
agent token on the reviewer route for the primary reviewer, a per-session token
for a roster secondary or a verifier) and adds the Gemini caller header beside
the token. These tests start the real server (``start_mcp_http_server``), write
the CLI's settings with the driver's own ``write_mcp_config``, and call the
server with exactly the headers the CLI is given: the settings name the token's
environment variable, and the driver's own child environment supplies the value,
as the CLI resolves it.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib import request as urlrequest
from urllib.error import HTTPError

import pytest
from tests.agents.conftest import make_agent_run_context
from tests.mcp.test_checkout import _ctx_for, _StubGitHub

import mergecraft.agents.gemini as gemini_mod
from mergecraft.mcp.endpoints import GEMINI_CALLER_HEADER, mcp_role_url
from mergecraft.mcp.server import start_mcp_http_server
from mergecraft.types import VERIFIER_AGENT_NAME

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture
def server(tmp_path: Path) -> Iterator[Any]:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    ctx = _ctx_for(repo, _StubGitHub(head_sha="0" * 40, reviews=[]), tmp_path, mode="Review")
    url, stop = start_mcp_http_server(ctx)
    try:
        yield ctx, url
    finally:
        stop()


# The CLI resolves ``${NAME}`` in a settings string from its environment.
_ENV_REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _cli_headers(tool_ctx: Any, url: str, token: str, tmp_path: Path) -> tuple[str, dict[str, str]]:
    """The URL and headers the driver writes for the CLI in this role."""
    home = tmp_path / f"home-{abs(hash((url, token)))}"
    home.mkdir()
    run_ctx = replace(
        make_agent_run_context(home, resolved_model=None),
        mcp_server_url=url,
        mcp_auth_token=token,
        tool_state=tool_ctx.tool_state,
    )
    settings = json.loads(Path(gemini_mod.write_mcp_config(run_ctx)).read_text(encoding="utf-8"))
    entry = settings["mcpServers"]["mergecraft"]
    child_env = gemini_mod._build_env(run_ctx)
    headers = {
        name: _ENV_REFERENCE.sub(lambda match: child_env[match.group(1)], value)
        for name, value in entry["headers"].items()
    }
    return entry["httpUrl"], headers


def _post(url: str, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, Any]:
    data = json.dumps(body).encode()
    req = urlrequest.Request(
        url, data=data, headers={**headers, "content-type": "application/json"}, method="POST"
    )
    try:
        with urlrequest.urlopen(req, timeout=30) as response:
            return response.status, json.loads(response.read() or b"null")
    except HTTPError as exc:
        return exc.code, None


def _tools(url: str, headers: dict[str, str]) -> tuple[int, list[str]]:
    status, payload = _post(url, headers, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    names = sorted(t["name"] for t in payload["result"]["tools"]) if status == 200 else []
    return status, names


def _call(url: str, headers: dict[str, str], name: str) -> Any:
    status, payload = _post(
        url,
        headers,
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": name, "arguments": {}},
        },
    )
    assert status == 200
    return payload


def _roles(tool_ctx: Any, url: str) -> dict[str, tuple[str, str]]:
    return {
        "primary-reviewer": (mcp_role_url(url, None), tool_ctx.mcp_auth_token),
        "roster-secondary": (mcp_role_url(url, None), tool_ctx.reviewer_sessions.issue()),
        "verifier": (mcp_role_url(url, VERIFIER_AGENT_NAME), tool_ctx.reviewer_sessions.issue()),
    }


@pytest.mark.parametrize("role", ["primary-reviewer", "roster-secondary", "verifier"])
def test_each_role_gets_its_routes_tools_with_the_binding_in_effect(
    role: str, server: Any, tmp_path: Path
) -> None:
    tool_ctx, url = server
    role_url, token = _roles(tool_ctx, url)[role]
    cli_url, headers = _cli_headers(tool_ctx, role_url, token, tmp_path)
    plain = {k: v for k, v in headers.items() if k != GEMINI_CALLER_HEADER}

    assert cli_url == role_url
    assert headers["Authorization"] == f"Bearer {token}"
    assert headers[GEMINI_CALLER_HEADER] == "1"
    status, gemini_tools = _tools(cli_url, headers)
    plain_status, plain_tools = _tools(cli_url, plain)
    assert status == plain_status == 200
    assert gemini_tools == plain_tools
    assert "checkout_pr" in gemini_tools or role == "verifier"
    assert "shell" not in gemini_tools

    # The binding: once the run's Gemini refusal is set, the marked calls are
    # refused and the same call without the marker is not.
    tool_ctx.tool_state.gemini_tree_refusal = "gemini run refused: probe"
    probe = gemini_tools[0]
    refused = _call(cli_url, headers, probe)
    plain_result = _call(cli_url, plain, probe)
    assert refused["result"]["isError"] is True
    assert "gemini run refused: probe" in refused["result"]["content"][0]["text"]
    assert "gemini run refused: probe" not in json.dumps(plain_result)


def test_a_role_token_is_not_accepted_on_another_roles_route(server: Any, tmp_path: Path) -> None:
    tool_ctx, url = server
    session = tool_ctx.reviewer_sessions.issue()
    for token in (tool_ctx.mcp_auth_token, session):
        _cli_url, headers = _cli_headers(tool_ctx, url, token, tmp_path)
        status, _tools_listed = _tools(url, headers)
        assert status == 401, "the orchestrator route takes neither agent nor session tokens"


def test_a_revoked_session_token_is_refused(server: Any, tmp_path: Path) -> None:
    tool_ctx, url = server
    session = tool_ctx.reviewer_sessions.issue()
    role_url = mcp_role_url(url, None)
    cli_url, headers = _cli_headers(tool_ctx, role_url, session, tmp_path)
    assert _tools(cli_url, headers)[0] == 200

    tool_ctx.reviewer_sessions.revoke(session)

    assert _tools(cli_url, headers)[0] == 401
