"""A single OpenAI request allowance shared by every child of a harvest."""

from __future__ import annotations

import json
import re
import secrets
import sys
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

from mergecraft.models import HARVEST_OPENAI_MODEL

# GPT-5.6 Terra, standard service, text only and default 30-minute cache writes.
# https://developers.openai.com/api/docs/models/gpt-5.6-terra
_CONTEXT_TOKENS = 1_050_000
_MAX_OUTPUT = 4096
_MIN_OUTPUT = 16
_MILLION = Decimal(1_000_000)
MIN_REQUEST_USD = (Decimal("2.50") + _MIN_OUTPUT * 12) / _MILLION


def _rates(count: int) -> tuple[Decimal, Decimal]:
    """USD per million uncached input tokens and per million output tokens."""
    return (Decimal(4), Decimal(18)) if count > 272_000 else (Decimal(2), Decimal(12))


def _settle(response: httpx.Response, entry: dict[str, Any]) -> Decimal | None:
    """Price complete Responses usage. Preserve the allowance on ambiguous outcomes."""
    entry["http_status"] = response.status_code
    request_id = response.headers.get("x-request-id", "")
    if re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", request_id):
        entry["request_id"] = request_id
    try:
        body = response.json()
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    if response.status_code in (400, 401, 403, 404, 422) and not body.get("usage"):
        error = body.get("error")
        # Only unequivocal pre-inference validation/authentication failures.
        if isinstance(error, dict) and error.get("code") in (
            "invalid_api_key",
            "model_not_found",
            "unsupported_parameter",
            "unsupported_value",
            "invalid_function_parameters",
            "missing_required_parameter",
        ):
            entry["outcome"] = "rejected_before_generation"
            return Decimal(0)
    if not response.is_success:
        return None
    response_id = body.get("id")
    if isinstance(response_id, str) and re.fullmatch(r"resp_[a-zA-Z0-9_-]{1,128}", response_id):
        entry["response_id"] = response_id
    if body.get("status", "completed") not in ("completed", "incomplete", "failed"):
        return None
    usage = body.get("usage")
    if not isinstance(usage, dict):
        return None
    details = usage.get("input_tokens_details") or {}
    if not isinstance(details, dict):
        return None
    counts = {
        "input_tokens": usage.get("input_tokens"),
        "output_tokens": usage.get("output_tokens"),
        "cached_tokens": details.get("cached_tokens"),
        "cache_write_tokens": details.get("cache_write_tokens"),
    }
    entry["usage"] = {k: v for k, v in counts.items() if type(v) is int and v >= 0}
    inputs, outputs = counts["input_tokens"], counts["output_tokens"]
    cached, writes = counts["cached_tokens"], counts["cache_write_tokens"]
    if (
        type(inputs) is not int
        or type(outputs) is not int
        or min(inputs, outputs) < 0
        or usage.get("total_tokens") != inputs + outputs
        or body.get("service_tier", "default") != "default"
    ):
        return None
    if any(n is not None and (type(n) is not int or n < 0) for n in (cached, writes)):
        return None
    if (cached or 0) + (writes or 0) > inputs:
        return None
    input_rate, output_rate = _rates(inputs)
    # Older response shapes omit cache writes. Price the unknown part at the
    # most expensive eligible rate, while releasing the unused output allowance.
    partial = cached is None or writes is None
    cached = cached or 0
    writes = inputs - cached if writes is None else writes
    cost = (
        (inputs - cached - writes) * input_rate
        + cached * input_rate / 10
        + writes * input_rate * Decimal("1.25")
        + outputs * output_rate
    ) / _MILLION
    if partial:
        entry["outcome"] = "partial_usage"
        entry["usage_upper_bound_usd"] = str(cost)
    else:
        entry["outcome"] = "metered"
    return cost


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
    cap: Decimal,
    key: str,
    *,
    transport: httpx.BaseTransport | None = None,
    ledger_path: Path | None = None,
) -> Iterator[dict[str, str]]:
    """Issue a loopback-only bearer to children. Only this process holds the billable key."""
    if not cap.is_finite() or cap < MIN_REQUEST_USD:
        raise ValueError(f"Budget must cover at least ${MIN_REQUEST_USD}")
    token = "mc-harvest-" + secrets.token_urlsafe(32)
    lock = threading.Lock()
    remaining = cap
    rejected = False
    metered = Decimal(0)
    entries: list[dict[str, Any]] = []

    def save() -> None:
        if ledger_path is None:
            return
        ledger = {
            "model": HARVEST_OPENAI_MODEL,
            "service_tier": "default",
            "cap_usd": str(cap),
            "metered_list_price_usd": str(metered),
            "unresolved_allowance_usd": str(cap - remaining - metered),
            "remaining_usd": str(remaining),
            "requests": entries,
        }
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = ledger_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(ledger, indent=2) + "\n", encoding="utf-8")
        temporary.replace(ledger_path)

    save()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass  # The batch summary and provider status are enough. Never log a request body.

        def do_POST(self) -> None:
            nonlocal remaining, rejected, metered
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
                input_rate, output_rate = _rates(count)
                max_input = count * input_rate * Decimal("1.25")
                limit = min(_MAX_OUTPUT, int((remaining * _MILLION - max_input) / output_rate))
                if limit < _MIN_OUTPUT:
                    self.send_error(402, "Harvest budget exhausted")
                    return
                reservation = (max_input + limit * output_rate) / _MILLION
                remaining -= reservation
                entry: dict[str, Any] = {
                    "started_utc": datetime.now(UTC).isoformat(),
                    "counted_input_tokens": count,
                    "max_output_tokens": limit,
                    "allowance_usd": str(reservation),
                    "outcome": "pending",
                }
                entries.append(entry)
                save()  # A killed job still has a record of the in-flight request.
                try:
                    response = client.post(
                        "https://api.openai.com/v1/responses",
                        json={
                            **payload,
                            "max_output_tokens": limit,
                            "store": False,
                            "service_tier": "default",
                            "include": ["reasoning.encrypted_content"],
                        },
                    )
                except httpx.HTTPError:
                    entry["outcome"] = "transport_error"
                    save()
                    self.send_error(502)
                    return
                entry["outcome"] = "unresolved"
                cost = _settle(response, entry)
                if cost is not None:
                    remaining += reservation - cost
                    if entry["outcome"] != "partial_usage":
                        metered += cost
                        entry["metered_list_price_usd"] = str(cost)
                save()
                rejected = (cost is not None and cost > reservation) or response.status_code in (
                    400,
                    401,
                    403,
                    404,
                    422,
                )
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
            server.server_close()  # Join any handler still settling a response.
            sys.stdout.write(
                f"Metered at list price ${metered:.8f}. Unresolved allowance "
                f"${cap - remaining - metered:.8f}. Remaining ${remaining:.8f} of ${cap:.8f}.\n"
            )
