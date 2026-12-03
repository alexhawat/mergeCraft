"""``GET /api/session``: shape, workspaces and mounted features."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest

from mergecraft import __version__
from tests.friend.conftest import PORT, TOKEN


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_session_shape(client: Any, auth: dict[str, str]) -> None:
    response = client.get("/api/session", headers=auth)
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"version", "workspaces", "github", "features"}
    assert body["version"] == __version__
    assert body["github"] == {"available": False, "login": None}


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_local_workspace_listed_in_a_repository(
    client: Any, auth: dict[str, str], friend_repo: Path
) -> None:
    body = client.get("/api/session", headers=auth).json()
    assert [workspace["id"] for workspace in body["workspaces"]] == ["local"]
    workspace = body["workspaces"][0]
    assert workspace["kind"] == "local"
    assert workspace["hasConfig"] is True
    assert workspace["hasWorkflow"] is True
    assert workspace["writable"] is True
    assert workspace["repo"] is None


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_no_workspace_outside_a_repository(tmp_path: Path, auth: dict[str, str]) -> None:
    from fastapi.testclient import TestClient
    from mergecraft.friend.server import create_friend_app
    from mergecraft.friend.state import FriendState
    from mergecraft.friend.workspaces import local_workspace

    outside = tmp_path / "not-a-repo"
    outside.mkdir()
    assert local_workspace(outside) is None
    state = FriendState(token=TOKEN, port=PORT, workspaces=())
    app = create_friend_app(state)
    with TestClient(app, base_url=f"http://127.0.0.1:{PORT}") as client:
        body = client.get("/api/session", headers=auth).json()
    assert body["workspaces"] == []


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_features_list_the_pipeline_router(client: object, auth: dict[str, str]) -> None:
    body = client.get("/api/session", headers=auth).json()
    assert "pipeline" in body["features"]


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_friend_state_is_frozen(friend_repo: Path) -> None:
    from mergecraft.friend.state import FriendState
    from mergecraft.friend.workspaces import local_workspace

    workspace = local_workspace(friend_repo)
    assert workspace is not None
    state = FriendState(token=TOKEN, port=PORT, workspaces=(workspace,))
    with pytest.raises(dataclasses.FrozenInstanceError):
        object.__setattr__(state, "port", 1)
    assert state.token == TOKEN
