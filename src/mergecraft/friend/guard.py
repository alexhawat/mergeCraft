"""The one request guard for the local editor (K-LOCAL 2, 3, 4 and 8).

Every request is checked in this order: ``Host``, then ``Origin`` when present,
then — under ``/api/`` — the bearer token, the JSON content type and the body
size. The guard also stamps the three response headers on every response and
removes any ``Access-Control-*`` header a downstream app might set.
"""

from __future__ import annotations

import json
import math
import secrets
from typing import TYPE_CHECKING

from starlette.datastructures import Headers, MutableHeaders

from mergecraft.config.yaml_unique import MAX_INTEGER_LENGTH, MAX_YAML_DEPTH

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Message, Receive, Scope, Send

#: Largest accepted request body, in bytes (spec §3).
MAX_BODY_BYTES = 1024 * 1024

SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"content-security-policy", b"default-src 'self'; frame-ancestors 'none'"),
    (b"x-content-type-options", b"nosniff"),
    (b"cache-control", b"no-store"),
)

_JSON_PREFIX = "application/json"


class _IntegerTooLong(Exception):
    """The JSON integer would make the saved YAML unreadable."""


def _parse_integer(text: str) -> int:
    if len(text) > MAX_INTEGER_LENGTH:
        raise _IntegerTooLong
    return int(text)


class _BodyTooLarge(Exception):
    """Raised while reading a body that passes :data:`MAX_BODY_BYTES`."""


class FriendGuard:
    """ASGI middleware enforcing the local-editor trust boundary."""

    def __init__(self, app: ASGIApp, *, token: str, port: int) -> None:
        self.app = app
        self._authorization = f"Bearer {token}".encode()
        self._hosts = frozenset({f"127.0.0.1:{port}", f"localhost:{port}"})
        self._origins = frozenset({f"http://127.0.0.1:{port}", f"http://localhost:{port}"})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        host = headers.get("host")
        if host is None or host not in self._hosts:
            await self._refuse(send, 403, "bad-host", "the request host is not this server")
            return

        origin = headers.get("origin")
        if origin is not None and origin not in self._origins:
            await self._refuse(send, 403, "bad-origin", "the request origin is not this server")
            return

        if scope["path"] == "/api" or scope["path"].startswith("/api/"):
            guarded = await self._guard_api(scope, headers, receive, send)
            if guarded is None:
                return
            await self.app(scope, guarded, self._with_headers(send))
            return

        await self.app(scope, receive, self._with_headers(send))

    async def _guard_api(
        self,
        scope: Scope,
        headers: Headers,
        receive: Receive,
        send: Send,
    ) -> Receive | None:
        """Run the ``/api/`` checks; return a replay receive, or ``None`` when refused."""
        authorization = headers.get("authorization", "")
        if not secrets.compare_digest(authorization.encode(), self._authorization):
            await self._refuse(send, 401, "unauthorized", "unauthorized")
            return None

        declared = headers.get("content-length")
        if declared is not None:
            try:
                length = int(declared)
            except ValueError:
                await self._refuse(send, 400, "bad-request", "invalid content-length")
                return None
            if length > MAX_BODY_BYTES:
                await self._refuse(send, 413, "body-too-large", "request body is too large")
                return None
            if length > 0 and not self._is_json(headers):
                await self._refuse(
                    send, 415, "unsupported-media-type", "request bodies must be JSON"
                )
                return None
            if length == 0 and "transfer-encoding" not in headers:
                return receive
        elif scope["method"] not in {"POST", "PUT", "PATCH"} and "transfer-encoding" not in headers:
            return receive

        try:
            body = await self._read_limited(receive)
        except _BodyTooLarge:
            await self._refuse(send, 413, "body-too-large", "request body is too large")
            return None
        if body and not self._is_json(headers):
            await self._refuse(send, 415, "unsupported-media-type", "request bodies must be JSON")
            return None
        try:
            valid = not body or _safe_json_body(body)
        except _IntegerTooLong:
            await self._refuse(send, 422, "bad-request", "integer literal is too long")
            return None
        if not valid:
            await self._refuse(send, 400, "bad-request", "invalid or deeply nested JSON")
            return None
        return _replay(body)

    @staticmethod
    def _is_json(headers: Headers) -> bool:
        content_type = headers.get("content-type", "")
        return content_type.split(";", 1)[0].strip().lower() == _JSON_PREFIX

    @staticmethod
    async def _read_limited(receive: Receive) -> bytes:
        chunks: list[bytes] = []
        total = 0
        while True:
            message = await receive()
            if message["type"] != "http.request":
                break
            body = message.get("body", b"")
            total += len(body)
            if total > MAX_BODY_BYTES:
                raise _BodyTooLarge
            chunks.append(body)
            if not message.get("more_body", False):
                break
        return b"".join(chunks)

    async def _refuse(self, send: Send, status: int, code: str, message: str) -> None:
        payload = json.dumps({"error": {"code": code, "message": message}}).encode()
        headers = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(payload)).encode()),
            *SECURITY_HEADERS,
        ]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": payload})

    @staticmethod
    def _with_headers(send: Send) -> Send:
        async def guarded(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name in list(headers.keys()):
                    if name.lower().startswith("access-control-"):
                        del headers[name]
                for raw_name, raw_value in SECURITY_HEADERS:
                    headers[raw_name.decode()] = raw_value.decode()
            await send(message)

        return guarded


def _safe_json_body(body: bytes) -> bool:
    """Bound nesting before the framework traverses an arbitrary document."""
    try:
        value = json.loads(body.decode("utf-8"), parse_int=_parse_integer)
    except (ValueError, RecursionError):
        return False

    def valid(item: object, depth: int) -> bool:
        if isinstance(item, (dict, list)):
            if depth >= MAX_YAML_DEPTH:
                return False
            if isinstance(item, dict):
                return all(valid(k, depth + 1) and valid(v, depth + 1) for k, v in item.items())
            return all(valid(v, depth + 1) for v in item)
        if isinstance(item, str):
            item.encode("utf-8")
        if isinstance(item, float):
            return math.isfinite(item)
        return True

    try:
        return valid(value, 0)
    except UnicodeEncodeError:
        return False


def _replay(body: bytes) -> Receive:
    """Return a receive that replays *body* once, then disconnects."""
    delivered = False

    async def receive() -> Message:
        nonlocal delivered
        if delivered:
            return {"type": "http.disconnect"}
        delivered = True
        return {"type": "http.request", "body": body, "more_body": False}

    return receive


__all__ = ["MAX_BODY_BYTES", "SECURITY_HEADERS", "FriendGuard"]
