"""The hosted app: one Unix socket, the compute router and the framing module.

``create_hosted_app`` builds a second app that shares the static files with the
loopback editor but none of its routes, state or guard. The module it answers at
``/host-origin.js`` is the one origin ``--frame-ancestor`` named, and the same
origin the security policy allows to frame the page.
"""

from __future__ import annotations

import functools
import json
import re
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from mergecraft.friend.hosted import CONTRACT_VERSION
from mergecraft.friend.hosted.api import router as compute_router
from mergecraft.friend.hosted.guard import HostedGuard
from mergecraft.friend.server import static_directory

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

_HOST = r"(?:\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?)"
_ORIGIN = re.compile(
    rf"^(?P<scheme>https?)://(?P<host>{_HOST})(?::(?P<port>[0-9]{{1,5}}))?$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class HostedSettings:
    """Everything the hosted app needs, and nothing derived from a request."""

    token: str
    frame_ancestor: str
    socket_path: Path
    token_path: Path


def parse_frame_ancestor(value: str) -> str:
    """Return the one normalised ``http(s)://host[:port]`` origin *value* names."""
    match = _ORIGIN.match(value)
    if match is None:
        msg = f"--frame-ancestor must be one http:// or https:// origin, not {value!r}"
        raise ValueError(msg)
    port = match.group("port")
    if port is not None and not 1 <= int(port) <= 65535:
        msg = f"--frame-ancestor port must be between 1 and 65535, not {port}"
        raise ValueError(msg)
    host = match.group("host").lower()
    scheme = match.group("scheme").lower()
    suffix = "" if port is None else f":{int(port)}"
    return f"{scheme}://{host}{suffix}"


def create_hosted_app(settings: HostedSettings) -> FastAPI:
    """Return the hosted app for *settings*; it serves the socket and nothing else."""

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            _remove(settings.socket_path)
            _remove(settings.token_path)

    app = FastAPI(
        title="mergecraft friend (hosted)",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.hosted = settings
    app.add_exception_handler(RequestValidationError, validation_error)
    app.include_router(compute_router, prefix="/api/hosted")
    app.add_api_route(
        "/host-origin.js",
        functools.partial(host_origin_module, settings.frame_ancestor),
        methods=["GET"],
    )
    app.mount("/", StaticFiles(directory=str(static_directory()), html=False), name="static")
    app.add_middleware(HostedGuard, token=settings.token, frame_ancestor=settings.frame_ancestor)
    return app


async def validation_error(_request: Request, exc: Exception) -> JSONResponse:
    """Answer a bad body with its first error's location and message, never a value."""
    error_rows: list[dict[str, Any]] = list(getattr(exc, "errors", list)())
    if error_rows:
        first = error_rows[0]
        location = ".".join(str(part) for part in first.get("loc", ()))
        message = f"{location}: {first.get('msg', 'invalid request')}"
    else:
        message = "invalid request"
    return JSONResponse({"error": {"code": "bad-request", "message": message}}, status_code=422)


def host_origin_module(frame_ancestor: str) -> Response:
    """Return the generated module that names the one framing origin."""
    body = f"export const HOST_ORIGIN = {json.dumps(frame_ancestor)};\n"
    return Response(content=body, media_type="text/javascript; charset=utf-8")


def _remove(path: Path) -> None:
    with suppress(FileNotFoundError):
        path.unlink()


def contract_line() -> str:
    """Return the ``--print-contract`` line for this build."""
    return str(CONTRACT_VERSION)


__all__ = [
    "HostedSettings",
    "contract_line",
    "create_hosted_app",
    "host_origin_module",
    "parse_frame_ancestor",
    "validation_error",
]
