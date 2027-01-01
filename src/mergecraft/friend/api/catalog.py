"""The catalog route: what a roster edit can choose (spec §5.3; D4)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

import yaml
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from mergecraft.agents.lenses import get_lens, load_lens_catalog
from mergecraft.agents.registry import AgentRole
from mergecraft.config.agent_roster import AGENT_NAME_PATTERN
from mergecraft.config.yaml_unique import YamlLimitError
from mergecraft.friend.agent_limits import MAX_TIMEOUT_S
from mergecraft.friend.document import load_document
from mergecraft.friend.help_text import lens_help
from mergecraft.friend.library import LibraryError

if TYPE_CHECKING:
    from mergecraft.friend.state import FriendState
    from mergecraft.friend.workspaces import Workspace

router = APIRouter()


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


def _workspace(request: Request, workspace_id: str) -> Workspace | None:
    state: FriendState = request.app.state.friend
    return state.workspace(workspace_id)


def catalog(document: Mapping[str, Any]) -> dict[str, Any]:
    """Return the roles, lenses, providers and limits a roster edit may choose."""
    lens_ids = sorted(load_lens_catalog().all_lens_ids)
    return {
        "roles": [role.value for role in AgentRole],
        "lenses": [
            {"id": lens_id, "title": get_lens(lens_id).title, **lens_help(lens_id)}
            for lens_id in lens_ids
        ],
        "providers": _providers(document),
        "limits": {
            "agentName": AGENT_NAME_PATTERN,
            "timeoutS": {"max": MAX_TIMEOUT_S},
        },
    }


def _providers(document: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw = document.get("providers")
    entries = (
        [entry for entry in raw if isinstance(entry, Mapping)] if isinstance(raw, list) else []
    )
    top_models = document.get("models")
    slugs = [str(item) for item in top_models] if isinstance(top_models, list) else []
    providers: list[dict[str, Any]] = []
    for entry in entries:
        label = str(entry.get("label", ""))
        models: list[str] = []
        rows = entry.get("models")
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, Mapping):
                    continue
                for key in ("id", "modelId", "model"):
                    value = row.get(key)
                    if value is not None:
                        models.append(f"{label.lower()}/{value}")
                        break
        for slug in slugs:
            head = slug.split("/", 1)[0].lower()
            if head == label.lower() and slug not in models:
                models.append(slug)
        providers.append({"label": label, "harness": entry.get("harness"), "models": models})
    return providers


@router.get("/workspaces/{workspace_id}/catalog")
def get_catalog(request: Request, workspace_id: str) -> Any:
    """Return the catalog for the workspace's document."""
    workspace = _workspace(request, workspace_id)
    if workspace is None:
        return _error(404, "unknown-workspace", "unknown workspace")
    try:
        document = load_document(workspace)
    except LibraryError as exc:
        return _error(exc.status, exc.code, exc.message)
    except YamlLimitError:
        raise
    except (ValueError, yaml.YAMLError):
        return _error(422, "document", "the configuration could not be read as a mapping")
    return catalog(document)


__all__ = ["catalog", "get_catalog", "router"]
