"""Repository list, lazy status and open-without-a-clone (spec §5.5)."""

from __future__ import annotations

import base64
import binascii
from typing import TYPE_CHECKING, Any, cast

import yaml
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from mergecraft.config.yaml_unique import YamlLimitError, safe_load_unique
from mergecraft.friend.api.session import workspace_payload
from mergecraft.friend.github import check_owner_name, contents_entry
from mergecraft.friend.safe_files import PipelineWriteFailed
from mergecraft.friend.workspaces import (
    CONFIG_RELATIVE_PATH,
    WORKFLOW_RELATIVE_PATH,
    FileTooLarge,
    GitHubRequestFailed,
    UnknownRepository,
    open_remote_workspace,
)

if TYPE_CHECKING:
    from mergecraft.friend.github import GitHubClient
    from mergecraft.friend.state import FriendState

router = APIRouter()

_PER_PAGE = 50
_LIST_QUERY = (
    "user/repos?per_page={per_page}&page={page}&sort=pushed"
    "&affiliation=owner,collaborator,organization_member"
)


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


def _unavailable() -> JSONResponse:
    return _error(
        503,
        "github-unavailable",
        "GitHub is not connected. Run `gh auth login` to list and edit your GitHub repositories.",
    )


def _client(request: Request) -> GitHubClient:
    state: FriendState = request.app.state.friend
    return state.github


def _state(request: Request) -> FriendState:
    # reason: FastAPI stores the state object on app.state untyped
    return cast("FriendState", request.app.state.friend)


def _row(state: FriendState, item: dict[str, Any]) -> dict[str, Any]:
    repo = str(item.get("full_name") or "")
    if not repo:
        owner = item.get("owner")
        login = owner.get("login") if isinstance(owner, dict) else ""
        repo = f"{login}/{item.get('name', '')}".strip("/")
    clone = state.clone_for(repo)
    permissions = item.get("permissions")
    push = permissions.get("push") if isinstance(permissions, dict) else None
    archived = bool(item.get("archived"))
    row = {
        "repo": repo,
        "private": bool(item.get("private")),
        "archived": archived,
        "defaultBranch": item.get("default_branch"),
        "hasConfig": None,
        "hasWorkflow": None,
        "clone": {"workspace": clone.id} if clone is not None else None,
        "writable": bool(push) and not archived,
    }
    mark = state.my_ci.mark(repo) if state.my_ci is not None else None
    if mark is not None:
        row["myCi"] = mark
    return row


@router.get("/repos")
def list_repos(request: Request, page: int = 1) -> Any:
    """Return one page of the account's repositories, with unknown file flags."""
    state = _state(request)
    client = state.github
    if not client.available():
        return _unavailable()
    number = page if page >= 1 else 1
    status, rows = client.api("GET", _LIST_QUERY.format(per_page=_PER_PAGE, page=number))
    if status != 200 or not isinstance(rows, list):
        return _error(502, "github-error", f"GitHub answered {status} for the repository list")
    repos = [_row(state, item) for item in rows if isinstance(item, dict)]
    next_page = number + 1 if len(rows) >= _PER_PAGE else None
    return {"repos": repos, "next": next_page}


@router.get("/repos/{owner}/{name}/status")
def repo_status(request: Request, owner: str, name: str) -> Any:
    """Fill one row: the two file flags, the pipeline shape and the runner."""
    state = _state(request)
    client = state.github
    if not client.available():
        return _unavailable()
    try:
        check_owner_name(owner, name)
    except ValueError as exc:
        return _error(400, "invalid-repo", str(exc))
    key = f"{owner.lower()}/{name.lower()}"
    cached = state.status_recent(key)
    if cached is not None:
        return cached

    config_text = _content(client, owner, name, CONFIG_RELATIVE_PATH.as_posix())
    if isinstance(config_text, JSONResponse):
        return config_text
    workflow_text = _content(client, owner, name, WORKFLOW_RELATIVE_PATH.as_posix())
    if isinstance(workflow_text, JSONResponse):
        return workflow_text
    payload = {
        "hasConfig": config_text is not None,
        "hasWorkflow": workflow_text is not None,
        "shape": _shape(config_text),
        "runsOn": "GitHub Actions" if workflow_text is not None else "Not set up",
    }
    state.remember_status(key, payload)
    return payload


def _content(client: GitHubClient, owner: str, name: str, path: str) -> str | JSONResponse | None:
    status, payload = contents_entry(client, owner, name, path)
    if status == 404:
        return None
    if status != 200 or payload is None:
        return _error(502, "github-error", f"GitHub answered {status} for {path}")
    if payload.get("encoding") != "base64":
        return None
    try:
        return base64.b64decode(str(payload.get("content") or "")).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        return None


def _shape(config_text: str | None) -> str:
    if config_text is None:
        return "not set up"
    try:
        document = safe_load_unique(config_text) or {}
    except YamlLimitError:
        raise
    except yaml.YAMLError:
        return "unreadable"
    agents = document.get("agents") if isinstance(document, dict) else None
    if not isinstance(agents, dict):
        agents = {}
    reviewers = lenses = verifiers = 0
    for name, entry in agents.items():
        if not isinstance(entry, dict):
            continue
        role = str(entry.get("role") or ("verifier" if "verifier" in str(name) else "reviewer"))
        if role == "verifier":
            verifiers += 1
        elif entry.get("lens"):
            lenses += 1
        else:
            reviewers += 1
    parts = [f"{reviewers} reviewer{'s' if reviewers != 1 else ''}"]
    if lenses:
        parts.append(f"{lenses} lens{'es' if lenses != 1 else ''}")
    parts.append("verifier" if verifiers else "no verifier")
    return " · ".join(parts)


@router.post("/repos/{owner}/{name}/open")
def open_repo(request: Request, owner: str, name: str, refresh: bool = False) -> Any:
    """Fetch both files into a server-owned temporary directory."""
    state = _state(request)
    if not state.github.available():
        return _unavailable()
    try:
        check_owner_name(owner, name)
    except ValueError as exc:
        return _error(400, "invalid-repo", str(exc))
    clone = state.clone_for(f"{owner}/{name}")
    if clone is not None and clone.base_commit:
        payload = workspace_payload(clone)
        payload["baseCommit"] = clone.base_commit
        return payload
    try:
        workspace = open_remote_workspace(state, owner, name, refresh=refresh)
    except UnknownRepository as exc:
        return _error(404, "unknown-repository", str(exc))
    except FileTooLarge as exc:
        return _error(413, "file-too-large", str(exc))
    except GitHubRequestFailed as exc:
        return _error(502, "github-error", exc.message)
    except PipelineWriteFailed:
        return _error(500, "write-failed", "the workspace copy could not be written")
    payload = workspace_payload(workspace)
    payload["baseCommit"] = workspace.base_commit
    return payload


__all__ = ["list_repos", "open_repo", "repo_status", "router"]
