"""``GET /api/repos``, ``…/status`` and the session's ``github`` block (D3, D17)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.friend.conftest import add_clone, git_repo_with_origin
from tests.friend.support_github import CONFIG_PATH, CONFIG_TEXT

ROW_KEYS = {
    "repo",
    "private",
    "archived",
    "defaultBranch",
    "hasConfig",
    "hasWorkflow",
    "clone",
    "writable",
}


def test_list_shape_and_paging(client_with_github: Any, github: Any, auth: dict[str, str]) -> None:
    for index in range(51):
        github.add_repo(f"alex/repo-{index:02d}")

    first = client_with_github.get("/api/repos?page=1", headers=auth)
    assert first.status_code == 200
    body = first.json()
    assert set(body) == {"repos", "next"}
    assert len(body["repos"]) == 50
    assert body["next"] == 2
    row = body["repos"][0]
    assert set(row) == ROW_KEYS
    assert row["repo"] == "alex/repo-00"
    assert row["defaultBranch"] == "main"
    assert row["hasConfig"] is None
    assert row["hasWorkflow"] is None
    assert row["writable"] is True

    second = client_with_github.get("/api/repos?page=2", headers=auth).json()
    assert [row["repo"] for row in second["repos"]] == ["alex/repo-50"]
    assert second["next"] is None


def test_status_fills_one_row_and_is_cached(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.pipeline_repo("alex/sample")

    first = client_with_github.get("/api/repos/alex/sample/status", headers=auth)
    assert first.status_code == 200
    body = first.json()
    assert body == {
        "hasConfig": True,
        "hasWorkflow": True,
        "shape": "2 reviewers · verifier",
        "runsOn": "GitHub Actions",
    }
    again = client_with_github.get("/api/repos/alex/sample/status", headers=auth)
    assert again.json() == body
    reads = [
        path
        for method, path in github.calls
        if method == "GET" and path.startswith("repos/alex/sample/contents/")
    ]
    assert len(reads) == 2


def test_status_without_a_workflow_says_not_set_up(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.add_repo("alex/bare", files={CONFIG_PATH: CONFIG_TEXT})
    response = client_with_github.get("/api/repos/alex/bare/status", headers=auth)
    assert response.status_code == 200
    body = response.json()
    assert body["hasWorkflow"] is False
    assert body["runsOn"] == "Not set up"


def test_status_of_an_unconfigured_repository(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.add_repo("alex/fresh", files={})
    response = client_with_github.get("/api/repos/alex/fresh/status", headers=auth)
    assert response.status_code == 200
    body = response.json()
    assert body["hasConfig"] is False
    assert body["hasWorkflow"] is False
    assert body["shape"] == "not set up"


def test_clone_is_set_for_a_repository_the_scan_found(
    client_with_github: Any,
    state_with_github: Any,
    github: Any,
    auth: dict[str, str],
    tmp_path: Path,
) -> None:
    github.pipeline_repo("alex/sample")
    clone = git_repo_with_origin(tmp_path / "clone", "git@github.com:alex/sample.git")
    from mergecraft.friend.workspaces import local_workspace

    workspace = local_workspace(clone)
    assert workspace is not None
    add_clone(state_with_github, "alex/sample", workspace)

    rows = client_with_github.get("/api/repos?page=1", headers=auth).json()["repos"]
    row = next(item for item in rows if item["repo"] == "alex/sample")
    assert row["clone"] == {"workspace": workspace.id}


def test_unavailable_client_is_503(client: Any, auth: dict[str, str]) -> None:
    response = client.get("/api/repos?page=1", headers=auth)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "github-unavailable"


def test_session_reports_the_client(client_with_github: Any, auth: dict[str, str]) -> None:
    body = client_with_github.get("/api/session", headers=auth).json()
    assert body["github"] == {"available": True, "login": "octocat"}


def test_session_reports_an_unavailable_client(client: Any, auth: dict[str, str]) -> None:
    body = client.get("/api/session", headers=auth).json()
    assert body["github"] == {"available": False, "login": None}
    assert "repos" in body["features"]


@pytest.mark.parametrize(
    "path",
    ["/api/repos?page=1", "/api/repos/alex/sample/status"],
)
def test_both_routes_need_the_token(
    client_with_github: Any, github: Any, auth: dict[str, str], path: str
) -> None:
    github.pipeline_repo("alex/sample")
    assert client_with_github.get(path).status_code == 401
    assert client_with_github.get(path, headers=auth).status_code == 200


def test_open_needs_the_token(client_with_github: Any, github: Any, auth: dict[str, str]) -> None:
    github.pipeline_repo("alex/sample")
    assert client_with_github.post("/api/repos/alex/sample/open").status_code == 401
    assert client_with_github.post("/api/repos/alex/sample/open", headers=auth).status_code == 200


def test_unavailable_client_cannot_open(client: Any, auth: dict[str, str]) -> None:
    response = client.post("/api/repos/alex/sample/open", headers=auth)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "github-unavailable"


def test_unknown_repository_is_404(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.pipeline_repo("alex/sample")
    assert client_with_github.post("/api/repos/alex/missing/open", headers=auth).status_code == 404


def test_a_read_only_repository_row_is_not_writable(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.pipeline_repo("alex/readonly", can_push=False)
    rows = client_with_github.get("/api/repos?page=1", headers=auth).json()["repos"]
    row = next(item for item in rows if item["repo"] == "alex/readonly")
    assert row["writable"] is False
