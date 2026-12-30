"""The library and template routes (D8, D10, spec §5.7)."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from tests.friend.conftest import WORKFLOW_YAML

PIPELINE: dict[str, Any] = {
    "agents": {
        "reviewer": {"role": "reviewer", "modelChain": ["anthropic/claude-sonnet"]},
        "reviewer2": {
            "role": "reviewer",
            "after": "reviewer",
            "modelChain": ["anthropic/claude-sonnet"],
        },
        "verifier": {"role": "verifier", "modelChain": ["anthropic/claude-sonnet"]},
    },
    "models": ["anthropic/claude-sonnet"],
    "review": {"rosterRequired": "all"},
}


def test_list_get_put_delete(client: Any, auth: dict[str, str], library_dir: Path) -> None:
    put = client.put("/api/library/two-eyes", headers=auth, json={"document": PIPELINE})
    assert put.status_code == 200, put.text

    listing = client.get("/api/library", headers=auth)
    assert listing.status_code == 200
    rows = listing.json()
    assert [row["name"] for row in rows] == ["two-eyes"]
    assert rows[0]["summary"]
    assert rows[0]["modified"]
    assert isinstance(rows[0]["usedBy"], list)

    opened = client.get("/api/library/two-eyes", headers=auth)
    assert opened.status_code == 200
    body = opened.json()
    assert body["workspace"]["kind"] == "library"
    assert body["document"]["agents"]
    checked_stages = list(body["view"]["stages"])
    assert checked_stages
    assert all(stage["editable"] is False for stage in checked_stages)

    deleted = client.delete("/api/library/two-eyes", headers=auth)
    assert deleted.status_code == 200
    assert client.get("/api/library", headers=auth).json() == []


def test_a_library_workspace_offers_only_the_library_target(
    client: Any, auth: dict[str, str], library_dir: Path
) -> None:
    client.put("/api/library/two-eyes", headers=auth, json={"document": PIPELINE})
    opened = client.get("/api/library/two-eyes", headers=auth).json()
    workspace_id = opened["workspace"]["id"]
    targets = client.get(f"/api/workspaces/{workspace_id}/targets", headers=auth).json()
    available = [row["target"] for row in targets if row["available"]]
    assert available == ["library"]


def test_library_check_skips_wiring_and_writer_steps_by_kind(
    client: Any, auth: dict[str, str], library_dir: Path
) -> None:
    from mergecraft.friend.library import save

    pipeline = copy.deepcopy(PIPELINE)
    pipeline["agents"]["reviewer"]["modelChain"] = ["acme/only"]
    pipeline["models"] = ["acme/only"]
    save("acme", pipeline, directory=library_dir)
    path = library_dir / "acme.yaml"
    path.write_text("# keep this comment\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    workflow = library_dir / ".github" / "workflows" / "mergecraft.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text(WORKFLOW_YAML, encoding="utf-8")

    opened = client.get("/api/library/acme", headers=auth).json()
    workspace_id = opened["workspace"]["id"]
    changed = copy.deepcopy(opened["document"])
    changed.pop("review", None)
    response = client.post(
        f"/api/workspaces/{workspace_id}/pipeline/check",
        headers=auth,
        json={"document": changed},
    )
    assert response.status_code == 200, response.text
    codes = {item["code"] for item in response.json()["issues"]}
    assert "unwired-model" not in codes
    assert "comments-removed" not in codes


def test_used_by_lists_a_known_workspace_same_true_and_false(
    client: Any, auth: dict[str, str], friend_state: Any, library_dir: Path
) -> None:
    from mergecraft.config.io import load_config_dict
    from mergecraft.friend.library import pipeline_keys, save

    workspace = friend_state.workspaces[0]
    document = load_config_dict(workspace.config_path)
    same = pipeline_keys(document)
    save("same", same, directory=library_dir)

    different = copy.deepcopy(same)
    different["agents"]["reviewer"]["modelChain"] = ["anthropic/claude-opus"]
    save("different", different, directory=library_dir)

    rows = {row["name"]: row for row in client.get("/api/library", headers=auth).json()}
    same_row = next(item for item in rows["same"]["usedBy"] if item["workspace"] == workspace.id)
    different_row = next(
        item for item in rows["different"]["usedBy"] if item["workspace"] == workspace.id
    )
    assert same_row["same"] is True
    assert different_row["same"] is False


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/templates"),
        ("get", "/api/library"),
        ("get", "/api/library/anything"),
        ("put", "/api/library/anything"),
        ("delete", "/api/library/anything"),
    ],
)
def test_every_library_route_needs_the_token(client: Any, method: str, path: str) -> None:
    response = client.request(method.upper(), path, json={"document": PIPELINE})
    assert response.status_code == 401


@pytest.mark.parametrize("name", ["Upper", "a%2Fb", "..%2Fx"])
def test_a_name_that_is_not_a_plain_name_is_400(
    client: Any, auth: dict[str, str], name: str
) -> None:
    response = client.put(f"/api/library/{name}", headers=auth, json={"document": {}})
    assert response.status_code == 400


def test_get_templates_returns_the_card_shape(client: Any, auth: dict[str, str]) -> None:
    response = client.get("/api/templates", headers=auth)
    assert response.status_code == 200
    rows = response.json()
    assert len(rows) == 4
    assert {"id", "title", "summary", "shape"} <= set(rows[0])
    assert "pipeline" not in rows[0]
