"""Scaffolding, the target list and the save route (spec §5.5)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from mergecraft.cli.init_cmd import config_template, workflow_template
from mergecraft.config.yaml_unique import safe_load_unique
from mergecraft.friend.document import (
    DocumentWriteFailed,
    EditorDocument,
    NoWorkflowFile,
    check,
    preview,
)
from mergecraft.friend.safe_files import PipelineWriteFailed
from mergecraft.friend.targets import TARGETS, Target, TargetError, TargetOptions, target_named
from mergecraft.friend.workspaces import GitHubRequestFailed

if TYPE_CHECKING:
    from mergecraft.friend.state import FriendState
    from mergecraft.friend.workspaces import Workspace

router = APIRouter()


class ScaffoldRequest(BaseModel):
    """Which template to scaffold from: ``default`` or one of the four starter ids."""

    template: str = "default"


class SaveTargetRequest(BaseModel):
    """A document, the target and what the target may need."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    document: EditorDocument
    hashes: dict[str, str] = Field(default_factory=dict)
    wire_workflow: bool = Field(default=False, alias="wireWorkflow")
    target: str
    branch: str | None = None
    title: str | None = None
    name: str | None = None
    overwrite: bool = False


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


def _state(request: Request) -> FriendState:
    # reason: FastAPI stores the state object on app.state untyped
    return cast("FriendState", request.app.state.friend)


def _workspace(request: Request, workspace_id: str) -> Workspace | None:
    return _state(request).workspace(workspace_id)


@router.post("/workspaces/{workspace_id}/scaffold")
def scaffold(request: Request, workspace_id: str, body: ScaffoldRequest) -> Any:
    """Set the document from ``init``'s config template and its workflow as an overlay."""
    workspace = _workspace(request, workspace_id)
    if workspace is None:
        return _error(404, "unknown-workspace", "unknown workspace")
    if workspace.config_path.is_file():
        return _error(409, "has-config", "this workspace already has a configuration")
    loaded = safe_load_unique(config_template()) or {}
    if not isinstance(loaded, dict):
        return _error(500, "template", "the configuration template is not a mapping")
    if body.template != "default":
        from mergecraft.friend.library import apply as apply_pipeline
        from mergecraft.friend.templates import resolve, template_ids

        if body.template not in template_ids():
            return _error(404, "unknown-template", f"unknown template {body.template!r}")
        loaded = apply_pipeline(loaded, resolve(body.template, workspace)["pipeline"])
    workspace.overlay["workflow_text"] = workflow_template()
    return {"document": loaded}


@router.get("/workspaces/{workspace_id}/targets")
def list_targets(request: Request, workspace_id: str) -> Any:
    """Return every registered target, in registry order, with its availability."""
    workspace = _workspace(request, workspace_id)
    if workspace is None:
        return _error(404, "unknown-workspace", "unknown workspace")
    state = _state(request)
    rows: list[dict[str, Any]] = []
    for target in TARGETS:
        available, reason = target.probe(workspace, state)
        rows.append({"target": target.name, "available": available, "reason": reason})
    return rows


@router.post("/workspaces/{workspace_id}/save")
async def save_workspace(request: Request, workspace_id: str, body: SaveTargetRequest) -> Any:
    """Hold the run manager's save slot throughout validation and writing."""
    async with request.app.state.friend.runs.save_slot() as available:
        if not available:
            return _error(409, "busy", "Wait for the active run to finish before saving.")
        return await run_in_threadpool(_save_workspace, request, workspace_id, body)


def _save_workspace(request: Request, workspace_id: str, body: SaveTargetRequest) -> Any:
    """Check the document, build the files and run the chosen target."""
    workspace = _workspace(request, workspace_id)
    if workspace is None:
        return _error(404, "unknown-workspace", "unknown workspace")
    target = target_named(body.target)
    if target is None:
        return _error(400, "unknown-target", f"unknown save target {body.target!r}")
    try:
        return _run_save(request, workspace, body, target)
    except (DocumentWriteFailed, PipelineWriteFailed) as exc:
        return _error(500, "write-failed", str(exc))
    except OSError:
        # A read or a GitHub call failed for a reason of its own; do not claim the
        # pipeline files are unchanged when the failure was not a write.
        return _error(500, "save-failed", "the save could not be completed; reload the page")


def _run_save(
    request: Request,
    workspace: Workspace,
    body: SaveTargetRequest,
    target: Target,
) -> Any:
    """Validate the document and hand it to *target*; unsafe paths escape to the route."""
    errors = [item for item in check(workspace, body.document) if item["severity"] == "error"]
    if errors:
        return JSONResponse(
            {
                "error": {
                    "code": "invalid-document",
                    "message": "the document has errors and cannot be saved",
                },
                "issues": errors,
            },
            status_code=422,
        )

    try:
        previewed = preview(workspace, body.document, wire_workflow=body.wire_workflow)
    except NoWorkflowFile:
        return _error(409, "no-workflow", "this workspace has no workflow file")
    wiring_errors = [item for item in previewed["issues"] if item["severity"] == "error"]
    if wiring_errors:
        return JSONResponse(
            {
                "error": {
                    "code": "invalid-document",
                    "message": "the document has errors and cannot be saved",
                },
                "issues": wiring_errors,
            },
            status_code=422,
        )
    files = list(previewed["files"])
    available, reason = target.probe(workspace, _state(request))
    if not available:
        return _error(409, "target-unavailable", reason or "this target cannot be used")

    try:
        outcome = target.save(
            workspace,
            _state(request),
            files,
            TargetOptions(
                branch=body.branch,
                title=body.title,
                hashes=dict(body.hashes),
                name=body.name,
                overwrite=body.overwrite,
                document=body.document,
            ),
        )
    except TargetError as exc:
        return _error(exc.status, exc.code, exc.message)
    except GitHubRequestFailed as exc:
        return _error(502, "github-error", exc.message)
    answer: dict[str, Any] = {"target": outcome.target, "hashes": outcome.hashes}
    if outcome.url is not None:
        answer["url"] = outcome.url
    if outcome.path is not None:
        answer["path"] = outcome.path
    return answer


__all__ = ["list_targets", "router", "save_workspace", "scaffold"]
