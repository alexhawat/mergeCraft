"""Templates, the saved-pipeline library and apply (spec §5.7).

Every name reaches this module as a browser string and is checked against the
library's pattern before it touches the filesystem. No route takes a path.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import yaml
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from mergecraft.config.yaml_unique import YamlLimitError
from mergecraft.friend.api.session import workspace_payload
from mergecraft.friend.document import EditorDocument, check, issue, load_document, view
from mergecraft.friend.library import (
    LibraryError,
    apply,
    delete,
    entry_version,
    list_entries,
    load,
    missing_providers,
    pipeline_keys,
    save,
    valid_name,
)
from mergecraft.friend.templates import UnknownTemplate, list_templates, resolve
from mergecraft.friend.workspaces import open_library_workspace

router = APIRouter()


class LibraryRequest(BaseModel):
    """A document to store and whether an existing entry may be replaced."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    document: EditorDocument
    overwrite: bool = False
    hashes: dict[str, str] = Field(default_factory=dict)


class ApplySource(BaseModel):
    """Which source an apply reads: one template or one saved pipeline."""

    model_config = ConfigDict(extra="ignore")

    template: str | None = None
    library: str | None = None


class ApplyRequest(BaseModel):
    """The source an apply reads, and optionally the document the page holds."""

    source: ApplySource
    document: EditorDocument | None = None


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


def _state(request: Request) -> Any:
    return request.app.state.friend


def _summary(pipeline: Mapping[str, Any]) -> str:
    agents = pipeline.get("agents")
    rows = (
        [entry for entry in agents.values() if isinstance(entry, Mapping)]
        if isinstance(agents, Mapping)
        else []
    )
    reviewers = sum(
        1 for entry in rows if entry.get("lens") is None and entry.get("role") == "reviewer"
    )
    lenses = sum(1 for entry in rows if entry.get("lens") is not None)
    verifiers = sum(1 for entry in rows if entry.get("role") == "verifier")
    parts: list[str] = []
    if reviewers:
        parts.append(f"{reviewers} reviewer{'s' if reviewers != 1 else ''}")
    if lenses:
        parts.append(f"{lenses} lens")
    if verifiers:
        parts.append("verifier")
    return " · ".join(parts) or "empty pipeline"


def _agent_names(pipeline: Mapping[str, Any]) -> set[Any]:
    """Return the roster's names; a hand-written roster that is not a mapping has none."""
    agents = pipeline.get("agents")
    return set(agents) if isinstance(agents, Mapping) else set()


def _known_pipelines(state: Any) -> list[tuple[Any, dict[str, Any]]]:
    rows: list[tuple[Any, dict[str, Any]]] = []
    for workspace in state.workspaces:
        if workspace.kind == "library":
            continue
        try:
            document = load_document(workspace)
        except (LibraryError, ValueError, OSError, yaml.YAMLError):
            continue
        rows.append((workspace, pipeline_keys(document)))
    return rows


@router.get("/templates")
def get_templates(request: Request) -> list[dict[str, Any]]:
    """Return the four template cards, without the pipelines."""
    del request
    return list_templates()


@router.get("/library")
def list_library(request: Request) -> list[dict[str, Any]]:
    """Return every saved pipeline with its summary, the workspaces it matches and its error."""
    state = _state(request)
    known = _known_pipelines(state)
    rows: list[dict[str, Any]] = []
    for entry in list_entries(directory=state.library_dir):
        pipeline = entry["pipeline"]
        names = _agent_names(pipeline)
        broken = entry["error"] is not None
        used_by = [
            {
                "workspace": workspace.id,
                "label": workspace.label,
                "same": keys == pipeline,
            }
            for workspace, keys in known
            if not broken and _agent_names(keys) == names
        ]
        rows.append(
            {
                "name": entry["name"],
                "summary": "" if broken else _summary(pipeline),
                "modified": entry["modified"],
                "usedBy": used_by,
                "error": entry["error"],
            }
        )
    return rows


@router.get("/library/{name:path}")
def open_library(request: Request, name: str) -> Any:
    """Open one saved pipeline as a ``library`` workspace."""
    state = _state(request)
    try:
        version = entry_version(name, directory=state.library_dir)
        document = load(name, directory=state.library_dir)
        if version != entry_version(name, directory=state.library_dir):
            return _error(409, "stale-library", "The saved pipeline changed while reading it.")
        workspace = open_library_workspace(state, name)
    except LibraryError as exc:
        return _error(exc.status, exc.code, exc.message)
    return {
        "workspace": workspace_payload(workspace),
        "hashes": {"library": version},
        "document": document,
        "view": view(workspace, document),
        "issues": check(workspace, document),
    }


@router.put("/library/{name:path}")
async def put_library(request: Request, name: str, body: LibraryRequest) -> Any:
    """Hold the run manager's save slot throughout validation and writing."""
    async with request.app.state.friend.runs.save_slot() as available:
        if not available:
            return _error(409, "busy", "Wait for the active run to finish before saving.")
        return await run_in_threadpool(_put_library, request, name, body)


def _put_library(request: Request, name: str, body: LibraryRequest) -> Any:
    """Store a document's roster keys under *name*."""
    state = _state(request)
    if not valid_name(name):
        return _error(400, "invalid-name", f"invalid pipeline name {name!r}")
    path = state.library_dir / f"{name}.yaml"
    if (path.is_file() or path.is_symlink()) and not body.overwrite:
        return _error(409, "exists", f"a saved pipeline named {name!r} already exists")
    try:
        save(
            name,
            body.document,
            directory=state.library_dir,
            expected_version=body.hashes.get("library") if body.overwrite else "",
            conditional=True,
        )
    except LibraryError as exc:
        return _error(exc.status, exc.code, exc.message)
    return {"name": name}


@router.delete("/library/{name:path}")
def delete_library(request: Request, name: str) -> Any:
    """Remove one saved pipeline."""
    state = _state(request)
    try:
        delete(name, directory=state.library_dir)
    except LibraryError as exc:
        return _error(exc.status, exc.code, exc.message)
    return {"deleted": name}


@router.post("/workspaces/{workspace_id}/apply")
def apply_source(request: Request, workspace_id: str, body: ApplyRequest) -> Any:
    """Replace the roster keys of a workspace's document with a template or a pipeline."""
    state = _state(request)
    workspace = state.workspace(workspace_id)
    if workspace is None:
        return _error(404, "unknown-workspace", "unknown workspace")
    try:
        if body.source.template is not None:
            pipeline = resolve(body.source.template, workspace)["pipeline"]
        elif body.source.library is not None:
            pipeline = load(body.source.library, directory=state.library_dir)
        else:
            return _error(400, "bad-source", "name a template or a saved pipeline")
        current = body.document if body.document is not None else load_document(workspace)
    except UnknownTemplate:
        return _error(404, "unknown-template", f"unknown template {body.source.template!r}")
    except LibraryError as exc:
        return _error(exc.status, exc.code, exc.message)
    except YamlLimitError:
        raise
    except (ValueError, OSError, yaml.YAMLError):
        return _error(422, "document", "the configuration could not be read")

    document = apply(current, pipeline)
    issues = check(workspace, document)
    for label in missing_providers(current, pipeline):
        issues.append(
            issue(
                "warning",
                "provider-missing",
                "providers",
                f"provider {label!r} is not registered in this repository; "
                f"run `mergecraft provider add --label {label}`",
            )
        )
    return {
        "document": document,
        "view": view(workspace, document),
        "issues": issues,
    }


__all__ = [
    "apply_source",
    "delete_library",
    "get_templates",
    "list_library",
    "open_library",
    "put_library",
    "router",
]
