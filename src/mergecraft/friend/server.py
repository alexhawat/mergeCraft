"""Build the local editor app."""

from __future__ import annotations

from contextlib import asynccontextmanager
from importlib.resources import files
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from mergecraft.friend.api import ROUTERS
from mergecraft.friend.guard import FriendGuard

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from mergecraft.friend.state import FriendState

_STATIC_PACKAGE = "mergecraft.friend"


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
    app.state.features = [name for name, _router in ROUTERS]
    for _name, router in ROUTERS:
        app.include_router(router, prefix="/api")
    app.mount("/", StaticFiles(directory=str(static_directory()), html=True), name="static")
    app.add_middleware(FriendGuard, token=state.token, port=state.port)
    return app


__all__ = ["create_friend_app", "static_directory"]
