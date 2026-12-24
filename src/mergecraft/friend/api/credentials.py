"""Credential status for the editor (spec §9)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, cast

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, SecretStr

from mergecraft.cli.auth_cmd import set_gh_secret, write_env_value
from mergecraft.cli.local_env import local_env_path_for_cwd
from mergecraft.friend.credentials import clear_github_cache, repo_slug, status
from mergecraft.friend.safe_files import UnsafePath, confined_path

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.friend.state import FriendState
    from mergecraft.friend.workspaces import Workspace

router = APIRouter()

#: The largest value the route accepts, in bytes (spec §5.6).
MAX_SECRET_BYTES = 8192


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


__all__ = ["CredentialRequest", "get_credentials", "put_credential", "router"]


class CredentialRequest(BaseModel):
    """A pasted key and where it should be written. The value is a ``SecretStr``."""

    model_config = ConfigDict(extra="forbid")

    value: SecretStr
    scope: Literal["github", "local", "both"] = "github"


class WriteFailure(Exception):
    """A writer refused or raised; only the secret name is carried forward."""

    def __init__(self, name: str) -> None:
        super().__init__(f"could not write {name}")
        self.name = name


def _normalise(value: SecretStr) -> tuple[str, str | None]:
    """Return the value to write and (when refused) a message that never echoes it."""
    raw = value.get_secret_value()
    text = raw[:-1] if raw.endswith("\n") else raw
    if not text:
        return "", "the value must not be empty"
    if "\n" in text or "\r" in text:
        return "", "the value must be a single line"
    if len(text.encode("utf-8")) > MAX_SECRET_BYTES:
        return "", f"the value must be at most {MAX_SECRET_BYTES} bytes"
    if text != text.strip():
        return "", "the value must not start or end with whitespace"
    return text, None


def _write_secret(name: str, secret: str, repo_slug: str) -> None:
    try:
        written = set_gh_secret(name=name, value=secret, repo_slug=repo_slug)
    except Exception:
        raise WriteFailure(name) from None
    if not written:
        raise WriteFailure(name)


def _write_env(name: str, secret: str, env_path: Path, workspace: Workspace) -> None:
    """Write one value into the workspace's ``.env``, refusing a symlinked file.

    ``MERGECRAFT_ENV`` names its own file and the operator has taken the choice
    (``cli/local_env.py`` documents that); the workspace ``.env`` does not, so a
    link where it belongs is refused like any other pipeline path.
    """
    target = env_path
    if env_path == workspace.root / ".env":
        try:
            target = confined_path(workspace.root, ".env")
        except UnsafePath:
            raise WriteFailure(name) from None
    try:
        written = write_env_value(target, name, secret)
    except Exception:
        raise WriteFailure(name) from None
    if not written:
        raise WriteFailure(name)


@router.put("/workspaces/{workspace_id}/credentials/{provider}")
def put_credential(
    request: Request, workspace_id: str, provider: str, body: CredentialRequest
) -> Any:
    """Set one provider's key through the CLI writers; nothing else is written."""
    state = _state(request)
    workspace: Workspace | None = state.workspace(workspace_id)
    if workspace is None:
        return _error(404, "unknown-workspace", "unknown workspace")
    wanted = provider.strip().lower()
    row = next((item for item in status(workspace, state) if item.provider == wanted), None)
    if row is None:
        return _error(404, "unknown-provider", "the roster does not name this provider")
    if row.auth_kind != "api_key":
        return JSONResponse(
            {
                "error": {
                    "code": "terminal-required",
                    "message": "this provider signs in from a terminal",
                },
                "terminalCommand": row.terminal_command,
            },
            status_code=409,
        )
    secret, problem = _normalise(body.value)
    if problem is not None:
        return _error(400, "invalid-value", problem)
    slug = repo_slug(workspace)
    needs_github = body.scope in {"github", "both"}
    needs_local = body.scope in {"local", "both"}
    if needs_local and workspace.kind != "local":
        return _error(409, "local-not-available", "only a local checkout has a .env")
    written: list[str] = []
    for name in row.secret_names:
        try:
            if needs_github:
                if slug is None:
                    return _error(409, "no-repository", "this workspace has no GitHub repository")
                _write_secret(name, secret, slug)
            if needs_local:
                _write_env(name, secret, local_env_path_for_cwd(workspace.root), workspace)
        except WriteFailure:
            return _error(502, "write-failed", f"could not write {name}")
        written.append(name)
    clear_github_cache(slug)
    return {"written": written}
