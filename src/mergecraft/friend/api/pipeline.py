"""The pipeline routes: read, check, preview and save (spec §5.2)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import yaml
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from mergecraft.config.io import config_has_yaml_comments
from mergecraft.friend.document import (
    DocumentHasErrors,
    DocumentWriteFailed,
    NoWorkflowFile,
    StaleDocument,
    WorkspaceNotWritable,
    check,
    file_hashes,
    load_document,
    preview,
    save,
    view,
)
from mergecraft.friend.library import LibraryError
from mergecraft.friend.operations import BadOperation, OperationRefused, apply
from mergecraft.friend.safe_files import UnsafePath, spool_confined_file

if TYPE_CHECKING:
    from mergecraft.friend.state import FriendState
    from mergecraft.friend.workspaces import Workspace

router = APIRouter()

_CONFIG_PATH = ".mergecraft/config.yaml"


class DocumentRequest(BaseModel):
    """A document the browser holds."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    document: dict[str, Any]


class PreviewRequest(DocumentRequest):
    """A document plus the (not yet available) workflow-wiring request."""

    wire_workflow: bool = Field(default=False, alias="wireWorkflow")


class EditRequest(DocumentRequest):
    """A document and one roster operation to apply to it."""

    op: dict[str, Any]


class SaveRequest(PreviewRequest):
    """A document, the hashes the browser was given, and the wiring request."""

    hashes: dict[str, str] = Field(default_factory=dict)


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


def _workspace(request: Request, workspace_id: str) -> Workspace | None:
    state: FriendState = request.app.state.friend
    return state.workspace(workspace_id)


def _direct_put_refused(workspace: Workspace) -> JSONResponse | None:
    if workspace.kind == "remote":
        return _error(
            403,
            "use-save",
            "a remote workspace is written through the save route, not this one",
        )
    if workspace.kind == "library":
        return _error(
            403,
            "use-save",
            "a saved pipeline is written through the library save target, not this one",
        )
    return None


@router.get("/workspaces/{workspace_id}/pipeline")
def get_pipeline(request: Request, workspace_id: str) -> Any:
    """Return the document, its hashes, the view and the issues."""
    workspace = _workspace(request, workspace_id)
    if workspace is None:
        return _error(404, "unknown-workspace", "unknown workspace")
    try:
        document = load_document(workspace)
    except LibraryError as exc:
        return _error(exc.status, exc.code, exc.message)
    except UnsafePath as exc:
        return _error(409, "unsafe-path", str(exc))
    except (ValueError, yaml.YAMLError):
        return _error(422, "document", "the configuration could not be read as a mapping")
    state: FriendState = request.app.state.friend
    try:
        return {
            "document": document,
            "hashes": file_hashes(workspace),
            "commented": _config_has_comments(workspace),
            "view": view(workspace, document, state=state),
            "issues": check(workspace, document),
        }
    except UnsafePath as exc:
        return _error(409, "unsafe-path", str(exc))


def _config_has_comments(workspace: Workspace) -> bool:
    """Return whether the workspace's configuration carries YAML comments."""
    with spool_confined_file(workspace.root, workspace.config_relative_path.as_posix()) as path:
        return config_has_yaml_comments(path)


@router.post("/workspaces/{workspace_id}/pipeline/check")
def check_pipeline(request: Request, workspace_id: str, body: DocumentRequest) -> Any:
    """Return the view and the issues for a document the page holds."""
    workspace = _workspace(request, workspace_id)
    if workspace is None:
        return _error(404, "unknown-workspace", "unknown workspace")
    state: FriendState = request.app.state.friend
    return {
        "view": view(workspace, body.document, state=state),
        "issues": check(workspace, body.document),
    }


@router.post("/workspaces/{workspace_id}/pipeline/preview")
def preview_pipeline(request: Request, workspace_id: str, body: PreviewRequest) -> Any:
    """Return the two files' before/after text and a diff; write nothing."""
    workspace = _workspace(request, workspace_id)
    if workspace is None:
        return _error(404, "unknown-workspace", "unknown workspace")
    try:
        return preview(workspace, body.document, wire_workflow=body.wire_workflow)
    except NoWorkflowFile:
        return _error(409, "no-workflow", "this workspace has no workflow file")
    except UnsafePath as exc:
        return _error(409, "unsafe-path", str(exc))


@router.post("/workspaces/{workspace_id}/pipeline/edit")
def edit_pipeline(request: Request, workspace_id: str, body: EditRequest) -> Any:
    """Apply one roster operation and return the document, view and issues."""
    workspace = _workspace(request, workspace_id)
    if workspace is None:
        return _error(404, "unknown-workspace", "unknown workspace")
    try:
        document = apply(workspace, body.document, body.op)
    except BadOperation as exc:
        return _error(400, "bad-op", str(exc))
    except OperationRefused as exc:
        return _error(422, "op-refused", str(exc))
    state: FriendState = request.app.state.friend
    return {
        "document": document,
        "view": view(workspace, document, state=state),
        "issues": check(workspace, document),
    }


@router.put("/workspaces/{workspace_id}/pipeline")
def save_pipeline(request: Request, workspace_id: str, body: SaveRequest) -> Any:
    """Write the document when the hashes match and the checks pass."""
    workspace = _workspace(request, workspace_id)
    if workspace is None:
        return _error(404, "unknown-workspace", "unknown workspace")
    refused = _direct_put_refused(workspace)
    if refused is not None:
        return refused
    try:
        hashes = save(
            workspace,
            body.document,
            body.hashes,
            wire_workflow=body.wire_workflow,
        )
    except WorkspaceNotWritable:
        return _error(403, "not-writable", "this workspace is not writable")
    except StaleDocument:
        return _error(409, "stale", "a file changed since the page was opened")
    except NoWorkflowFile:
        return _error(409, "no-workflow", "this workspace has no workflow file")
    except UnsafePath as exc:
        return _error(409, "unsafe-path", str(exc))
    except DocumentWriteFailed:
        return _error(500, "write-failed", "the pipeline files could not be written")
    except DocumentHasErrors as exc:
        return JSONResponse(
            {
                "error": {
                    "code": "invalid-document",
                    "message": "the document has errors and cannot be saved",
                },
                "issues": exc.issues,
            },
            status_code=422,
        )
    return {"hashes": hashes}


__all__ = [
    "check_pipeline",
    "edit_pipeline",
    "get_pipeline",
    "preview_pipeline",
    "router",
    "save_pipeline",
]
