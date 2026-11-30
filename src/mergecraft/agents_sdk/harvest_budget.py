"""A single prepaid OpenAI request allowance shared by every child of a harvest."""

from __future__ import annotations

import json
import secrets
import sys
import threading
from contextlib import contextmanager
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from collections.abc import Iterator

from mergecraft.models import HARVEST_OPENAI_MODEL

# Standard text pricing: 128k input at $0.15/M plus 4096 output at $0.60/M < $0.022.
# Round up and keep the reservation even on an upstream error or lost response.
REQUEST_USD = Decimal("0.03")


def _text_request(body: dict[str, Any]) -> dict[str, Any]:
    if body.get("model") != HARVEST_OPENAI_MODEL or body.get("stream") or body.get("n", 1) != 1:
        raise ValueError("Unsupported harvest request")
    messages = body["messages"]
    if not isinstance(messages, list) or not messages:
        raise ValueError("Expected text messages")
    for message in messages:
        content = message.get("content")
        if isinstance(content, list):
            if not all(
                part.get("type") == "text" and isinstance(part.get("text"), str) for part in content
            ):
                raise ValueError("Only text content is supported")
        elif content is not None and not isinstance(content, str):
            raise ValueError("Only text content is supported")
        if set(message) - {"role", "content", "name", "tool_calls", "tool_call_id", "refusal"}:
            raise ValueError("Unsupported message fields")
    if any(tool.get("type") != "function" for tool in body.get("tools", [])):
        raise ValueError("Only local function tools are supported")
    optional: dict[str, Any] = {
        k: body[k]
        for k in ("tools", "tool_choice", "parallel_tool_calls", "temperature", "top_p")
        if k in body
    }
    return {
        **optional,
        "model": HARVEST_OPENAI_MODEL,
        "messages": messages,
        "max_completion_tokens": 4096,
        "service_tier": "default",
    }


@contextmanager
def budget_broker(
    cap: Decimal, key: str, *, transport: httpx.BaseTransport | None = None
) -> Iterator[dict[str, str]]:
    """Issue a loopback-only bearer to children. Only this process holds the billable key."""
    if not cap.is_finite() or cap < REQUEST_USD:
        raise ValueError("Budget must cover at least $0.03")
    token = "mc-harvest-" + secrets.token_urlsafe(32)
    lock = threading.Lock()
    remaining = cap

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass  # The batch summary and provider status are enough. Never log a request body.

        def do_POST(self) -> None:
            nonlocal remaining
            if self.path != "/v1/chat/completions" or not secrets.compare_digest(
                self.headers.get("Authorization", ""), f"Bearer {token}"
            ):
                self.send_error(403)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 4_000_000:
                    raise ValueError("Invalid request size")
                payload = _text_request(json.loads(self.rfile.read(size)))
            except (ValueError, KeyError, TypeError, AttributeError):
                self.send_error(400)
                return
            with lock:
                if remaining < REQUEST_USD:
                    self.send_error(402, "Harvest budget exhausted")
                    return
                remaining -= REQUEST_USD
            try:
                response = client.post(
                    "https://api.openai.com/v1/chat/completions",
                    json=payload,
                    headers={"Authorization": f"Bearer {key}"},
                )
            except httpx.HTTPError:
                self.send_error(502)
                return
            self.send_response(response.status_code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                response.content
                if response.is_success
                else b'{"error":{"message":"OpenAI harvest request failed"}}'
            )

    with (
        httpx.Client(transport=transport, timeout=180, follow_redirects=False) as client,
        ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server,
    ):
        server.daemon_threads = False
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            yield {
                "OPENAI_API_KEY": token,
                "MERGECRAFT_AGENTS_SDK_HARVEST_PORT": str(server.server_port),
                "MERGECRAFT_AGENT": "agents-sdk",
                "OPENAI_AGENTS_DISABLE_TRACING": "1",
            }
        finally:
            server.shutdown()
            worker.join()
            sys.stdout.write(
                f"Reserved at most ${cap - remaining:.2f} of ${cap:.2f} for the entire harvest.\n"
            )
