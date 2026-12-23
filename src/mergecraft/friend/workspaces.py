"""Workspaces: one checkout or one remote repository the editor can read.

A local workspace is a checkout the server resolved itself. A remote workspace
is a temporary directory holding the two pipeline files fetched from GitHub and
their blob SHAs (spec §8). The browser only ever holds a workspace id.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mergecraft.friend.github import branch_head, contents_entry, repo_path
from mergecraft.friend.safe_files import write_pipeline_files
from mergecraft.utils.workspace import git_repo_root

if TYPE_CHECKING:
    from mergecraft.friend.state import FriendState

#: The committed pipeline file, relative to a workspace root.
CONFIG_RELATIVE_PATH = Path(".mergecraft") / "config.yaml"
#: The consumer workflow file, relative to a workspace root.
WORKFLOW_RELATIVE_PATH = Path(".github") / "workflows" / "mergecraft.yml"
#: Files larger than this are refused when a remote workspace is opened.
MAX_REMOTE_FILE_BYTES = 1024 * 1024


class UnknownRepository(Exception):
    """Raised when GitHub does not know the repository the caller named."""


class FileTooLarge(Exception):
    """Raised when a remote pipeline file is over :data:`MAX_REMOTE_FILE_BYTES`."""


class GitHubRequestFailed(Exception):
    """Raised when a GitHub call failed for a reason other than a missing file."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True, slots=True)
class Workspace:
    """A checkout the server resolved itself; the browser only holds its id."""

    id: str
    kind: str
    root: Path
    repo: str | None
    label: str
    writable: bool
    default_branch: str | None = None
    base_commit: str | None = None
    blob_shas: dict[str, str | None] = field(default_factory=dict)
    overlay: dict[str, str] = field(default_factory=dict)
    library_name: str | None = None

    @property
    def config_relative_path(self) -> Path:
        """The document's path relative to :attr:`root`.

        A library workspace's document is the named file in the library directory.
        """
        if self.kind == "library" and self.library_name is not None:
            return Path(f"{self.library_name}.yaml")
        return CONFIG_RELATIVE_PATH

    @property
    def workflow_relative_path(self) -> Path:
        """The consumer workflow's path relative to :attr:`root`."""
        return WORKFLOW_RELATIVE_PATH

    @property
    def config_path(self) -> Path:
        """The committed pipeline document inside this workspace.

        A library workspace's document is the named file in the library directory.
        """
        return self.root / self.config_relative_path

    @property
    def workflow_path(self) -> Path:
        """The consumer workflow inside this workspace."""
        return self.root / self.workflow_relative_path


def local_workspace(root: Path) -> Workspace | None:
    """Return the local workspace for *root*, or ``None`` outside a git checkout."""
    resolved = root.resolve()
    git_root = git_repo_root(str(resolved))
    if git_root is None:
        return None
    workspace_root = git_root.resolve()
    return Workspace(
        id="local",
        kind="local",
        root=workspace_root,
        repo=None,
        label=workspace_root.name or str(workspace_root),
        writable=True,
    )


def open_remote_workspace(
    state: FriendState, owner: str, name: str, *, refresh: bool = False
) -> Workspace:
    """Fetch both pipeline files into a temporary directory and return it."""
    client = state.github
    status, repository = client.api("GET", repo_path(owner, name))
    if status == 404:
        msg = f"{owner}/{name} does not exist or is not visible to this account"
        raise UnknownRepository(msg)
    if status != 200 or not isinstance(repository, dict):
        msg = f"GitHub answered {status} for {owner}/{name}"
        raise GitHubRequestFailed(status, msg)

    branch = str(repository.get("default_branch") or "main")
    ref_status, head = branch_head(client, owner, name, branch)
    if head is None:
        msg = f"GitHub answered {ref_status} for the {branch} ref"
        raise GitHubRequestFailed(ref_status, msg)
    base_commit = head

    config_text, config_sha = _fetch_file(client, owner, name, CONFIG_RELATIVE_PATH, base_commit)
    workflow_text, workflow_sha = _fetch_file(
        client, owner, name, WORKFLOW_RELATIVE_PATH, base_commit
    )
    writable = bool(repository.get("permissions", {}).get("push")) and not bool(
        repository.get("archived")
    )

    existing = _remote_for(state, owner, name)
    if existing is not None and refresh:
        existing.overlay.clear()
    if existing is not None and not existing.overlay:
        workspace = _write_remote(
            owner,
            name,
            branch,
            base_commit,
            config_text,
            workflow_text,
            config_sha,
            workflow_sha,
            writable,
            workspace_id=existing.id,
            root=existing.root,
        )
        state.replace_workspace(workspace)
        return workspace
    if existing is not None:
        return existing

    workspace_id = state.next_remote_id()
    workspace = _write_remote(
        owner,
        name,
        branch,
        base_commit,
        config_text,
        workflow_text,
        config_sha,
        workflow_sha,
        writable,
        workspace_id=workspace_id,
        root=state.remote_root() / workspace_id,
    )
    state.add_workspace(workspace)
    return workspace


def _fetch_file(
    client: Any,
    owner: str,
    name: str,
    relative: Path,
    commit: str,
) -> tuple[str | None, str | None]:
    status, payload = contents_entry(client, owner, name, relative.as_posix(), commit)
    if status == 404 or (payload is None and status == 200):
        return None, None
    if status != 200 or payload is None:
        msg = f"GitHub answered {status} for {relative.as_posix()}"
        raise GitHubRequestFailed(status, msg)
    size = payload.get("size")
    if isinstance(size, int) and size > MAX_REMOTE_FILE_BYTES:
        msg = f"{relative.as_posix()} is larger than 1 MiB"
        raise FileTooLarge(msg)
    if payload.get("encoding") != "base64":
        msg = f"{relative.as_posix()} has no inline content"
        raise FileTooLarge(msg)
    try:
        text = base64.b64decode(str(payload.get("content") or "")).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError) as exc:
        msg = f"{relative.as_posix()} is not readable text: {exc}"
        raise GitHubRequestFailed(status, msg) from None
    return text, str(payload.get("sha") or "") or None


def _write_remote(
    owner: str,
    name: str,
    branch: str,
    base_commit: str,
    config_text: str | None,
    workflow_text: str | None,
    config_sha: str | None,
    workflow_sha: str | None,
    writable: bool,
    *,
    workspace_id: str,
    root: Path,
) -> Workspace:
    # The root is this server's own cache directory, created once here; the files
    # inside it go through the one confined writer, which removes a missing one.
    root.mkdir(parents=True, exist_ok=True)
    write_pipeline_files(
        root,
        {
            CONFIG_RELATIVE_PATH.as_posix(): config_text,
            WORKFLOW_RELATIVE_PATH.as_posix(): workflow_text,
        },
    )
    return Workspace(
        id=workspace_id,
        kind="remote",
        root=root,
        repo=f"{owner}/{name}",
        label=f"{owner}/{name}",
        writable=writable,
        default_branch=branch,
        base_commit=base_commit,
        blob_shas={
            str(CONFIG_RELATIVE_PATH): config_sha,
            str(WORKFLOW_RELATIVE_PATH): workflow_sha,
        },
    )


def _remote_for(state: FriendState, owner: str, name: str) -> Workspace | None:
    target = f"{owner}/{name}".lower()
    for workspace in state.workspaces:
        if workspace.kind == "remote" and (workspace.repo or "").lower() == target:
            return workspace
    return None


def open_library_workspace(state: FriendState, name: str) -> Workspace:
    """Return the ``lib-<name>`` workspace for a saved pipeline, after reading it."""
    from mergecraft.friend.library import load as load_library

    load_library(name, directory=state.library_dir)
    workspace = Workspace(
        id=f"lib-{name}",
        kind="library",
        root=state.library_dir,
        repo=None,
        label=name,
        writable=True,
        library_name=name,
    )
    state.replace_workspace(workspace)
    return workspace


def remote_is_stale(
    workspace: Workspace,
    client: Any,
) -> tuple[str | None, str | None]:
    """Return ``(stale_file, new_head)`` for a remote workspace.

    ``stale_file`` is the relative path whose blob SHA at the default branch head
    differs from the one recorded at open, or ``None``. The branch head is read
    again here; *new_head* is the head the save should build on.
    """
    if workspace.repo is None or workspace.default_branch is None:
        return None, None
    owner, name = workspace.repo.split("/", 1)
    status, new_head = branch_head(client, owner, name, workspace.default_branch)
    if new_head is None:
        raise GitHubRequestFailed(status, f"GitHub answered {status} for the branch head")
    for key, relative in (
        ("config", str(CONFIG_RELATIVE_PATH)),
        ("workflow", str(WORKFLOW_RELATIVE_PATH)),
    ):
        remote_sha = _remote_file_sha(client, owner, name, relative, new_head)
        if remote_sha != workspace.blob_shas.get(relative):
            return key, new_head
    return None, new_head


def _remote_file_sha(client: Any, owner: str, name: str, relative: str, commit: str) -> str | None:
    status, payload = client.api("GET", repo_path(owner, name, f"contents/{relative}?ref={commit}"))
    if status == 404:
        return None
    if status != 200 or not isinstance(payload, dict):
        raise GitHubRequestFailed(status, f"GitHub answered {status} for {relative}")
    return str(payload.get("sha") or "") or None


__all__ = [
    "CONFIG_RELATIVE_PATH",
    "MAX_REMOTE_FILE_BYTES",
    "WORKFLOW_RELATIVE_PATH",
    "FileTooLarge",
    "GitHubRequestFailed",
    "UnknownRepository",
    "Workspace",
    "local_workspace",
    "open_library_workspace",
    "open_remote_workspace",
    "remote_is_stale",
]
