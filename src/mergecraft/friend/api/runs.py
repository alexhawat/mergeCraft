"""The run routes: start a local review child, stream it and stop it (spec §5.8)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from mergecraft.friend.document import EditorDocument  # noqa: TC001 - Pydantic resolves the request type at runtime.
from mergecraft.friend.runs import (
    DIFF_WORKTREE,
    DiffSelection,
    RunRefused,
    RunRequest,
    list_refs,
)

if TYPE_CHECKING:
    from mergecraft.friend.runs import RunManager
    from mergecraft.friend.state import FriendState
    from mergecraft.friend.workspaces import Workspace

router = APIRouter()


class RunBody(BaseModel):
    """The page's start request: mode, confirmation, document and diff choice."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    mode: str = "dry-run"
    confirm: bool = False
    document: EditorDocument = Field(default_factory=dict)
    diff: dict[str, Any] = Field(default_factory=lambda: {"kind": DIFF_WORKTREE})


def _error(status: int, code: str, message: str, run_id: str | None = None) -> JSONResponse:
    error: dict[str, Any] = {"code": code, "message": message}
    if run_id is not None:
        error["id"] = run_id
    return JSONResponse({"error": error}, status_code=status)


#: Fixed refusal text per code. The exception's own message is never sent: a
#: caught exception must not carry stack-trace detail to the page.
_REFUSAL_MESSAGES: dict[str, str] = {
    "bad-diff": "the diff choice is not valid for this checkout",
    "bad-mode": "mode must be dry-run or review",
    "busy": "another run is active",
    "confirm-required": "a real review needs confirmation",
    "patch-too-large": "the patch is too large",
    "save-first": "save the pipeline to this checkout before running a review",
    "unknown-run": "unknown run",
}
_REFUSAL_FALLBACK = "the run request was refused"


def _refused(exc: RunRefused) -> JSONResponse:
    message = _REFUSAL_MESSAGES.get(exc.code, _REFUSAL_FALLBACK)
    return _error(exc.status, exc.code, message, exc.run_id)


def _workspace(request: Request, workspace_id: str) -> Workspace | None:
    state: FriendState = request.app.state.friend
    return state.workspace(workspace_id)


def _manager(request: Request) -> RunManager:
    state: FriendState = request.app.state.friend
    return state.runs


@router.post("/workspaces/{workspace_id}/runs")
async def start_run(request: Request, workspace_id: str, body: RunBody) -> Any:
    """Start one dry-run or confirmed review and return its run id."""
    workspace = _workspace(request, workspace_id)
    if workspace is None:
        return _error(404, "unknown-workspace", "unknown workspace")
    if workspace.kind != "local":
        return _error(409, "needs-clone", "a run needs a local checkout")
    diff = DiffSelection(
        kind=str(body.diff.get("kind") or DIFF_WORKTREE),
        base=body.diff.get("base") if isinstance(body.diff.get("base"), str) else None,
        text=body.diff.get("text") if isinstance(body.diff.get("text"), str) else None,
    )
    try:
        run_id = await _manager(request).start(
            RunRequest(
                workspace_root=workspace.root,
                mode=body.mode,
                document=body.document,
                diff=diff,
                confirm=body.confirm,
            )
        )
    except RunRefused as exc:
        return _refused(exc)
    return {"id": run_id}


@router.get("/workspaces/{workspace_id}/refs")
async def get_refs(request: Request, workspace_id: str) -> Any:
    """Return the branch names the diff selector may use for this workspace."""
    workspace = _workspace(request, workspace_id)
    if workspace is None:
        return _error(404, "unknown-workspace", "unknown workspace")
    if workspace.kind != "local":
        return _error(409, "needs-clone", "a run needs a local checkout")
    return {"refs": await list_refs(workspace.root)}


@router.get("/runs/{run_id}/events")
async def stream_events(request: Request, run_id: str) -> Any:
    """Stream a run's redacted output as server-sent events."""
    manager = _manager(request)
    if not manager.has_run(run_id):
        return _error(404, "unknown-run", "unknown run")
    return StreamingResponse(manager.events(run_id), media_type="text/event-stream")


@router.delete("/runs/{run_id}")
async def stop_run(request: Request, run_id: str) -> Any:
    """Stop a run's process group and report whether a live child was ended."""
    try:
        stopped = await _manager(request).stop(run_id)
    except RunRefused as exc:
        return _refused(exc)
    return {"id": run_id, "stopped": stopped}


__all__ = [
    "get_refs",
    "router",
    "start_run",
    "stop_run",
    "stream_events",
]
