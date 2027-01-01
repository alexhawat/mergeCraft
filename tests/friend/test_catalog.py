"""The catalog route: roles, lenses, providers and limits (spec §5.3; D4)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from tests.friend.conftest import REGISTERED_CONFIG_YAML, write_config


def _url(workspace: Any) -> str:
    return f"/api/workspaces/{workspace.id}/catalog"


@pytest.fixture
def registered_repo(friend_repo: Any) -> Any:
    """The friend repository with a registered provider row and three models."""
    write_config(friend_repo, REGISTERED_CONFIG_YAML)
    return friend_repo


def test_catalog_has_the_documented_shape(
    client: Any, auth: dict[str, str], workspace: Any
) -> None:
    response = client.get(_url(workspace), headers=auth)
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"roles", "lenses", "providers", "limits"}


def test_roles_contain_reviewer_and_verifier(
    client: Any, auth: dict[str, str], workspace: Any
) -> None:
    response = client.get(_url(workspace), headers=auth)
    assert response.status_code == 200
    body = response.json()
    assert {"reviewer", "verifier"} <= set(body["roles"])


def test_every_lens_has_an_id_and_a_title(
    client: Any, auth: dict[str, str], workspace: Any
) -> None:
    response = client.get(_url(workspace), headers=auth)
    assert response.status_code == 200
    body = response.json()
    assert body["lenses"]
    bad = [
        lens
        for lens in body["lenses"]
        if not set(lens) >= {"id", "title"}
        or not isinstance(lens["id"], str)
        or not lens["id"]
        or not isinstance(lens["title"], str)
        or not lens["title"]
    ]
    assert bad == []
    assert "security" in {lens["id"] for lens in body["lenses"]}


def test_limits_carry_the_cli_name_pattern_and_timeout_bound(
    client: Any, auth: dict[str, str], workspace: Any
) -> None:
    from mergecraft.config.agent_roster import AGENT_NAME_PATTERN

    response = client.get(_url(workspace), headers=auth)
    assert response.status_code == 200
    body = response.json()
    assert body["limits"]["agentName"] == AGENT_NAME_PATTERN
    assert body["limits"]["timeoutS"]["max"] == 900


def test_providers_list_the_document_registered_models(
    client: Any, auth: dict[str, str], workspace: Any, registered_repo: Any
) -> None:
    response = client.get(_url(workspace), headers=auth)
    assert response.status_code == 200
    body = response.json()
    providers = {provider["label"]: provider for provider in body["providers"]}
    assert set(providers) == {"anthropic"}
    anthropic = providers["anthropic"]
    assert anthropic["harness"] == "opencode"
    assert set(anthropic["models"]) == {
        "anthropic/claude-sonnet",
        "anthropic/claude-haiku",
        "anthropic/claude-opus",
    }


def test_catalog_route_needs_the_session_token(
    client: Any, auth: dict[str, str], workspace: Any
) -> None:
    response = client.get(_url(workspace))
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"
    assert client.get(_url(workspace), headers=auth).status_code == 200


@pytest.mark.parametrize("where", ["inside", "outside"])
def test_catalog_route_refuses_a_linked_config_yaml(
    tmp_path: Path,
    client: Any,
    auth: dict[str, str],
    workspace: Any,
    friend_repo: Path,
    where: str,
) -> None:
    """D10: a symlinked config.yaml answers 409 like every other route, leaking nothing."""
    label = "INSIDE_LEAK" if where == "inside" else "OUTSIDE_LEAK"
    target = friend_repo / "linked-target.yaml" if where == "inside" else tmp_path / "outside.yaml"
    target.write_text(f"providers:\n  - label: {label}\n    harness: opencode\n", encoding="utf-8")
    config = friend_repo / ".mergecraft" / "config.yaml"
    config.unlink()
    os.symlink(target, config)

    response = client.get(_url(workspace), headers=auth)

    assert response.status_code == 409, response.text
    assert response.json() == {
        "error": {
            "code": "unsafe-path",
            "message": (
                ".mergecraft/config.yaml is a symbolic link or leaves the workspace; "
                "nothing was written"
            ),
        }
    }
    assert label not in response.text


def test_catalog_route_maps_a_library_error_like_the_pipeline_route(
    client: Any, auth: dict[str, str], library_dir: Path
) -> None:
    """A missing library entry answers the pipeline route's structured 404."""
    pipeline = {
        "agents": {
            "reviewer": {"role": "reviewer", "modelChain": ["anthropic/claude-sonnet"]},
            "verifier": {"role": "verifier", "modelChain": ["anthropic/claude-sonnet"]},
        },
        "models": ["anthropic/claude-sonnet"],
    }
    put = client.put("/api/library/two-eyes", headers=auth, json={"document": pipeline})
    assert put.status_code == 200, put.text
    opened = client.get("/api/library/two-eyes", headers=auth).json()
    workspace_id = opened["workspace"]["id"]
    (library_dir / "two-eyes.yaml").unlink()

    response = client.get(f"/api/workspaces/{workspace_id}/catalog", headers=auth)

    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "not-found"


def test_operator_guidance_covers_every_bundled_lens() -> None:
    from mergecraft.agents.lenses import get_lens, load_lens_catalog
    from mergecraft.friend.api.catalog import catalog

    lenses = {entry["id"]: entry for entry in catalog({})["lenses"]}
    assert len(lenses) == 20
    assert set(lenses) == set(load_lens_catalog().all_lens_ids)
    uncovered = [
        name
        for name, entry in lenses.items()
        if set(entry) != {"id", "title", "purpose", "example"}
        or not all(isinstance(entry[k], str) and entry[k].strip() for k in ("purpose", "example"))
        or get_lens(name).rubric in str(entry)
    ]
    assert uncovered == []
    security = lenses["security"]
    assert {"injection", "CSRF", "authorization"} <= set(
        security["purpose"].replace(",", "").split()
    )
    assert "tenant" in security["example"]
