"""Credential status for the editor (spec §9)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from mergecraft.friend.credentials import status

if TYPE_CHECKING:
    from mergecraft.friend.state import FriendState
    from mergecraft.friend.workspaces import Workspace

router = APIRouter()


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status_code)


def _state(request: Request) -> FriendState:
    # reason: FastAPI stores the state object on app.state untyped
    return cast("FriendState", request.app.state.friend)


@router.get("/workspaces/{workspace_id}/credentials")
def get_credentials(request: Request, workspace_id: str) -> Any:
    """Return one credential row per provider named by the workspace's roster."""
    state = _state(request)
    workspace: Workspace | None = state.workspace(workspace_id)
    if workspace is None:
        return _error(404, "unknown-workspace", "unknown workspace")
    return [row.payload() for row in status(workspace, state)]


__all__ = ["get_credentials", "router"]
