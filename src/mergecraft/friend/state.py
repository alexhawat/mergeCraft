"""Per-start server state: the token, the port, the workspaces and the client.

The state is frozen against rebinding, but three things fill in while the server
runs: remote workspaces, the status cache and the temporary directory that holds
fetched files. Those live in mutable containers or are set through
``object.__setattr__`` from a method, so ``state.current = …`` still refuses.
"""

from __future__ import annotations

import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mergecraft.friend.github import GhCliClient
from mergecraft.friend.library import default_library_dir
from mergecraft.friend.runs import RunManager

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from mergecraft.friend.github import GitHubClient
    from mergecraft.friend.workspaces import Workspace

#: How long one repository's status answer is reused.
STATUS_TTL_SECONDS = 60.0
#: How long my-ci's repository list is reused.
MY_CI_ROWS_TTL_SECONDS = 60.0


@dataclass(slots=True)
class MyCiConnection:
    """The one my-ci installation this process talks to, and what it has said.

    ``state`` is ``ok``, ``contract-mismatch``, ``not-found``, ``unauthorised``
    or ``unreachable``. ``writable`` starts ``None``: no write is sent to learn
    a token's scope, so a ``403`` to a save is what sets it ``False``.
    """

    origin: str
    client: Any
    contract: int | None
    state: str
    detail: str | None = None
    writable: bool | None = None
    reason: str | None = None
    _rows: tuple[float, list[dict[str, Any]], bool] | None = None

    @property
    def contract_one(self) -> bool:
        """Whether my-ci speaks contract 1, whose shapes this laptop must send it."""
        return self.contract == 1

    def rows(self) -> list[dict[str, Any]]:
        """Return my-ci's repository list, reused for :data:`MY_CI_ROWS_TTL_SECONDS`.

        A failed fetch is cached as an empty list for the same window, so one
        page load makes at most one my-ci attempt instead of one per row.
        """
        cached = self._rows
        if cached is not None and time.monotonic() - cached[0] < MY_CI_ROWS_TTL_SECONDS:
            return cached[1]
        from mergecraft.friend.hosted.client import MyCiError

        ok = True
        try:
            rows: list[dict[str, Any]] = list(self.client.repos())
        except MyCiError:
            rows = []
            ok = False
        self._rows = (time.monotonic(), rows, ok)
        return rows

    def rows_ok(self) -> bool:
        """Return whether the last repository-list attempt succeeded."""
        self.rows()
        return self._rows is not None and self._rows[2]

    def mark(self, repo: str | None) -> dict[str, Any] | None:
        """Return the ``myCi`` mark for *repo* when my-ci reviews it, else ``None``."""
        if self.state != "ok" or not repo:
            return None
        wanted = repo.lower()
        for row in self.rows():
            if str(row.get("repo", "")).lower() != wanted or row.get("review") is not True:
                continue
            return {
                "mode": row.get("mode"),
                "review": True,
                "reviewers": row.get("reviewers"),
                "blockers": list(row.get("blockers") or []),
            }
        return None


@dataclass(frozen=True, slots=True, init=False)
class FriendState:
    """Everything the app needs that is decided once, before it starts."""

    token: str
    port: int
    workspaces: list[Workspace]
    github: GitHubClient
    clones: dict[str, Workspace]
    library_dir: Path
    status_cache: dict[str, tuple[float, dict[str, Any]]]
    my_ci: MyCiConnection | None
    _temporary_root: tempfile.TemporaryDirectory[str] | None
    _remote_seq: int
    runs: RunManager

    def __init__(
        self,
        *,
        token: str,
        port: int,
        workspaces: Iterable[Workspace] = (),
        github: GitHubClient | None = None,
        clones: Mapping[str, Workspace] | None = None,
        runs: RunManager | None = None,
        library_dir: Path | None = None,
        my_ci: MyCiConnection | None = None,
    ) -> None:
        object.__setattr__(self, "token", token)
        object.__setattr__(self, "port", port)
        object.__setattr__(self, "workspaces", list(workspaces))
        object.__setattr__(self, "github", github if github is not None else GhCliClient())
        object.__setattr__(self, "clones", dict(clones or {}))
        object.__setattr__(
            self,
            "library_dir",
            library_dir if library_dir is not None else default_library_dir(),
        )
        object.__setattr__(self, "status_cache", {})
        object.__setattr__(self, "my_ci", my_ci)
        object.__setattr__(self, "_temporary_root", None)
        object.__setattr__(self, "_remote_seq", 0)
        object.__setattr__(self, "runs", runs if runs is not None else RunManager())

    def workspace(self, workspace_id: str) -> Workspace | None:
        """Return the workspace with *workspace_id*, or ``None`` when unknown."""
        for workspace in self.workspaces:
            if workspace.id == workspace_id:
                return workspace
        return None

    def add_workspace(self, workspace: Workspace) -> None:
        """Register *workspace* so the page can address it by id."""
        self.workspaces.append(workspace)

    def replace_workspace(self, workspace: Workspace) -> None:
        """Replace the workspace with the same id, keeping its position."""
        for index, existing in enumerate(self.workspaces):
            if existing.id == workspace.id:
                self.workspaces[index] = workspace
                return
        self.workspaces.append(workspace)

    def clone_for(self, repo: str | None) -> Workspace | None:
        """Return the known local clone of *repo*, case-insensitively."""
        if not repo:
            return None
        return self.clones.get(repo.lower())

    def next_remote_id(self) -> str:
        """Return a fresh ``remote-<n>`` id."""
        object.__setattr__(self, "_remote_seq", self._remote_seq + 1)
        return f"remote-{self._remote_seq - 1}"

    def remote_root(self) -> Path:
        """Return the temporary directory that holds every fetched workspace."""
        root = self._temporary_root
        if root is None:
            root = tempfile.TemporaryDirectory(prefix="mergecraft-friend-")
            object.__setattr__(self, "_temporary_root", root)
        return Path(root.name)

    def status_recent(self, key: str) -> dict[str, Any] | None:
        """Return the cached status for *key* while it is fresh."""
        cached = self.status_cache.get(key)
        if cached is None:
            return None
        recorded, payload = cached
        if time.monotonic() - recorded >= STATUS_TTL_SECONDS:
            return None
        return payload

    def remember_status(self, key: str, payload: dict[str, Any]) -> None:
        """Cache one repository status answer for :data:`STATUS_TTL_SECONDS`."""
        self.status_cache[key] = (time.monotonic(), payload)

    def close(self) -> None:
        """Remove the temporary directory that held fetched remote files."""
        root = self._temporary_root
        if root is not None:
            root.cleanup()
            object.__setattr__(self, "_temporary_root", None)


__all__ = ["MY_CI_ROWS_TTL_SECONDS", "STATUS_TTL_SECONDS", "FriendState", "MyCiConnection"]
