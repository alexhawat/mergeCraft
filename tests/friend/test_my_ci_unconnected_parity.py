"""Convention 12: without ``--my-ci`` the app is the base's, byte for byte."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from typer.testing import CliRunner

from tests.friend.support_my_ci import TOKEN, auth, laptop_client, state_with_my_ci

if TYPE_CHECKING:
    import pytest

#: The 25 ``/api`` paths the base app served (W0.1's recording).
BASE_PATHS = {
    "/api/library",
    "/api/library/{name}",
    "/api/repos",
    "/api/repos/{owner}/{name}/open",
    "/api/repos/{owner}/{name}/status",
    "/api/runs/{run_id}",
    "/api/runs/{run_id}/events",
    "/api/session",
    "/api/stages/parse",
    "/api/stages/render",
    "/api/stages/{stage_id}/schema",
    "/api/templates",
    "/api/workspaces/{workspace_id}/apply",
    "/api/workspaces/{workspace_id}/catalog",
    "/api/workspaces/{workspace_id}/credentials",
    "/api/workspaces/{workspace_id}/credentials/{provider}",
    "/api/workspaces/{workspace_id}/pipeline",
    "/api/workspaces/{workspace_id}/pipeline/check",
    "/api/workspaces/{workspace_id}/pipeline/edit",
    "/api/workspaces/{workspace_id}/pipeline/preview",
    "/api/workspaces/{workspace_id}/refs",
    "/api/workspaces/{workspace_id}/runs",
    "/api/workspaces/{workspace_id}/save",
    "/api/workspaces/{workspace_id}/scaffold",
    "/api/workspaces/{workspace_id}/targets",
}

#: The feature list the base app reported.
BASE_FEATURES = [
    "session",
    "pipeline",
    "catalog",
    "stages",
    "repos",
    "save",
    "runs",
    "credentials",
    "library",
]


def test_route_paths_equal_the_base(friend_repo: Path) -> None:
    from mergecraft.friend.server import create_friend_app

    app = create_friend_app(state_with_my_ci(friend_repo, None))
    paths = set(app.openapi()["paths"])
    assert paths == BASE_PATHS


def test_session_body_equals_the_base(friend_repo: Path) -> None:
    client = laptop_client(state_with_my_ci(friend_repo, None))
    body = client.get("/api/session", headers=auth()).json()
    assert body["features"] == BASE_FEATURES
    assert set(body) == {"version", "workspaces", "github", "features"}
    workspace = body["workspaces"][0]
    assert set(workspace) == {
        "id",
        "kind",
        "repo",
        "label",
        "hasConfig",
        "hasWorkflow",
        "writable",
    }
    assert "myCi" not in workspace


def test_my_ci_route_is_absent(friend_repo: Path) -> None:
    client = laptop_client(state_with_my_ci(friend_repo, None))
    assert client.get("/api/my-ci", headers=auth()).status_code == 404


def test_a_repository_row_has_no_my_ci_key(friend_repo: Path, github: Any) -> None:
    github.add_repo("o/r")
    client = laptop_client(state_with_my_ci(friend_repo, None, github=github))
    row = client.get("/api/repos", headers=auth()).json()["repos"][0]
    assert "myCi" not in row


def test_unconnected_run_does_not_read_or_remove_the_token(
    monkeypatch: pytest.MonkeyPatch, friend_repo: Path
) -> None:
    import uvicorn

    from mergecraft.cli import friend_cmd
    from mergecraft.cli.app import app

    seen: dict[str, Any] = {}

    def fake_run(self: Any) -> None:
        seen["env"] = dict(os.environ)
        seen["state"] = self.config.app.state.friend

    monkeypatch.setattr(uvicorn.Server, "run", fake_run)
    monkeypatch.setattr(friend_cmd, "select_port", lambda: 43117)
    monkeypatch.setattr(friend_cmd.webbrowser, "open", lambda _url: True)
    result = CliRunner().invoke(
        app,
        ["friend", "--no-open"],
        env={
            "COLUMNS": "200",
            "NO_COLOR": "1",
            "TERM": "dumb",
            "MERGECRAFT_MY_CI_TOKEN": TOKEN,
        },
    )
    assert result.exit_code == 0, result.stderr
    assert seen["env"]["MERGECRAFT_MY_CI_TOKEN"] == TOKEN
    assert getattr(seen["state"], "my_ci", None) is None
    assert TOKEN not in result.stdout
    assert TOKEN not in result.stderr
