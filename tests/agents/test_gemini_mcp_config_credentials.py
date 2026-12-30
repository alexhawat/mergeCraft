"""The Gemini run's settings name the MCP bearer's env var instead of holding it.

``.gemini/settings.json`` writes ``Authorization: Bearer ${MERGECRAFT_MCP_TOKEN}``;
the Gemini CLI resolves ``${VAR}`` in settings strings at load (pinned against
the real CLI in ``test_header_reference_expands_in_the_real_cli``). The value
rides only the child environment.
"""

from __future__ import annotations

import contextlib
import http.server
import json
import os
import shutil
import stat
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from tests.support.waiting import wait_until

from mergecraft.agents import cli_runner, gemini
from mergecraft.agents.shared import AgentRunContext, ResolvedInstructions
from mergecraft.config.env import McpEnv
from mergecraft.mcp.context import PayloadEvent, ResolvedPayload
from mergecraft.mcp.endpoints import GEMINI_CALLER_HEADER
from mergecraft.mcp.tool_state import init_tool_state
from mergecraft.types import MERGECRAFT_MCP_NAME
from mergecraft.utils.process_group import kill_process_group

_MCP_TOKEN = "mcp-token-placeholder-7b1c"
_TOKEN_ENV = str(McpEnv.model_fields["mcp_token"].validation_alias)
_REFERENCE = f"Bearer ${{{_TOKEN_ENV}}}"


def _ctx(tmp_path: Path, *, token: str = _MCP_TOKEN, url: str = "http://127.0.0.1:0/mcp") -> Any:
    """A run whose temp dir and checkout are separate directories under *tmp_path*."""
    run_dir = tmp_path / "run"
    checkout = tmp_path / "checkout"
    run_dir.mkdir(exist_ok=True)
    checkout.mkdir(exist_ok=True)
    return AgentRunContext(
        payload=ResolvedPayload(event=PayloadEvent(trigger="pull_request")),
        mcp_server_url=url,
        tmpdir=str(run_dir),
        subagent_denied_tools=(),
        instructions=ResolvedInstructions(user="review this diff"),
        tool_state=init_tool_state(owner="acme", name="demo", dir=str(checkout)),
        mcp_auth_token=token,
        resolved_model="google/gemini-2.5-pro",
    )


def _server_entry(config_path: str) -> dict[str, Any]:
    settings = json.loads(Path(config_path).read_text(encoding="utf-8"))
    return settings["mcpServers"][MERGECRAFT_MCP_NAME]


def test_settings_name_the_bearer_env_var(tmp_path: Path) -> None:
    path = gemini.write_mcp_config(_ctx(tmp_path))

    assert _MCP_TOKEN not in Path(path).read_text(encoding="utf-8")
    assert _server_entry(path)["headers"] == {
        "Authorization": _REFERENCE,
        GEMINI_CALLER_HEADER: "1",
    }


def test_settings_without_a_token_have_no_authorization(tmp_path: Path) -> None:
    path = gemini.write_mcp_config(_ctx(tmp_path, token=""))

    assert _server_entry(path)["headers"] == {GEMINI_CALLER_HEADER: "1"}


def test_settings_file_is_owner_only(tmp_path: Path) -> None:
    old_umask = os.umask(0)
    try:
        path = Path(gemini.write_mcp_config(_ctx(tmp_path)))
    finally:
        os.umask(old_umask)

    assert stat.S_IMODE(path.stat().st_mode) == 0o600


class _EmptyProcess:
    def __init__(self) -> None:
        self.stdout = iter(())
        self.stderr = type("_R", (), {"read": staticmethod(lambda: "")})()
        self.pid = 4242

    def wait(self, timeout: float | None = None) -> int:
        return 0

    def poll(self) -> int:
        return 0


def _launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, token: str = _MCP_TOKEN
) -> tuple[Any, dict[str, str]]:
    """Run the driver's real spawn path with the process stubbed; return ctx and child env."""
    seen: list[dict[str, str]] = []

    def _spawn(cmd: list[str], *, env: dict[str, str], **_k: Any) -> _EmptyProcess:
        seen.append(dict(env))
        return _EmptyProcess()

    monkeypatch.setattr(cli_runner, "spawn_agent_cli", _spawn)
    monkeypatch.setattr(
        cli_runner, "track_process_group", lambda *_a, **_k: contextlib.nullcontext()
    )
    monkeypatch.setattr(cli_runner, "wait_or_kill_process_group", lambda proc, timeout: proc.wait())

    ctx = _ctx(tmp_path, token=token)
    gemini._run_gemini_once(
        cli="/usr/bin/gemini",
        prompt="review this diff",
        ctx=ctx,
        mcp_config=gemini.write_mcp_config(ctx),
    )
    assert len(seen) == 1, "driver did not spawn the CLI exactly once"
    return ctx, seen[0]


def test_no_file_of_a_launched_run_holds_the_bearer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, _env = _launch(tmp_path, monkeypatch)

    run_dir = Path(ctx.tmpdir)
    written = sorted(path for path in run_dir.rglob("*") if path.is_file())
    holding_token = [
        path.relative_to(run_dir).as_posix()
        for path in written
        if _MCP_TOKEN in path.read_text(encoding="utf-8", errors="replace")
    ]
    assert [path.relative_to(run_dir).as_posix() for path in written] == [".gemini/settings.json"]
    assert holding_token == []


def test_child_env_carries_the_bearer_the_settings_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(_TOKEN_ENV, raising=False)

    _run, env = _launch(tmp_path, monkeypatch)

    assert env[_TOKEN_ENV] == _MCP_TOKEN


def test_child_env_has_no_bearer_variable_without_a_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(_TOKEN_ENV, raising=False)

    _run, env = _launch(tmp_path, monkeypatch, token="")

    assert _TOKEN_ENV not in env


# ── the real CLI expands the reference ───────────────────────────────────────


class _HeaderLog(http.server.BaseHTTPRequestHandler):
    seen: list[tuple[str, str | None]] = []  # noqa: RUF012 — per-test reset below
    mcp_called: threading.Event = threading.Event()

    def _record(self) -> None:
        length = int(self.headers.get("content-length") or 0)
        if length:
            self.rfile.read(length)
        # Only the MCP route's header is kept; the model route gets an error.
        on_mcp = self.path.startswith("/mcp")
        self.seen.append((self.path, self.headers.get("Authorization") if on_mcp else None))
        self.send_response(401 if on_mcp else 500)
        self.end_headers()
        if on_mcp:
            self.mcp_called.set()

    do_GET = do_POST = do_DELETE = _record

    def log_message(self, *_args: object) -> None:
        return


@pytest.mark.integration
@pytest.mark.skipif(sys.platform == "win32", reason="POSIX CLI")
@pytest.mark.skipif(shutil.which("gemini") is None, reason="gemini CLI not installed")
def test_header_reference_expands_in_the_real_cli(tmp_path: Path) -> None:
    """The Gemini CLI resolves ``${VAR}`` in an MCP server header of its settings.

    The proxy variables point at the same local server, which answers no
    ``CONNECT``, so no request leaves the machine.
    """
    cli = shutil.which("gemini")
    assert cli is not None
    _HeaderLog.seen = []
    _HeaderLog.mcp_called = threading.Event()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _HeaderLog)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    ctx = _ctx(tmp_path, url=f"{base}/mcp")
    gemini.write_mcp_config(ctx)
    env = {
        "HOME": ctx.tmpdir,
        "PATH": os.environ.get("PATH", ""),
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        "GEMINI_API_KEY": "placeholder-not-a-key",
        **dict.fromkeys(("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"), base),
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
        _TOKEN_ENV: _MCP_TOKEN,
    }
    proc = subprocess.Popen(
        [cli, "-p", "x", "--output-format", "stream-json", gemini.GEMINI_TRUST_FLAG],
        cwd=tmp_path / "checkout",
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        called = wait_until(
            lambda: proc.poll() is not None or _HeaderLog.mcp_called.is_set(),
            timeout_s=90,
            interval_s=0.2,
        )
    finally:
        kill_process_group(proc.pid, grace_s=0)
        proc.wait(timeout=10)
        server.shutdown()

    assert called, "Gemini CLI neither exited nor called the MCP route"
    mcp_auth = {auth for path, auth in _HeaderLog.seen if path.startswith("/mcp")}
    assert mcp_auth == {f"Bearer {_MCP_TOKEN}"}
