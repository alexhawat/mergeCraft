"""Build the local editor app."""

from __future__ import annotations

from contextlib import asynccontextmanager
from importlib.resources import files
from pathlib import Path
from typing import TYPE_CHECKING, cast

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from mergecraft.config.yaml_unique import YAML_INVALID_MESSAGE, YamlLimitError, YamlLoadError
from mergecraft.friend.api import ROUTERS
from mergecraft.friend.document import DocumentHasErrors
from mergecraft.friend.guard import FriendGuard
from mergecraft.friend.safe_files import UnsafePath

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from mergecraft.friend.state import FriendState

_STATIC_PACKAGE = "mergecraft.friend"


def document_error(_request: Request, exc: Exception) -> JSONResponse:
    """Refuse a document before workflow preview or save, with the same issues."""
    assert isinstance(exc, DocumentHasErrors)
    return JSONResponse(
        {"error": {"code": "invalid-document", "message": str(exc)}, "issues": exc.issues},
        status_code=422,
    )


def unsafe_path_response(_request: Request, exc: Exception) -> JSONResponse:
    """Answer every route with the same refusal for a linked pipeline path."""
    return JSONResponse({"error": {"code": "unsafe-path", "message": str(exc)}}, status_code=409)


def yaml_load_response(_request: Request, exc: Exception) -> JSONResponse:
    """Answer a pipeline file that is not loadable YAML, or not UTF-8, with a fixed 422."""
    code, message = "yaml-parse", YAML_INVALID_MESSAGE
    if isinstance(exc, YamlLimitError):
        code, message = "yaml-limit", exc.message
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=422)


async def validation_error(_request: Request, exc: Exception) -> JSONResponse:
    """Answer a bad body with its first error's location and message, never a value."""
    first = cast("RequestValidationError", exc).errors()[0]  # reason: this error only
    location = ".".join(str(part) for part in first.get("loc", ()))
    message = f"{location}: {first.get('msg', 'invalid request')}"
    return JSONResponse({"error": {"code": "bad-request", "message": message}}, status_code=422)


def static_directory() -> Path:
    """Return the shipped static directory as a filesystem path."""
    return Path(str(files(_STATIC_PACKAGE).joinpath("static")))


def create_friend_app(state: FriendState) -> FastAPI:
    """Return the loopback app guarded by *state*'s token and port."""

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
        await state.runs.close()
        state.close()

    app = FastAPI(
        title="mergecraft friend",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.friend = state
    routers = [
        (name, router) for name, router in ROUTERS if name != "my-ci" or state.my_ci is not None
    ]
    app.state.features = [name for name, _router in routers]
    app.add_exception_handler(DocumentHasErrors, document_error)
    app.add_exception_handler(UnsafePath, unsafe_path_response)
    app.add_exception_handler(YamlLoadError, yaml_load_response)
    app.add_exception_handler(UnicodeDecodeError, yaml_load_response)
    app.add_exception_handler(RequestValidationError, validation_error)

    for _name, router in routers:
        app.include_router(router, prefix="/api")
    app.mount("/", StaticFiles(directory=str(static_directory()), html=True), name="static")
    app.add_middleware(FriendGuard, token=state.token, port=state.port)
    return app


__all__ = ["create_friend_app", "static_directory"]
