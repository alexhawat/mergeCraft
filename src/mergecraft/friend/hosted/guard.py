"""The hosted request guard (spec §4).

Checked in this order: the bearer token under ``/api/``, the body size, the JSON
content type; static paths allow ``GET`` and ``HEAD`` only. Every response —
refusals included — carries the three headers and the one framing origin;
static responses carry ``Access-Control-Allow-Origin: *`` and no other CORS
header, API responses carry none. There is no ``Host`` or ``Origin`` check: the
only client is the host's proxy on the socket.
"""

from __future__ import annotations

import json
import secrets
from typing import TYPE_CHECKING

from starlette.datastructures import Headers, MutableHeaders

from mergecraft.friend.guard import MAX_BODY_BYTES

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Message, Receive, Scope, Send

_JSON_PREFIX = "application/json"
_API_PREFIX = "/api"
_ALLOW_ORIGIN = b"*"


class _BodyTooLarge(Exception):
    """Raised while reading a body that passes :data:`MAX_BODY_BYTES`."""


def security_policy(frame_ancestor: str) -> str:
    """Return the one ``Content-Security-Policy`` the hosted page is served with."""
    return (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
        f"connect-src 'none'; frame-ancestors {frame_ancestor}; base-uri 'none'; "
        "form-action 'none'"
    )


class HostedGuard:
    """ASGI middleware enforcing the hosted editor's trust boundary."""

    def __init__(self, app: ASGIApp, *, token: str, frame_ancestor: str) -> None:
        self.app = app
        self._authorization = f"Bearer {token}".encode()
        self._policy = security_policy(frame_ancestor).encode()
        self._headers: tuple[tuple[bytes, bytes], ...] = (
            (b"content-security-policy", self._policy),
            (b"x-content-type-options", b"nosniff"),
            (b"cache-control", b"no-store"),
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        is_api = _is_api(scope["path"])
        if is_api:
            guarded = await self._guard_api(headers, receive, send)
            if guarded is None:
                return
            await self.app(scope, guarded, self._with_headers(send, api=True))
            return

        if scope["method"] not in {"GET", "HEAD"}:
            await self._refuse(
                send, 405, "method-not-allowed", "static files are read-only", allow_origin=True
            )
            return
        await self.app(scope, receive, self._with_headers(send, api=False))

    async def _guard_api(self, headers: Headers, receive: Receive, send: Send) -> Receive | None:
        authorization = headers.get("authorization", "")
        if not secrets.compare_digest(authorization.encode(), self._authorization):
            await self._refuse(send, 401, "unauthorized", "unauthorized", allow_origin=False)
            return None

        declared = headers.get("content-length")
        if declared is not None:
            try:
                length = int(declared)
            except ValueError:
                await self._refuse(
                    send, 400, "bad-request", "invalid content-length", allow_origin=False
                )
                return None
            if length > MAX_BODY_BYTES:
                await self._refuse(
                    send, 413, "body-too-large", "request body is too large", allow_origin=False
                )
                return None
            if length > 0 and not _is_json(headers):
                await self._refuse(
                    send,
                    415,
                    "unsupported-media-type",
                    "request bodies must be JSON",
                    allow_origin=False,
                )
                return None
            return receive

        if headers.get("transfer-encoding") is None:
            return receive

        try:
            body = await _read_limited(receive)
        except _BodyTooLarge:
            await self._refuse(
                send, 413, "body-too-large", "request body is too large", allow_origin=False
            )
            return None
        if body and not _is_json(headers):
            await self._refuse(
                send,
                415,
                "unsupported-media-type",
                "request bodies must be JSON",
                allow_origin=False,
            )
            return None
        return _replay(body)

    async def _refuse(
        self,
        send: Send,
        status: int,
        code: str,
        message: str,
        *,
        allow_origin: bool,
    ) -> None:
        payload = json.dumps({"error": {"code": code, "message": message}}).encode()
        headers = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(payload)).encode()),
            *self._headers,
        ]
        if allow_origin:
            headers.append((b"access-control-allow-origin", _ALLOW_ORIGIN))
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": payload})

    def _with_headers(self, send: Send, *, api: bool) -> Send:
        async def guarded(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name in list(headers.keys()):
                    if name.lower().startswith("access-control-"):
                        del headers[name]
                for raw_name, raw_value in self._headers:
                    headers[raw_name.decode()] = raw_value.decode()
                if not api:
                    headers["access-control-allow-origin"] = _ALLOW_ORIGIN.decode()
            await send(message)

        return guarded


def _is_api(path: str) -> bool:
    return path == _API_PREFIX or path.startswith(f"{_API_PREFIX}/")


def _is_json(headers: Headers) -> bool:
    content_type = headers.get("content-type", "")
    return content_type.split(";", 1)[0].strip().lower() == _JSON_PREFIX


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


__all__ = ["HostedGuard", "security_policy"]
