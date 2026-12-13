"""Append-only router registry.

Each feature plan adds one line to ``ROUTERS``; ``server.py`` mounts every
router under ``/api`` and ``GET /api/session`` reports the names as
``features`` so the page hides what is not mounted.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from mergecraft.friend.api.catalog import router as catalog_router
from mergecraft.friend.api.credentials import router as credentials_router
from mergecraft.friend.api.library import router as library_router
from mergecraft.friend.api.my_ci import router as my_ci_router
from mergecraft.friend.api.pipeline import router as pipeline_router
from mergecraft.friend.api.repos import router as repos_router
from mergecraft.friend.api.runs import router as runs_router
from mergecraft.friend.api.save import router as save_router
from mergecraft.friend.api.session import router as session_router
from mergecraft.friend.api.stages import router as stages_router

if TYPE_CHECKING:
    from fastapi import APIRouter

ROUTERS: tuple[tuple[str, APIRouter], ...] = (
    ("session", session_router),
    ("pipeline", pipeline_router),
    ("catalog", catalog_router),
    ("stages", stages_router),
    ("repos", repos_router),
    ("save", save_router),
    ("runs", runs_router),
    ("credentials", credentials_router),
    ("library", library_router),
    ("my-ci", my_ci_router),
)

__all__ = ["ROUTERS"]
