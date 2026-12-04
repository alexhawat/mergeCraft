"""Per-start server state: the token, the bound port and the workspaces."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mergecraft.friend.workspaces import Workspace


@dataclass(frozen=True, slots=True)
class FriendState:
    """Everything the app needs that is decided once, before it starts."""

    token: str
    port: int
    workspaces: tuple[Workspace, ...]

    def workspace(self, workspace_id: str) -> Workspace | None:
        """Return the workspace with *workspace_id*, or ``None`` when unknown."""
        for workspace in self.workspaces:
            if workspace.id == workspace_id:
                return workspace
        return None


__all__ = ["FriendState"]
