"""The catalog route: roles, lenses, providers and limits (spec §5.3; D4)."""

from __future__ import annotations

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


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_catalog_has_the_documented_shape(
    client: Any, auth: dict[str, str], workspace: Any
) -> None:
    response = client.get(_url(workspace), headers=auth)
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"roles", "lenses", "providers", "limits"}


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_roles_contain_reviewer_and_verifier(
    client: Any, auth: dict[str, str], workspace: Any
) -> None:
    response = client.get(_url(workspace), headers=auth)
    assert response.status_code == 200
    body = response.json()
    assert {"reviewer", "verifier"} <= set(body["roles"])


@pytest.mark.xfail(reason="green after W2", strict=True)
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


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_limits_carry_the_cli_name_pattern_and_timeout_bound(
    client: Any, auth: dict[str, str], workspace: Any
) -> None:
    from mergecraft.config.agent_roster import AGENT_NAME_PATTERN

    response = client.get(_url(workspace), headers=auth)
    assert response.status_code == 200
    body = response.json()
    assert body["limits"]["agentName"] == AGENT_NAME_PATTERN
    assert body["limits"]["timeoutS"]["max"] == 900


@pytest.mark.xfail(reason="green after W2", strict=True)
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


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_catalog_route_needs_the_session_token(
    client: Any, auth: dict[str, str], workspace: Any
) -> None:
    response = client.get(_url(workspace))
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"
    assert client.get(_url(workspace), headers=auth).status_code == 200
