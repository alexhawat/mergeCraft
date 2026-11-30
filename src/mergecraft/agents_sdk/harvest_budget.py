"""A single prepaid OpenAI request allowance shared by every child of a harvest."""

from __future__ import annotations

import json
import re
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

# Worst-case standard long-context rates, including the cache-write premium.
# https://developers.openai.com/api/docs/models/gpt-5.6-terra
_CONTEXT_TOKENS = 1_050_000
_MAX_OUTPUT = 4096
_INPUT_USD = Decimal("5") / 1_000_000
_OUTPUT_USD = Decimal("18") / 1_000_000
MIN_REQUEST_USD = _INPUT_USD + _MAX_OUTPUT * _OUTPUT_USD


def _count_input(client: httpx.Client, payload: dict[str, Any]) -> int:
    result = client.post("https://api.openai.com/v1/responses/input_tokens", json=payload)
    if not result.is_success:
        sys.stderr.write("Input token count: " + _provider_error(result) + "\n")
        raise ValueError("Input token count rejected")
    count = result.json().get("input_tokens")
    if type(count) is not int or not 0 < count <= _CONTEXT_TOKENS:
        raise ValueError("Invalid input token count")
    return count


def _provider_error(response: httpx.Response) -> str:
    """Report only recognized provider codes and API field names, never echoed inputs."""
    try:
        body = response.json()
    except ValueError:
        body = None
    error = body.get("error") if isinstance(body, dict) else None
    error = error if isinstance(error, dict) else {}
    code = error.get("code")
    if code not in (
        "invalid_request_error",
        "model_not_found",
        "invalid_api_key",
        "insufficient_quota",
        "rate_limit_exceeded",
        "invalid_value",
        "unsupported_value",
        "unsupported_parameter",
        "invalid_function_parameters",
        "context_length_exceeded",
        "invalid_type",
        "invalid_model",
        "invalid_prompt",
        "missing_required_parameter",
        "resource_unavailable",
    ):
        code = "unknown"
    param = error.get("param")
    if not isinstance(param, str) or not re.fullmatch(
        r"(?:tools|messages|input|instructions|include|store|model|service_tier|max_output_tokens|max_completion_tokens|tool_choice|"
        r"temperature|top_p|parallel_tool_calls)(?:\[[0-9]{1,4}\]|\.(?:function|parameters|"
        r"name|content|role|type|description|items|properties|required|strict))*",
        param,
    ):
        param = "unknown"
    message = str(error.get("message", "")).lower()
    reason = next(
        (
            phrase
            for phrase in (
                "invalid schema",
                "not supported in the v1/chat/completions endpoint",
                "not supported with this model",
                "not supported",
                "does not exist",
                "organization must be verified",
                "must be verified",
                "invalid model",
                "missing required",
                "unsupported parameter",
            )
            if phrase in message
        ),
        "unspecified",
    )
    return f"OpenAI HTTP {response.status_code}, code={code}, param={param}, reason={reason}"


def _text_request(body: dict[str, Any]) -> dict[str, Any]:
    if body.get("model") != HARVEST_OPENAI_MODEL or body.get("stream"):
        raise ValueError("Unsupported harvest request")
    items = body["input"]
    if not isinstance(items, list) or not items:
        raise ValueError("Expected self-contained text inputs")
    for item in items:
        kind = item.get("type", "message")
        if kind not in ("message", "reasoning", "function_call", "function_call_output"):
            raise ValueError("Unsupported input item")
        if kind in ("message", "function_call_output"):
            content = item["content" if kind == "message" else "output"]
            if not isinstance(content, str) and not (
                isinstance(content, list)
                and all(
                    part.get("type") in ("input_text", "output_text")
                    and isinstance(part.get("text"), str)
                    for part in content
                )
            ):
                raise ValueError("Only text content is supported")
    if any(tool.get("type") != "function" for tool in body.get("tools", [])):
        raise ValueError("Only local function tools are supported")
    return {
        k: body[k]
        for k in ("input", "instructions", "model", "tools", "parallel_tool_calls", "tool_choice")
        if k in body
    }


@contextmanager
def budget_broker(
    cap: Decimal, key: str, *, transport: httpx.BaseTransport | None = None
) -> Iterator[dict[str, str]]:
    """Issue a loopback-only bearer to children. Only this process holds the billable key."""
    if not cap.is_finite() or cap < MIN_REQUEST_USD:
        raise ValueError(f"Budget must cover at least ${MIN_REQUEST_USD}")
    token = "mc-harvest-" + secrets.token_urlsafe(32)
    lock = threading.Lock()
    remaining = cap
    rejected = False

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass  # The batch summary and provider status are enough. Never log a request body.

        def do_POST(self) -> None:
            nonlocal remaining, rejected
            if self.path != "/v1/responses" or not secrets.compare_digest(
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
                if rejected:
                    self.send_error(400, "Provider rejected the previous generation request")
                    return
                try:
                    count = _count_input(client, payload)
                except (ValueError, AttributeError, httpx.HTTPError):
                    self.send_error(502, "Provider input count unavailable")
                    return
                reservation = count * _INPUT_USD + _MAX_OUTPUT * _OUTPUT_USD
                if remaining < reservation:
                    self.send_error(402, "Harvest budget exhausted")
                    return
                remaining -= reservation
                try:
                    response = client.post(
                        "https://api.openai.com/v1/responses",
                        json={
                            **payload,
                            "max_output_tokens": _MAX_OUTPUT,
                            "store": False,
                            "service_tier": "default",
                            "include": ["reasoning.encrypted_content"],
                        },
                    )
                except httpx.HTTPError:
                    self.send_error(502)
                    return
                rejected = response.status_code in (400, 401, 403, 404, 422)
            if not response.is_success:
                sys.stderr.write("Generation: " + _provider_error(response) + "\n")
            self.send_response(response.status_code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                response.content
                if response.is_success
                else b'{"error":{"message":"OpenAI harvest request failed"}}'
            )

    with (
        httpx.Client(
            transport=transport,
            timeout=180,
            follow_redirects=False,
            headers={"Authorization": f"Bearer {key}"},
        ) as client,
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
                f"Reserved at most ${cap - remaining:.8f} of ${cap:.8f} for the entire harvest.\n"
            )
