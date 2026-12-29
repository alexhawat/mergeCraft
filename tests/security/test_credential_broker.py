"""Plan 18 W1.1 — credential broker RED contracts (implementation W2).

Pins loopback bind, bearer gate, upstream allow-list, model-path-only proxying,
redaction, and parent->upstream Authorization forwarding (#553 option 3 / D1-D4).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import http.client
import itertools
import json
import os
import secrets
import shutil
import subprocess
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from mergecraft.redaction_sentinel import REDACTION_SENTINEL
from tests.security.support_agent_isolation import (
    CODEX_WIRE_API_SUFFIX,
    EVIL_UPSTREAM_HOST,
    MODEL_PATH,
    NON_MODEL_PATHS,
    REAL_OPENAI_API_KEY_FIXTURE,
    RESPONSES_PATH,
    UPSTREAM_SLOW_RESPONSE_SECONDS,
    ChunkedResponseUpstream,
    MockModelUpstream,
    SlowModelUpstream,
    StreamingSSEUpstream,
    assert_chunks_observed_before_next_emit,
    assert_credential_absent,
    broker_config_for_upstream,
    capture_loguru_messages,
    codex_provider_base_url,
    load_broker_module,
    post_absolute_url_to_broker,
    require_broker_symbol,
    serialized_evidence_packet_fixture,
)

if TYPE_CHECKING:
    from collections.abc import Iterator


def _start_broker(
    module: Any,
    upstream: MockModelUpstream
    | SlowModelUpstream
    | StreamingSSEUpstream
    | ChunkedResponseUpstream,
    *,
    bind_host: str | None = None,
) -> Any:
    credential_broker = require_broker_symbol(module, "credential_broker")
    config = broker_config_for_upstream(module, upstream)
    kwargs: dict[str, Any] = {}
    if bind_host is not None:
        kwargs["bind_host"] = bind_host
    return credential_broker(config, **kwargs)


def _broker_client(handle: Any) -> httpx.Client:
    base = getattr(handle, "base_url", None)
    if not isinstance(base, str):
        host = getattr(handle, "host", "127.0.0.1")
        port = handle.port
        base = f"http://{host}:{port}"
    return httpx.Client(base_url=base, timeout=10.0)


def _auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_broker_binds_loopback_only() -> None:
    """D1 — broker listens on 127.0.0.1, never 0.0.0.0."""
    module = load_broker_module()
    bind_host = require_broker_symbol(module, "BROKER_BIND_HOST")
    assert bind_host == "127.0.0.1"

    with MockModelUpstream() as upstream, _start_broker(module, upstream) as handle:
        assert handle.host == "127.0.0.1"
        response = httpx.get(f"http://{handle.host}:{handle.port}/v1/models", timeout=2.0)
        # Unauthenticated probe still proves loopback reachability.
        assert response.status_code in {401, 403, 404, 405}


def test_broker_rejects_non_loopback_bind() -> None:
    """Forcing 0.0.0.0 must fail closed."""
    module = load_broker_module()
    bind_error = None
    for name in ("BrokerBindError", "CredentialBrokerBindError"):
        if hasattr(module, name):
            bind_error = getattr(module, name)
            break
    expected_errors: tuple[type[BaseException], ...] = (ValueError,)
    if bind_error is not None:
        expected_errors = (bind_error, ValueError)

    with (
        MockModelUpstream() as upstream,
        pytest.raises(expected_errors, match=r"127\.0\.0\.1|loopback|bind|0\.0\.0\.0"),
        _start_broker(module, upstream, bind_host="0.0.0.0"),
    ):
        pass


def test_broker_rejects_missing_bearer() -> None:
    """No Authorization header → HTTP 401."""
    module = load_broker_module()
    with MockModelUpstream() as upstream, _start_broker(module, upstream) as handle:
        with _broker_client(handle) as client:
            response = client.post(MODEL_PATH, json={"model": "gpt-stub", "messages": []})
        assert response.status_code == 401


def test_broker_rejects_wrong_bearer() -> None:
    """Wrong bearer → HTTP 401."""
    module = load_broker_module()
    with MockModelUpstream() as upstream, _start_broker(module, upstream) as handle:
        with _broker_client(handle) as client:
            response = client.post(
                MODEL_PATH,
                json={"model": "gpt-stub", "messages": []},
                headers=_auth_headers("definitely-not-the-run-token"),
            )
        assert response.status_code == 401


def test_bearer_validation_uses_constant_time_compare_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bearer comparison must use ``secrets.compare_digest`` (D2)."""
    module = load_broker_module()
    calls: list[tuple[bytes, bytes]] = []
    real_compare = secrets.compare_digest

    def _spy(left: Any, right: Any) -> bool:
        calls.append((bytes(left), bytes(right)))
        return real_compare(left, right)

    monkeypatch.setattr(module.secrets, "compare_digest", _spy)

    with (
        MockModelUpstream() as upstream,
        _start_broker(module, upstream) as handle,
        _broker_client(handle) as client,
    ):
        client.post(
            MODEL_PATH,
            json={"model": "gpt-stub", "messages": []},
            headers=_auth_headers("wrong-token"),
        )
    assert calls, "broker must call secrets.compare_digest for bearer validation"


@pytest.mark.parametrize(
    "headers",
    [
        {"Host": EVIL_UPSTREAM_HOST},
        {"X-Forwarded-Host": EVIL_UPSTREAM_HOST},
    ],
    ids=["host-smuggle", "forwarded-host-smuggle"],
)
def test_broker_rejects_upstream_host_smuggle(headers: dict[str, str]) -> None:
    """Host header outside allow-list + configured origin → 403 (D4)."""
    module = load_broker_module()
    with MockModelUpstream() as upstream, _start_broker(module, upstream) as handle:
        with _broker_client(handle) as client:
            response = client.post(
                MODEL_PATH,
                json={"model": "gpt-stub", "messages": []},
                headers={**_auth_headers(handle.token), **headers},
            )
        assert response.status_code == 403
        assert_credential_absent(response.text)


def test_broker_rejects_absolute_url_rewrite() -> None:
    """Absolute request URL to a non-allowlisted host → 403 (D4)."""
    module = load_broker_module()
    with MockModelUpstream() as upstream, _start_broker(module, upstream) as handle:
        evil_url = f"http://{EVIL_UPSTREAM_HOST}{MODEL_PATH}"
        response = post_absolute_url_to_broker(
            handle,
            evil_url,
            headers=_auth_headers(handle.token),
            json_body={"model": "gpt-stub", "messages": []},
        )
        assert response.status_code == 403
        assert_credential_absent(response.text)


def test_broker_refuses_redirect_to_non_allowlisted_host() -> None:
    """Redirect off the run allow-list must not be followed."""
    module = load_broker_module()
    redirect_target = f"http://{EVIL_UPSTREAM_HOST}/v1/chat/completions"
    with (
        MockModelUpstream(redirect_to=redirect_target) as upstream,
        _start_broker(module, upstream) as handle,
    ):
        with _broker_client(handle) as client:
            response = client.post(
                MODEL_PATH,
                json={"model": "gpt-stub", "messages": []},
                headers=_auth_headers(handle.token),
            )
        assert response.status_code in {403, 502, 504}
        assert_credential_absent(response.text)


@pytest.mark.parametrize("path", NON_MODEL_PATHS)
def test_broker_refuses_non_model_paths(path: str) -> None:
    """Non-model paths are refused — model proxy only (D4)."""
    module = load_broker_module()
    with MockModelUpstream() as upstream, _start_broker(module, upstream) as handle:
        with _broker_client(handle) as client:
            response = client.get(path, headers=_auth_headers(handle.token))
        assert response.status_code in {403, 404, 405}
        assert_credential_absent(response.text)


def test_broker_never_leaks_real_credential_in_responses_errors_or_logs() -> None:
    """#553 — real credential in no response body, error body, or log line."""
    module = load_broker_module()
    bodies: list[str] = []
    with (
        capture_loguru_messages() as logs,
        MockModelUpstream() as upstream,
        _start_broker(module, upstream) as handle,
        _broker_client(handle) as client,
    ):
        for call in (
            client.post(MODEL_PATH, json={"model": "gpt-stub", "messages": []}),
            client.post(
                MODEL_PATH,
                json={"model": "gpt-stub", "messages": []},
                headers=_auth_headers("wrong"),
            ),
            client.post(
                MODEL_PATH,
                json={"model": "gpt-stub", "messages": []},
                headers={**_auth_headers(handle.token), "Host": EVIL_UPSTREAM_HOST},
            ),
        ):
            bodies.append(call.text)
    combined = "\n".join([*bodies, *logs])
    assert_credential_absent(combined)


def test_broker_never_leaks_real_credential_in_evidence_packet_fixture() -> None:
    """Serialized evidence-packet fixture must not carry the upstream API key."""
    module = load_broker_module()
    packet_text = serialized_evidence_packet_fixture(
        error_detail="broker upstream refused host evil.example"
    )
    with MockModelUpstream() as upstream, _start_broker(module, upstream) as handle:
        with _broker_client(handle) as client:
            response = client.post(
                MODEL_PATH,
                json={"model": "gpt-stub", "messages": []},
                headers=_auth_headers(handle.token),
            )
        redact = require_broker_symbol(module, "redact_broker_output")
        redacted_response = redact(response.text)
        redacted_packet = redact(packet_text)
    assert_credential_absent(redacted_response)
    assert_credential_absent(redacted_packet)


def test_broker_forwards_codex_shaped_responses_request() -> None:
    """Codex ``wire_api=responses`` appends to a ``/v1`` provider base URL (PR #594)."""
    module = load_broker_module()
    with MockModelUpstream() as upstream, _start_broker(module, upstream) as handle:
        provider_base = codex_provider_base_url(handle)
        assert provider_base.endswith("/v1")
        payload = {"model": "gpt-stub", "input": "ping"}
        with httpx.Client(base_url=provider_base, timeout=10.0) as client:
            response = client.post(
                CODEX_WIRE_API_SUFFIX,
                json=payload,
                headers=_auth_headers(handle.token),
            )
        assert response.status_code == 200
        body = response.json()
        assert body.get("object") == "response"
        assert upstream.authorization_headers, "upstream must receive Authorization"


def test_broker_strips_content_encoding_for_decoded_gzip_upstream() -> None:
    """Broker must not forward ``Content-Encoding`` after httpx decodes gzip (PR #594)."""
    module = load_broker_module()
    with (
        MockModelUpstream(gzip_response=True) as upstream,
        _start_broker(module, upstream) as handle,
    ):
        with _broker_client(handle) as client:
            response = client.post(
                MODEL_PATH,
                json={"model": "gpt-stub", "messages": [{"role": "user", "content": "ping"}]},
                headers=_auth_headers(handle.token),
            )
        assert response.status_code == 200
        assert "content-encoding" not in {key.lower() for key in response.headers}
        body = response.json()
        assert body.get("object") == "chat.completion"
        assert body["choices"][0]["message"]["content"] == "ok"
        assert upstream.authorization_headers


def test_broker_forwards_real_key_on_parent_upstream_leg() -> None:
    """Parent→upstream leg must present the real credential to the model host."""
    module = load_broker_module()
    with MockModelUpstream() as upstream, _start_broker(module, upstream) as handle:
        with _broker_client(handle) as client:
            response = client.post(
                MODEL_PATH,
                json={"model": "gpt-stub", "messages": [{"role": "user", "content": "ping"}]},
                headers=_auth_headers(handle.token),
            )
        assert response.status_code == 200
    assert upstream.authorization_headers, "upstream must receive Authorization"
    assert any(
        header.startswith("Bearer ") and REAL_OPENAI_API_KEY_FIXTURE in header
        for header in upstream.authorization_headers
    )


@pytest.mark.asyncio
async def test_concurrent_requests_with_same_bearer() -> None:
    """Two concurrent agent requests sharing one per-run bearer must both succeed."""
    module = load_broker_module()
    with MockModelUpstream() as upstream, _start_broker(module, upstream) as handle:
        headers = _auth_headers(handle.token)
        payload = {"model": "gpt-stub", "messages": [{"role": "user", "content": "ping"}]}
        base = getattr(handle, "base_url", f"http://{handle.host}:{handle.port}")

        async with httpx.AsyncClient(base_url=base, timeout=10.0) as client:
            responses = await asyncio.gather(
                client.post(MODEL_PATH, json=payload, headers=headers),
                client.post(MODEL_PATH, json=payload, headers=headers),
            )
        codes = [response.status_code for response in responses]
        assert codes == [200, 200], codes


def test_resolve_codex_broker_posture_no_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D3a — no subscription or API key → inactive ``auth_mode=none``."""
    monkeypatch.delenv("CODEX_AUTH_JSON", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    module = load_broker_module()
    resolve = require_broker_symbol(module, "resolve_codex_broker_posture")
    posture = resolve()
    assert posture.active is False
    assert posture.auth_mode == "none"
    assert "no openai api key" in posture.reason.casefold()


def test_resolve_codex_broker_posture_api_key_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D3a — API key present without usable subscription → broker active."""
    monkeypatch.delenv("CODEX_AUTH_JSON", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", REAL_OPENAI_API_KEY_FIXTURE)
    module = load_broker_module()
    resolve = require_broker_symbol(module, "resolve_codex_broker_posture")
    posture = resolve()
    assert posture.active is True
    assert posture.auth_mode == "api_key"


def test_resolve_codex_broker_posture_subscription_not_brokered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D3a — usable subscription auth → broker inactive (not brokered)."""
    monkeypatch.setenv(
        "CODEX_AUTH_JSON",
        '{"tokens": {"access_token": "subscription-token"}}',
    )
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    module = load_broker_module()
    resolve = require_broker_symbol(module, "resolve_codex_broker_posture")
    posture = resolve()
    assert posture.active is False
    assert posture.auth_mode == "subscription"
    assert "not brokered" in posture.reason.casefold()


def test_broker_rejects_put_method() -> None:
    """Disallowed HTTP methods must fail closed with 405."""
    module = load_broker_module()
    with MockModelUpstream() as upstream, _start_broker(module, upstream) as handle:
        with _broker_client(handle) as client:
            response = client.put(MODEL_PATH, headers=_auth_headers(handle.token))
        assert response.status_code == 405
        assert_credential_absent(response.text)


@pytest.mark.parametrize(
    ("raw", "usable"),
    [
        ('{"tokens": {"access_token": "sub-token"}}', True),
        ('{"tokens": {"access": "sub-token"}}', True),
        ('{"tokens": {"refresh": "sub-token"}}', True),
        ('{"access_token": "top-level-token"}', True),
        ('{"refresh": "top-level-token"}', True),
        ("not-json", False),
        ("[]", False),
    ],
    ids=[
        "tokens-access_token",
        "tokens-access",
        "tokens-refresh",
        "top-level-access_token",
        "top-level-refresh",
        "invalid-json",
        "non-dict-json",
    ],
)
def test_subscription_auth_usable_shapes(raw: str, usable: bool) -> None:
    """``_subscription_auth_usable`` token-shape branches (D3a)."""
    module = load_broker_module()
    checker = getattr(module, "_subscription_auth_usable", None)
    assert checker is not None, "_subscription_auth_usable must exist on broker module"
    assert checker(raw) is usable


def test_broker_run_record_fields_serializes_posture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Run-record helper exposes broker posture fields (D3a/D10)."""
    monkeypatch.delenv("CODEX_AUTH_JSON", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    module = load_broker_module()
    resolve = require_broker_symbol(module, "resolve_codex_broker_posture")
    fields_fn = require_broker_symbol(module, "broker_run_record_fields")
    record = fields_fn(resolve())
    assert record["broker_active"] == "false"
    assert record["broker_auth_mode"] == "none"
    assert record["broker_reason"]


def test_broker_survives_slow_upstream_beyond_httpx_default_timeout() -> None:
    """PR #594 — a silent upstream must not trip a default-sized read timeout (no 502).

    The configured read timeout is asserted directly (it is far above 30 s); the
    slow upstream is silent just past httpx's 5 s default, so a fallback to that
    default would 502.
    """
    module = load_broker_module()
    assert module._upstream_timeout().read > 30.0
    client_timeout = UPSTREAM_SLOW_RESPONSE_SECONDS + 15.0
    with (
        SlowModelUpstream() as upstream,
        _start_broker(module, upstream) as handle,
        _broker_client(handle) as client,
    ):
        client.timeout = httpx.Timeout(client_timeout)
        response = client.post(
            MODEL_PATH,
            json={"model": "gpt-stub", "messages": [{"role": "user", "content": "ping"}]},
            headers=_auth_headers(handle.token),
        )
    assert response.status_code != HTTPStatus.BAD_GATEWAY, (
        "broker must not 502 when upstream is slow but still responds"
    )
    assert response.status_code == HTTPStatus.OK
    body = response.json()
    assert body["choices"][0]["message"]["content"] == "slow-ok"


def _client_chunk_arrivals(response: httpx.Response) -> dict[int, float]:
    """F2 — map each ``data: {"chunk": n}`` SSE event to its client arrival time."""
    observed: dict[int, float] = {}
    buffer = b""
    for piece in response.iter_bytes():
        if not piece:
            continue
        buffer += piece
        while b"\n\n" in buffer:
            frame, buffer = buffer.split(b"\n\n", 1)
            text = frame.decode("utf-8", "replace").strip()
            if not text.startswith("data:"):
                continue
            payload = json.loads(text[len("data:") :].strip())
            observed[int(payload["chunk"])] = time.monotonic()
    return observed


def test_broker_streams_sse_incrementally_to_client() -> None:
    """PR #594 / F2 (#759) — chunks reach the client as the upstream emits them.

    The property is ordering, not wall clock: chunk ``n`` is observed before
    the upstream emits ``n+1``. Both sides are read from one monotonic clock,
    so a slow runner slows both observations instead of moving one past a
    fixed 0.85x-duration constant.
    """
    module = load_broker_module()
    with (
        StreamingSSEUpstream(chunk_count=5, inter_chunk_delay=0.15) as upstream,
        _start_broker(module, upstream) as handle,
        httpx.Client(
            base_url=getattr(handle, "base_url", f"http://{handle.host}:{handle.port}"),
            timeout=30.0,
        ) as client,
        client.stream(
            "POST",
            MODEL_PATH,
            json={"model": "gpt-stub", "stream": True, "messages": []},
            headers=_auth_headers(handle.token),
        ) as response,
    ):
        assert response.status_code == HTTPStatus.OK
        observed = _client_chunk_arrivals(response)

    assert len(observed) >= 2, "client must observe multiple body chunks"
    assert upstream.chunks_sent >= 2
    assert_chunks_observed_before_next_emit(
        observed_monotonic=observed,
        emit_monotonic=list(upstream.chunk_emit_monotonic),
    )


def test_incrementality_assertion_rejects_a_buffering_relay() -> None:
    """F2 (#759) — the ordering assertion must fail a relay that holds the stream.

    The replaced assertion compared the first arrival against the
    ``expected_stream_duration * 0.85`` constant (0.51 s for this fixture). A
    relay that holds the first chunk for 0.40 s and then flushes the rest —
    buffering, but under the constant — would have slipped past it. The
    ordering relation catches exactly that shape.
    """
    upstream_emits = [0.0, 0.15, 0.30, 0.45, 0.60]
    buffered_arrivals = {index: 0.40 + index * 0.005 for index in range(5)}

    expected_stream_duration = 0.15 * (len(upstream_emits) - 1)
    old_bound = expected_stream_duration * 0.85
    assert buffered_arrivals[0] < old_bound, (
        "fixture is wrong: the old constant-margin assertion would have rejected this shape"
    )

    with pytest.raises(AssertionError, match=r"buffered the stream"):
        assert_chunks_observed_before_next_emit(
            observed_monotonic=buffered_arrivals,
            emit_monotonic=upstream_emits,
        )


@pytest.mark.parametrize(
    ("hop_by_hop_header", "smuggle_marker"),
    [
        ({"Connection": "close"}, "close"),
        ({"Keep-Alive": "timeout=5, max=594-smuggle"}, "594-smuggle"),
    ],
    ids=["connection-close", "keep-alive"],
)
def test_broker_does_not_forward_hop_by_hop_headers(
    hop_by_hop_header: dict[str, str],
    smuggle_marker: str,
) -> None:
    """PR #594 — hop-by-hop agent headers must not be smuggled to upstream."""
    module = load_broker_module()
    with MockModelUpstream() as upstream, _start_broker(module, upstream) as handle:
        with _broker_client(handle) as client:
            response = client.post(
                MODEL_PATH,
                json={"model": "gpt-stub", "messages": [{"role": "user", "content": "ping"}]},
                headers={**_auth_headers(handle.token), **hop_by_hop_header},
            )
        assert response.status_code == HTTPStatus.OK
    assert upstream.request_header_maps, "upstream must receive proxied request"
    forwarded = upstream.request_header_maps[-1]
    hop_items = list(hop_by_hop_header.items())
    assert hop_items
    for header_name, header_value in hop_items:
        forwarded_value = forwarded.get(header_name)
        assert forwarded_value != header_value, (
            f"agent hop-by-hop value for {header_name!r} must not reach upstream"
        )
        assert smuggle_marker not in (forwarded_value or ""), (
            f"smuggled marker {smuggle_marker!r} must not appear in forwarded {header_name!r}"
        )


class _InterruptedBrokerStream(httpx.SyncByteStream):
    """Deliver an SSE event, then fail; record deterministic response cleanup."""

    def __init__(self) -> None:
        self.closed = False

    def __iter__(self) -> Iterator[bytes]:
        yield b'data: {"delta":"first"}\n\n'
        raise httpx.ReadError(f"upstream interrupted: {REAL_OPENAI_API_KEY_FIXTURE}")

    def close(self) -> None:
        self.closed = True


def _raw_broker_request(handle: Any) -> bytes:
    """Read the actual HTTP wire to EOF with a bounded socket timeout."""
    import socket

    with socket.create_connection((handle.host, handle.port), timeout=2) as connection:
        connection.sendall(
            f"GET /v1/models HTTP/1.1\r\nHost: {handle.host}\r\n"
            f"Authorization: Bearer {handle.token}\r\n\r\n".encode()
        )
        chunks: list[bytes] = []
        while chunk := connection.recv(65536):
            chunks.append(chunk)
    return b"".join(chunks)


@pytest.mark.parametrize("before_headers", [False, True])
def test_credential_broker_failure_emits_one_status_and_closes_responses(
    monkeypatch: pytest.MonkeyPatch,
    before_headers: bool,
) -> None:
    """A stream failure is EOF, never another HTTP response inside SSE (#595)."""
    module = load_broker_module()
    streams: list[_InterruptedBrokerStream] = []

    def respond(request: httpx.Request) -> httpx.Response:
        if before_headers:
            raise httpx.ConnectError(f"connect failed: {REAL_OPENAI_API_KEY_FIXTURE}")
        stream = _InterruptedBrokerStream()
        streams.append(stream)
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=stream)

    client = httpx.Client(base_url="https://api.openai.com", transport=httpx.MockTransport(respond))
    monkeypatch.setattr(module, "_upstream_client", lambda config: client)
    config = module.CredentialBrokerConfig(
        upstream_base_url="https://api.openai.com",
        api_key=REAL_OPENAI_API_KEY_FIXTURE,
        run_upstream_hosts=frozenset({"api.openai.com"}),
    )
    start = time.monotonic()
    expected_prefix = b"HTTP/1.1 502 " if before_headers else b"HTTP/1.1 200 "
    attempts = range(3)
    with capture_loguru_messages() as logs, module.credential_broker(config) as handle:
        assert attempts
        for _ in attempts:
            wire = _raw_broker_request(handle)
            assert wire.count(b"HTTP/1.1 ") == 1
            assert wire.startswith(expected_prefix)
            if before_headers:
                body_ok = b'"error": "upstream request failed"' in wire
            else:
                body_ok = wire.split(b"\r\n\r\n", 1)[1] == b'data: {"delta":"first"}\n\n' and all(
                    stream.closed for stream in streams
                )
            assert body_ok, wire
            assert not client.is_closed, "one failed request must not close the shared client"
            assert_credential_absent(wire.decode())
    assert client.is_closed
    assert time.monotonic() - start < 5
    assert any("upstream request failed" in line for line in logs)
    assert_credential_absent("\n".join(logs))


def test_credential_broker_client_disconnect_closes_upstream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A client reset during streaming releases the upstream response promptly."""
    import socket
    import struct
    import threading

    module = load_broker_module()
    continue_stream = threading.Event()
    closed = threading.Event()

    class DisconnectStream(httpx.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            yield b"data: first\n\n"
            assert continue_stream.wait(2), "client never released upstream"
            for _ in range(128):
                yield b"x" * 65536

        def close(self) -> None:
            closed.set()

    client = httpx.Client(
        base_url="https://api.openai.com",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, stream=DisconnectStream())
        ),
    )
    monkeypatch.setattr(module, "_upstream_client", lambda config: client)
    config = module.CredentialBrokerConfig(
        upstream_base_url="https://api.openai.com",
        api_key=REAL_OPENAI_API_KEY_FIXTURE,
        run_upstream_hosts=frozenset({"api.openai.com"}),
    )
    with capture_loguru_messages() as logs, module.credential_broker(config) as handle:
        with socket.create_connection((handle.host, handle.port), timeout=2) as connection:
            connection.sendall(
                f"GET /v1/models HTTP/1.1\r\nHost: {handle.host}\r\n"
                f"Authorization: Bearer {handle.token}\r\n\r\n".encode()
            )
            assert connection.recv(65536).startswith(b"HTTP/1.1 200 ")
            connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        continue_stream.set()
        assert closed.wait(2), "upstream response leaked after downstream disconnect"
        assert not client.is_closed
    assert client.is_closed
    assert any("client disconnected" in line for line in logs)
    assert_credential_absent("\n".join(logs))


_ENCRYPTED_CONTENT_FIXTURE = base64.b64encode(
    hashlib.sha512(b"mergecraft-codex-encrypted-fixture").digest()
).decode()
_LONG_RANDOM_FIXTURE = "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0U1v2W3x4Y5z6a7B8c9D0e1"
_OTHER_RANDOM_TOKEN_FIXTURE = "ghp_" + "abcdefghijklmnop1234567890ABCDEFGHIJ"
_CONFIGURED_KEY_BYTES = REAL_OPENAI_API_KEY_FIXTURE.encode()
_SENTINEL_BYTES = REDACTION_SENTINEL.encode()


@pytest.mark.parametrize(
    ("payload", "content_type"),
    [
        pytest.param(
            (
                'data: {"type":"response.output_item.done","item":{"type":"reasoning",'
                f'"id":"rs_1","summary":[],"encrypted_content":"{_ENCRYPTED_CONTENT_FIXTURE}"}}'
                "\n\n"
            ).encode(),
            "text/event-stream",
            id="encrypted-content",
        ),
        pytest.param(
            (
                f'{{"token":"{_OTHER_RANDOM_TOKEN_FIXTURE}","blob":"{_LONG_RANDOM_FIXTURE}"}}'
            ).encode(),
            "application/json",
            id="long-random-strings",
        ),
        pytest.param(
            b"Ordinary answer with no secret-looking values: ok, done.\n\n",
            "text/event-stream",
            id="ordinary-text",
        ),
    ],
)
def test_broker_passes_codex_response_bytes_through_without_general_redaction(
    payload: bytes,
    content_type: str,
) -> None:
    """Codex answers lose no bytes except a configured key in a header or chunk."""
    module = load_broker_module()
    with (
        ChunkedResponseUpstream(chunks=(payload,), content_type=content_type) as upstream,
        _start_broker(module, upstream) as handle,
        _broker_client(handle) as client,
    ):
        response = client.post(
            RESPONSES_PATH,
            json={"model": "gpt-stub", "input": "ping", "stream": True},
            headers=_auth_headers(handle.token),
        )
    assert response.status_code == HTTPStatus.OK
    assert response.content == payload


@pytest.mark.parametrize(
    "key_split_points",
    [
        pytest.param((len(_CONFIGURED_KEY_BYTES) // 2,), id="two-chunks"),
        pytest.param((7, len(_CONFIGURED_KEY_BYTES) - 5), id="three-chunks"),
        pytest.param(tuple(range(1, len(_CONFIGURED_KEY_BYTES))), id="many-small-chunks"),
    ],
)
def test_broker_removes_only_configured_key_across_body_chunks_and_header(
    key_split_points: tuple[int, ...],
) -> None:
    """The configured key never reaches the client; every other byte survives."""
    module = load_broker_module()
    key = _CONFIGURED_KEY_BYTES
    payload = (
        b'{"first":"'
        + key
        + b'","second":"'
        + key
        + b'","random":"'
        + _LONG_RANDOM_FIXTURE.encode()
        + b'","ordinary":"keep this text exactly"}'
    )
    first_start = payload.index(key)
    second_start = payload.index(key, first_start + len(key))
    boundaries = {
        0,
        len(payload),
        *(first_start + point for point in key_split_points),
        *(second_start + point for point in key_split_points),
    }
    ordered = sorted(boundaries)
    chunks = tuple(payload[start:end] for start, end in itertools.pairwise(ordered))
    expected_body = payload.replace(key, _SENTINEL_BYTES)
    echo_header = (
        f"{REAL_OPENAI_API_KEY_FIXTURE} {_LONG_RANDOM_FIXTURE} {_OTHER_RANDOM_TOKEN_FIXTURE}"
    )
    expected_echo = f"{REDACTION_SENTINEL} {_LONG_RANDOM_FIXTURE} {_OTHER_RANDOM_TOKEN_FIXTURE}"
    with (
        ChunkedResponseUpstream(
            chunks=chunks,
            response_headers={
                "X-Upstream-Echo": echo_header,
                "X-Ordinary": "ordinary header text",
            },
        ) as upstream,
        _start_broker(module, upstream) as handle,
        _broker_client(handle) as client,
    ):
        response = client.post(
            RESPONSES_PATH,
            json={"model": "gpt-stub", "input": "ping", "stream": True},
            headers=_auth_headers(handle.token),
        )
    assert response.status_code == HTTPStatus.OK
    assert response.content == expected_body
    assert _CONFIGURED_KEY_BYTES not in response.content
    assert response.headers["x-upstream-echo"] == expected_echo
    assert response.headers["x-ordinary"] == "ordinary header text"


def test_broker_forwards_prefix_before_a_split_configured_key_chunk():
    """A held partial key must not hold back the ordinary bytes before it."""
    module = load_broker_module()
    key = _CONFIGURED_KEY_BYTES
    split = len(key) // 2
    first_chunk = b"visible-before-key " + key[:split]
    second_chunk = key[split:] + b" trailing ordinary text"
    gate = threading.Event()
    with (
        ChunkedResponseUpstream(
            chunks=(first_chunk, second_chunk),
            chunk_gates=(None, gate),
            content_type="text/plain",
        ) as upstream,
        _start_broker(module, upstream) as handle,
        httpx.Client(
            base_url=getattr(handle, "base_url", f"http://{handle.host}:{handle.port}"),
            timeout=httpx.Timeout(5.0),
        ) as client,
        client.stream(
            "POST",
            RESPONSES_PATH,
            json={"model": "gpt-stub", "input": "ping", "stream": True},
            headers=_auth_headers(handle.token),
        ) as response,
    ):
        assert response.status_code == HTTPStatus.OK
        pieces = response.iter_bytes()
        try:
            first_observed = next(pieces)
        finally:
            gate.set()
        rest_observed = b"".join(pieces)
    assert first_observed == b"visible-before-key "
    assert first_observed + rest_observed == (
        b"visible-before-key " + _SENTINEL_BYTES + b" trailing ordinary text"
    )


def _upgrade_headers(auth_kind: str, token: str, connection: str) -> dict[str, str]:
    headers = {
        "Connection": connection,
        "Upgrade": "websocket",
        "Sec-WebSocket-Version": "13",
        "Sec-WebSocket-Key": base64.b64encode(b"mergecraft-nonce").decode(),
        "openai-beta": "responses_websockets=2026-02-06",
    }
    if auth_kind == "valid":
        headers["Authorization"] = f"Bearer {token}"
    if auth_kind == "wrong":
        headers["Authorization"] = "Bearer wrong-broker-token"
    return headers


@pytest.mark.parametrize(
    ("auth_kind", "connection", "expected_status", "expected_detail"),
    [
        pytest.param(
            "valid",
            "Upgrade",
            HTTPStatus.UPGRADE_REQUIRED,
            "websocket upgrade refused",
            id="valid-bearer-upgrade-refused",
        ),
        pytest.param(
            "valid",
            "keep-alive, Upgrade",
            HTTPStatus.UPGRADE_REQUIRED,
            "websocket upgrade refused",
            id="valid-bearer-mixed-connection-refused",
        ),
        pytest.param(
            "missing",
            "Upgrade",
            HTTPStatus.UNAUTHORIZED,
            "missing or invalid bearer token",
            id="missing-bearer-checked-first",
        ),
        pytest.param(
            "wrong",
            "Upgrade",
            HTTPStatus.UNAUTHORIZED,
            "missing or invalid bearer token",
            id="wrong-bearer-checked-first",
        ),
    ],
)
def test_broker_refuses_websocket_upgrade_after_bearer_check_without_upstream_call(
    auth_kind: str,
    connection: str,
    expected_status: HTTPStatus,
    expected_detail: str,
) -> None:
    """A Codex websocket attempt is refused locally so it can fall back to HTTP."""
    module = load_broker_module()
    with MockModelUpstream() as upstream, _start_broker(module, upstream) as handle:
        connection_handle = http.client.HTTPConnection(handle.host, handle.port, timeout=10)
        try:
            connection_handle.request(
                "GET",
                RESPONSES_PATH,
                headers=_upgrade_headers(auth_kind, handle.token, connection),
            )
            raw_response = connection_handle.getresponse()
            raw_body = raw_response.read()
        finally:
            connection_handle.close()
        assert raw_response.status == expected_status
        assert expected_detail in raw_body.decode()
        assert_credential_absent(raw_body.decode())
        assert upstream.authorization_headers == []


def test_broker_logs_errors_and_full_redaction_keep_redacting_every_secret() -> None:
    """Only client answers use configured-key removal; logs/errors keep general redaction."""
    module = load_broker_module()
    redact = require_broker_symbol(module, "redact_broker_output")
    encrypted_body = f'{{"encrypted_content":"{_ENCRYPTED_CONTENT_FIXTURE}"}}'
    assert redact(encrypted_body) == '{"encrypted_content":"<redacted>"}'
    assert redact(_OTHER_RANDOM_TOKEN_FIXTURE) == REDACTION_SENTINEL

    status, body, content_type = module._error_response(
        HTTPStatus.BAD_GATEWAY,
        f"failed {_OTHER_RANDOM_TOKEN_FIXTURE}",
    )
    assert status == HTTPStatus.BAD_GATEWAY.value
    assert content_type == "application/json"
    assert body.decode() == json.dumps({"error": f"failed {REDACTION_SENTINEL}"})

    with capture_loguru_messages() as logs:
        module._broker_log(
            "warning",
            "upstream failed: {}",
            _OTHER_RANDOM_TOKEN_FIXTURE,
        )
    joined_logs = "\n".join(logs)
    assert _OTHER_RANDOM_TOKEN_FIXTURE not in joined_logs
    assert REDACTION_SENTINEL in joined_logs


def test_redact_stream_chunk_handles_non_utf8_bytes() -> None:
    """F9: non-UTF-8 bytes pass through; only the configured key is removed."""
    module = load_broker_module()
    redact = module._redact_stream_chunk
    clean = b"\xff\xfe plain \xe9"
    assert redact(clean, REAL_OPENAI_API_KEY_FIXTURE) is clean, (
        "a chunk with no configured key is returned unchanged"
    )

    token = _OTHER_RANDOM_TOKEN_FIXTURE
    key = REAL_OPENAI_API_KEY_FIXTURE
    dirty = b"\xff " + key.encode() + b" " + token.encode() + b" \xe9"
    out = redact(dirty, key)
    assert isinstance(out, bytes)
    assert key.encode() not in out
    assert token.encode() in out
    assert out == b"\xff " + _SENTINEL_BYTES + b" " + token.encode() + b" \xe9"


_CLI_MANIFEST = Path(__file__).resolve().parents[2] / "docker/agent-clis/package.json"
_CODEX_VERSION = json.loads(_CLI_MANIFEST.read_text(encoding="utf-8"))["dependencies"][
    "@openai/codex"
]
_PINNED_CODEX_CLI_VERSION_OUTPUT = f"codex-cli {_CODEX_VERSION}"


def _pinned_codex_cli() -> str | None:
    candidates = (
        str(Path(__file__).resolve().parents[2] / "docker/agent-clis/node_modules/.bin/codex"),
        shutil.which("codex") or "",
    )
    for candidate in candidates:
        if not candidate or not Path(candidate).is_file():
            continue
        try:
            completed = subprocess.run(
                [candidate, "--version"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if (
            completed.returncode == 0
            and completed.stdout.strip() == _PINNED_CODEX_CLI_VERSION_OUTPUT
        ):
            return candidate
    return None


_PINNED_CODEX_CLI = _pinned_codex_cli()


class _CodexResponsesUpstream:
    """Fake OpenAI Responses upstream validating encrypted reasoning round-trips."""

    def __init__(self) -> None:
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._host = "127.0.0.1"
        self._port = 0
        self._lock = threading.Lock()
        self.expected_encrypted: dict[str, str] = {}
        self.mismatches: list[str] = []
        self.validated_reasoning_items = 0
        self.request_count = 0
        self.post_count = 0
        self.request_methods: list[str] = []
        self.request_paths: list[str] = []
        self.request_item_types: list[list[str]] = []
        self.authorization_headers: list[str] = []

    @property
    def base_url(self) -> str:
        if self._httpd is None:
            raise RuntimeError("upstream not started")
        return f"http://{self._host}:{self._port}/v1"

    @property
    def origin(self) -> str:
        if self._httpd is None:
            raise RuntimeError("upstream not started")
        return f"http://{self._host}:{self._port}"

    def _encrypted_content(self, index: int) -> str:
        digest = hashlib.sha512(f"mergecraft-codex-encrypted-{index}".encode()).digest()
        return base64.b64encode(digest).decode()

    def start(self) -> None:
        upstream = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:
                return

            def _send_json(self, status: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _send_sse(self, events: list[dict[str, Any]]) -> None:
                body = b"".join(
                    f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode()
                    for event in events
                )
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                with upstream._lock:
                    upstream.request_count += 1
                    upstream.request_methods.append("GET")
                    upstream.request_paths.append(self.path)
                    upstream.authorization_headers.append(self.headers.get("Authorization", ""))
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {
                        "error": {
                            "message": "fake upstream rejects plain GET",
                            "type": "invalid_request_error",
                        }
                    },
                )

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw_body = self.rfile.read(length)
                with upstream._lock:
                    upstream.request_count += 1
                    upstream.post_count += 1
                    post_index = upstream.post_count
                    upstream.request_methods.append("POST")
                    upstream.request_paths.append(self.path)
                    upstream.authorization_headers.append(self.headers.get("Authorization", ""))
                request_data = json.loads(raw_body)
                item_types = [str(item.get("type")) for item in request_data.get("input", [])]
                with upstream._lock:
                    upstream.request_item_types.append(item_types)
                mismatches: list[str] = []
                validated = 0
                for item in request_data.get("input", []):
                    if item.get("type") != "reasoning":
                        continue
                    if item.get("encrypted_content") is None:
                        continue
                    item_id = str(item.get("id"))
                    if upstream.expected_encrypted.get(item_id) != item.get("encrypted_content"):
                        mismatches.append(item_id)
                    else:
                        validated += 1
                with upstream._lock:
                    upstream.mismatches.extend(mismatches)
                    upstream.validated_reasoning_items += validated
                if mismatches:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {
                            "error": {
                                "message": (
                                    f"The encrypted content for item {mismatches[0]} "
                                    "could not be verified"
                                ),
                                "type": "invalid_request_error",
                            }
                        },
                    )
                    return

                reasoning_id = f"rs_{post_index}"
                encrypted = upstream._encrypted_content(post_index)
                with upstream._lock:
                    upstream.expected_encrypted[reasoning_id] = encrypted
                reasoning_item = {
                    "id": reasoning_id,
                    "type": "reasoning",
                    "summary": [],
                    "encrypted_content": encrypted,
                }
                if post_index <= 2:
                    call_id = f"call_{post_index}"
                    tool_item = {
                        "id": f"ctc_{post_index}",
                        "type": "custom_tool_call",
                        "status": "completed",
                        "call_id": call_id,
                        "name": "exec",
                        "input": f'text("tool-step-{post_index}")',
                    }
                    self._send_sse(
                        [
                            {
                                "type": "response.created",
                                "response": {
                                    "id": f"resp_{post_index}",
                                    "object": "response",
                                    "status": "in_progress",
                                    "output": [],
                                },
                            },
                            {
                                "type": "response.output_item.added",
                                "output_index": 0,
                                "item": {
                                    "id": reasoning_id,
                                    "type": "reasoning",
                                    "summary": [],
                                },
                            },
                            {
                                "type": "response.output_item.done",
                                "output_index": 0,
                                "item": reasoning_item,
                            },
                            {
                                "type": "response.output_item.added",
                                "output_index": 1,
                                "item": {
                                    "id": f"ctc_{post_index}",
                                    "type": "custom_tool_call",
                                    "status": "in_progress",
                                    "call_id": call_id,
                                    "name": "exec",
                                    "input": "",
                                },
                            },
                            {
                                "type": "response.output_item.done",
                                "output_index": 1,
                                "item": tool_item,
                            },
                            {
                                "type": "response.completed",
                                "response": {
                                    "id": f"resp_{post_index}",
                                    "object": "response",
                                    "status": "completed",
                                    "output": [reasoning_item, tool_item],
                                },
                            },
                        ]
                    )
                    return

                message_item = {
                    "id": f"msg_{post_index}",
                    "type": "message",
                    "role": "assistant",
                    "status": "completed",
                    "content": [
                        {
                            "type": "output_text",
                            "text": "final-answer-ok",
                            "annotations": [],
                        }
                    ],
                }
                self._send_sse(
                    [
                        {
                            "type": "response.created",
                            "response": {
                                "id": f"resp_{post_index}",
                                "object": "response",
                                "status": "in_progress",
                                "output": [],
                            },
                        },
                        {
                            "type": "response.output_item.added",
                            "output_index": 0,
                            "item": {
                                "id": reasoning_id,
                                "type": "reasoning",
                                "summary": [],
                            },
                        },
                        {
                            "type": "response.output_item.done",
                            "output_index": 0,
                            "item": reasoning_item,
                        },
                        {
                            "type": "response.output_item.added",
                            "output_index": 1,
                            "item": {
                                "id": message_item["id"],
                                "type": "message",
                                "role": "assistant",
                                "status": "in_progress",
                                "content": [],
                            },
                        },
                        {
                            "type": "response.output_item.done",
                            "output_index": 1,
                            "item": message_item,
                        },
                        {
                            "type": "response.completed",
                            "response": {
                                "id": f"resp_{post_index}",
                                "object": "response",
                                "status": "completed",
                                "output": [reasoning_item, message_item],
                            },
                        },
                    ]
                )

        self._httpd = ThreadingHTTPServer((self._host, 0), _Handler)
        self._port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def __enter__(self) -> _CodexResponsesUpstream:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()


@pytest.mark.integration
@pytest.mark.skipif(
    _PINNED_CODEX_CLI is None, reason=f"pinned Codex CLI {_CODEX_VERSION} not installed"
)
def test_real_pinned_codex_cli_roundtrips_encrypted_content_through_broker(
    tmp_path: Path,
) -> None:
    """Pinned Codex CLI: websocket refused locally, then 3 tool-loop HTTP requests."""
    module = load_broker_module()
    cli = _PINNED_CODEX_CLI
    assert cli is not None
    with _CodexResponsesUpstream() as upstream:
        config = module.CredentialBrokerConfig(
            upstream_base_url=upstream.base_url,
            api_key=REAL_OPENAI_API_KEY_FIXTURE,
            run_upstream_hosts=frozenset({"127.0.0.1"}),
        )
        with module.credential_broker(config) as handle:
            codex_home = tmp_path / "codex-home"
            workdir = tmp_path / "work"
            codex_home.mkdir()
            workdir.mkdir()
            (codex_home / "config.toml").write_text(
                f'openai_base_url = "{codex_provider_base_url(handle)}"\n'
                'approval_policy = "never"\n'
                'sandbox_mode = "read-only"\n',
                encoding="utf-8",
            )
            env = {
                "PATH": os.environ.get("PATH", ""),
                "HOME": str(codex_home),
                "CODEX_HOME": str(codex_home),
                "CODEX_API_KEY": handle.token,
                "LANG": "C.UTF-8",
            }
            completed = subprocess.run(
                [
                    cli,
                    "exec",
                    "--json",
                    "--skip-git-repo-check",
                    "--sandbox",
                    "read-only",
                    "-",
                ],
                input="do two tool calls and then answer\n",
                cwd=workdir,
                env=env,
                capture_output=True,
                text=True,
                timeout=90,
                check=False,
            )
    combined_output = completed.stdout + completed.stderr
    assert completed.returncode == 0, combined_output
    assert "final-answer-ok" in completed.stdout
    assert REAL_OPENAI_API_KEY_FIXTURE not in combined_output
    assert upstream.mismatches == []
    assert upstream.validated_reasoning_items >= 3
    assert upstream.request_count >= 3
    assert upstream.request_methods == ["POST"] * upstream.request_count
    checked_paths = list(upstream.request_paths)
    assert checked_paths
    assert all(path.rstrip("/").endswith("/responses") for path in checked_paths)
    assert any("custom_tool_call" in item_types for item_types in upstream.request_item_types)
    assert any(
        "custom_tool_call_output" in item_types for item_types in upstream.request_item_types
    )
