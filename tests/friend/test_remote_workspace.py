"""Opening a repository without a clone (D4, D5)."""

from __future__ import annotations

from typing import Any

import yaml

from tests.friend.support_github import CONFIG_PATH, CONFIG_TEXT


def _open(client: Any, auth: dict[str, str], full_name: str = "alex/sample") -> dict[str, Any]:
    response = client.post(f"/api/repos/{full_name}/open", headers=auth)
    assert response.status_code == 200, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


def test_open_returns_a_remote_workspace_with_the_document(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.pipeline_repo("alex/sample")
    workspace = _open(client_with_github, auth)
    assert workspace["kind"] == "remote"
    assert workspace["repo"] == "alex/sample"
    assert workspace["id"].startswith("remote-")
    assert workspace["hasConfig"] is True
    assert workspace["hasWorkflow"] is True
    assert workspace["writable"] is True

    pipeline = client_with_github.get(f"/api/workspaces/{workspace['id']}/pipeline", headers=auth)
    assert pipeline.status_code == 200
    assert pipeline.json()["document"] == yaml.safe_load(CONFIG_TEXT)


def test_repository_without_a_config_opens_empty(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.add_repo("alex/fresh", files={})
    workspace = _open(client_with_github, auth, "alex/fresh")
    assert workspace["hasConfig"] is False
    document = client_with_github.get(
        f"/api/workspaces/{workspace['id']}/pipeline", headers=auth
    ).json()["document"]
    assert document == {}


def test_file_over_one_mib_is_refused(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.add_repo("alex/huge", files={CONFIG_PATH: "x" * (1024 * 1024 + 1)})
    response = client_with_github.post("/api/repos/alex/huge/open", headers=auth)
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "file-too-large"


def test_read_only_repository_opens_not_writable(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.pipeline_repo("alex/readonly", can_push=False)
    workspace = _open(client_with_github, auth, "alex/readonly")
    assert workspace["writable"] is False


def test_put_pipeline_is_forbidden_use_save(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.pipeline_repo("alex/sample")
    workspace = _open(client_with_github, auth)
    response = client_with_github.put(
        f"/api/workspaces/{workspace['id']}/pipeline",
        headers=auth,
        json={"document": {"models": ["anthropic/claude-sonnet"]}, "hashes": {}},
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "use-save"


def test_edit_and_check_work_unchanged(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.pipeline_repo("alex/sample")
    workspace = _open(client_with_github, auth)
    base = f"/api/workspaces/{workspace['id']}/pipeline"
    document = client_with_github.get(base, headers=auth).json()["document"]

    checked = client_with_github.post(f"{base}/check", headers=auth, json={"document": document})
    assert checked.status_code == 200
    assert "view" in checked.json()
    assert "issues" in checked.json()

    edited = client_with_github.post(
        f"{base}/edit",
        headers=auth,
        json={
            "document": document,
            "op": {"kind": "agent.set", "name": "reviewer", "field": "timeoutS", "value": 700},
        },
    )
    assert edited.status_code == 200
    assert edited.json()["document"]["agents"]["reviewer"]["timeoutS"] == 700


def test_a_yaml_tag_is_reported_and_nothing_is_executed(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    marker = "mergecraft-friend-tag-marker"
    github.add_repo(
        "alex/hostile",
        files={CONFIG_PATH: f"trust: !!python/object/apply:os.system ['touch {marker}']\n"},
    )
    workspace = _open(client_with_github, auth, "alex/hostile")
    response = client_with_github.get(f"/api/workspaces/{workspace['id']}/pipeline", headers=auth)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "document"


def test_the_temporary_directory_is_removed_when_the_state_is_closed(
    client_with_github: Any,
    state_with_github: Any,
    github: Any,
    auth: dict[str, str],
) -> None:
    github.pipeline_repo("alex/sample")
    workspace = _open(client_with_github, auth)
    root = state_with_github.workspace(workspace["id"]).root
    assert root.is_dir()
    close = getattr(state_with_github, "close", None)
    assert callable(close), "the state can be closed"
    close()
    assert not root.exists()


def test_opening_twice_returns_the_same_id_and_refreshes(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.pipeline_repo("alex/sample")
    first = _open(client_with_github, auth)
    github.advance(
        "alex/sample",
        CONFIG_PATH,
        CONFIG_TEXT.replace("rosterRequired: all", "rosterRequired: any"),
    )
    second = _open(client_with_github, auth)
    assert second["id"] == first["id"]
    document = client_with_github.get(
        f"/api/workspaces/{second['id']}/pipeline", headers=auth
    ).json()["document"]
    assert document["review"]["rosterRequired"] == "any"


def test_refresh_clears_a_scaffold_overlay(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.add_repo("alex/fresh", files={})
    workspace = _open(client_with_github, auth, "alex/fresh")
    scaffolded = client_with_github.post(
        f"/api/workspaces/{workspace['id']}/scaffold",
        headers=auth,
        json={"template": "default"},
    )
    assert scaffolded.status_code == 200
    github.advance("alex/fresh", CONFIG_PATH, CONFIG_TEXT)
    plain = _open(client_with_github, auth, "alex/fresh")
    assert plain["id"] == workspace["id"]
    assert plain["hasConfig"] is False
    refreshed = client_with_github.post("/api/repos/alex/fresh/open?refresh=1", headers=auth)
    assert refreshed.status_code == 200
    assert refreshed.json()["hasConfig"] is True
    document = client_with_github.get(
        f"/api/workspaces/{workspace['id']}/pipeline", headers=auth
    ).json()["document"]
    assert document == yaml.safe_load(CONFIG_TEXT)
