"""The MCP server thread sees the review context of the code that started it.

Tool spans closed on the server thread follow the run's content-capture level,
so the thread has to observe the same bound review context as its starter. The
tests start the real HTTP server, make one ``tools/call`` over loopback and read
the spans the JSONL sink wrote.
"""

from __future__ import annotations

import contextvars
import hashlib
import json
from typing import TYPE_CHECKING, Any
from urllib.request import Request, urlopen

import pytest
import uvicorn
from tests.support.tool_context import make_tool_context

from mergecraft.mcp.context import PayloadEvent, ResolvedPayload
from mergecraft.mcp.server import _serve_in_thread, start_mcp_http_server
from mergecraft.tracing.review_context import ReviewContext, bind_review_context
from mergecraft.tracing.sinks import read_jsonl_events
from mergecraft.tracing.tool_payload import TOOL_PAYLOAD_ATTRS

if TYPE_CHECKING:
    from pathlib import Path

_VALUE = "output-value-4b7e"


@pytest.fixture
def trace_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Enable the JSONL sink in a scratch directory."""
    directory = tmp_path / "traces"
    monkeypatch.setenv("MERGECRAFT_TRACING", "true")
    monkeypatch.setenv("MERGECRAFT_TRACING_TO", "local_files")
    monkeypatch.setenv("MERGECRAFT_TRACE_DIR", str(directory))
    for key in ("MERGECRAFT_TRACING_CONTENT", "MERGECRAFT_TRACING_EXPORT_UNTRUSTED_CONTENT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)
    return directory


def _set_output_span(tmp_path: Path, trace_dir: Path) -> dict[str, Any]:
    """Call ``set_output`` on a freshly started server and return its tool span."""
    ctx = make_tool_context(
        tmp_path,
        trust_tier="untrusted",
        payload=ResolvedPayload(event=PayloadEvent(trigger="unknown"), shell="restricted"),
    )
    url, stop = start_mcp_http_server(ctx)
    try:
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "set_output", "arguments": {"value": _VALUE}},
            }
        ).encode()
        request = Request(
            url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {ctx.mcp_orchestrator_auth_token}",
            },
            method="POST",
        )
        with urlopen(request, timeout=10) as response:
            reply = json.loads(response.read().decode())
    finally:
        stop()
    assert "error" not in reply
    assert ctx.tool_state.output == _VALUE
    events = [
        event for path in sorted(trace_dir.glob("*.jsonl")) for event in read_jsonl_events(path)
    ]
    (span,) = [event for event in events if event["kind"] == "tool.call"]
    return span


def test_untrusted_run_reduces_server_tool_payloads(tmp_path: Path, trace_dir: Path) -> None:
    with bind_review_context(ReviewContext(source="action", trust_tier="untrusted")):
        span = _set_output_span(tmp_path, trace_dir)

    attrs = span["attrs"]
    assert attrs["review.trust_tier"] == "untrusted"
    assert not set(TOOL_PAYLOAD_ATTRS) & set(attrs)
    assert _VALUE not in json.dumps(span)
    arguments = json.dumps({"value": _VALUE}, sort_keys=True).encode()
    assert attrs["tool.arguments.sha256"] == hashlib.sha256(arguments).hexdigest()
    assert attrs["tool.arguments.bytes"] == len(arguments)


def test_trusted_run_keeps_server_tool_payloads(tmp_path: Path, trace_dir: Path) -> None:
    with bind_review_context(ReviewContext(source="action", trust_tier="trusted")):
        span = _set_output_span(tmp_path, trace_dir)

    attrs = span["attrs"]
    assert attrs["review.trust_tier"] == "trusted"
    assert attrs["tool.arguments"] == {"value": _VALUE}


def test_server_started_without_a_review_context_reduces_tool_payloads(
    tmp_path: Path, trace_dir: Path
) -> None:
    span = _set_output_span(tmp_path, trace_dir)

    attrs = span["attrs"]
    assert "review.trust_tier" not in attrs
    assert not set(TOOL_PAYLOAD_ATTRS) & set(attrs)
    assert _VALUE not in json.dumps(span)
    assert isinstance(attrs["tool.arguments.bytes"], int)


def test_server_thread_runs_in_a_copy_of_the_starting_context() -> None:
    marker: contextvars.ContextVar[str] = contextvars.ContextVar("server_thread_marker")
    seen: list[str] = []

    async def app(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "lifespan":
            return
        message = await receive()
        seen.append(marker.get("unset"))
        await send({"type": message["type"] + ".complete"})

    marker.set("bound-before-start")
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", lifespan="on")
    server, thread, _loop = _serve_in_thread(config, thread_name="context-copy-test")
    marker.set("rebound-after-start")
    server.should_exit = True
    thread.join(timeout=10)

    assert not thread.is_alive()
    assert seen[:1] == ["bound-before-start"]
