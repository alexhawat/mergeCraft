"""``GET /api/session``: version, workspaces and the mounted features."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Request

from mergecraft import __version__

if TYPE_CHECKING:
    from mergecraft.friend.state import FriendState
    from mergecraft.friend.workspaces import Workspace

router = APIRouter()


def workspace_payload(workspace: Workspace, *, my_ci: Any = None) -> dict[str, Any]:
    """Return the stable JSON shape of one workspace (spec §5.1).

    ``my_ci`` adds the ``myCi`` mark when that connection reviews the workspace's
    repository; the key is absent otherwise, so an unconnected payload is the
    base's.
    """
    payload = {
        "id": workspace.id,
        "kind": workspace.kind,
        "repo": workspace.repo,
        "label": workspace.label,
        "hasConfig": workspace.config_path.is_file(),
        "hasWorkflow": workspace.workflow_path.is_file(),
        "writable": workspace.writable,
    }
    if my_ci is not None:
        mark = my_ci.mark(workspace.repo)
        if mark is not None:
            payload["myCi"] = mark
    return payload


@router.get("/session")
def get_session(request: Request) -> dict[str, Any]:
    """Return what the page needs before it draws anything."""
    state: FriendState = request.app.state.friend
    available = state.github.available()
    return {
        "version": __version__,
        "workspaces": [workspace_payload(item, my_ci=state.my_ci) for item in state.workspaces],
        "github": {
            "available": available,
            "login": state.github.login() if available else None,
        },
        "features": list(request.app.state.features),
    }


__all__ = ["get_session", "router", "workspace_payload"]
