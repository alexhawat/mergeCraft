"""No validation error repeats submitted input, on any body route.

Every route that takes a JSON body is driven with a fake key as the whole JSON
body. The answer must be a 422 error carrying a location-bearing message and
neither the submitted text, ``input`` nor ``ctx``. Local routes are RED until
W3 installs the app-wide validation handler; hosted and my-ci routes already
answer without echoing and stay covered here.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.friend.conftest import CONFIG_YAML, write_config, write_workflow
from tests.friend.support_my_ci import (
    Stub,
    connection,
    laptop_client,
    state_with_my_ci,
)
from tests.friend.support_my_ci import auth as my_ci_auth

FAKE_KEY = "sk-FAKE-DO-NOT-ECHO-7c91"

#: Every local app route that accepts a request body.
LOCAL_BODY_ROUTES: tuple[tuple[str, str], ...] = (
    ("POST", "/api/workspaces/local/pipeline/check"),
    ("POST", "/api/workspaces/local/pipeline/preview"),
    ("POST", "/api/workspaces/local/pipeline/edit"),
    ("PUT", "/api/workspaces/local/pipeline"),
    ("POST", "/api/workspaces/local/scaffold"),
    ("POST", "/api/workspaces/local/save"),
    ("POST", "/api/workspaces/local/runs"),
    ("POST", "/api/workspaces/local/apply"),
    ("PUT", "/api/library/one"),
    ("PUT", "/api/workspaces/local/credentials/deepseek"),
    ("POST", "/api/stages/render"),
    ("POST", "/api/stages/parse"),
)

MY_CI_BODY_ROUTES: tuple[tuple[str, str], ...] = (
    ("POST", "/api/my-ci/repos/o/r/effective"),
    ("PUT", "/api/my-ci/repos/o/r/review"),
    ("POST", "/api/my-ci/compute/view"),
)

HOSTED_BODY_ROUTES: tuple[tuple[str, str], ...] = (
    ("POST", "/api/hosted/check"),
    ("POST", "/api/hosted/edit"),
    ("POST", "/api/hosted/view"),
    ("POST", "/api/hosted/route"),
    ("POST", "/api/hosted/plan"),
    ("POST", "/api/hosted/catalog"),
    ("POST", "/api/hosted/stages/schema"),
    ("POST", "/api/hosted/stages/render"),
    ("POST", "/api/hosted/stages/parse"),
)


def _assert_no_echo(response: Any) -> None:
    assert response.status_code == 422, response.text[:300]
    assert FAKE_KEY not in response.text
    payload = response.json()
    error = payload.get("error")
    assert isinstance(error, dict), response.text[:300]
    assert "input" not in error
    assert "ctx" not in error
    assert isinstance(error.get("message"), str)
    assert error["message"]


def _my_ci_client(friend_repo: Path) -> Any:
    write_config(friend_repo, CONFIG_YAML)
    write_workflow(friend_repo)
    state = state_with_my_ci(friend_repo, connection(Stub()))
    return laptop_client(state)


@pytest.mark.parametrize(("method", "path"), LOCAL_BODY_ROUTES)
@pytest.mark.xfail(reason="green after W3", strict=True)
def test_local_body_routes_never_echo_submitted_input(
    friend_repo: Path, method: str, path: str
) -> None:
    write_config(friend_repo, CONFIG_YAML)
    write_workflow(friend_repo)
    state = state_with_my_ci(friend_repo, connection(Stub()))
    client = laptop_client(state)

    response = client.request(method, path, headers=my_ci_auth(), json=FAKE_KEY)

    _assert_no_echo(response)


@pytest.mark.parametrize(("method", "path"), MY_CI_BODY_ROUTES)
def test_my_ci_body_routes_never_echo_submitted_input(
    friend_repo: Path, method: str, path: str
) -> None:
    client = _my_ci_client(friend_repo)

    response = client.request(method, path, headers=my_ci_auth(), json=FAKE_KEY)

    _assert_no_echo(response)


@pytest.mark.parametrize(("method", "path"), HOSTED_BODY_ROUTES)
def test_hosted_body_routes_never_echo_submitted_input(
    tmp_path: Path, method: str, path: str
) -> None:
    from fastapi.testclient import TestClient

    from mergecraft.friend.hosted.server import HostedSettings, create_hosted_app

    token = "hosted-test-token"
    settings = HostedSettings(
        token=token,
        frame_ancestor="http://localhost:8787",
        socket_path=tmp_path / "friend.sock",
        token_path=tmp_path / "token",
    )
    client = TestClient(
        create_hosted_app(settings),
        base_url="http://editor",
        raise_server_exceptions=False,
    )
    response = client.request(
        method,
        path,
        headers={"Authorization": f"Bearer {token}"},
        json=FAKE_KEY,
    )

    _assert_no_echo(response)


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_a_malformed_credential_body_never_echoes_the_key(friend_repo: Path) -> None:
    write_config(friend_repo, CONFIG_YAML)
    write_workflow(friend_repo)
    state = state_with_my_ci(friend_repo, connection(Stub()))
    client = laptop_client(state)

    response = client.put(
        "/api/workspaces/local/credentials/deepseek",
        headers=my_ci_auth(),
        json={"value": [FAKE_KEY], "scope": "github"},
    )

    _assert_no_echo(response)
    assert "body.value" in response.json()["error"]["message"]


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_validation_errors_carry_location_without_ctx(friend_repo: Path) -> None:
    write_config(friend_repo, CONFIG_YAML)
    write_workflow(friend_repo)
    state = state_with_my_ci(friend_repo, connection(Stub()))
    client = laptop_client(state)

    response = client.put(
        "/api/workspaces/local/credentials/deepseek",
        headers=my_ci_auth(),
        json={"value": FAKE_KEY, "scope": "nope"},
    )

    assert response.status_code == 422, response.text[:300]
    text = response.text
    payload = response.json()
    error = payload.get("error")
    assert isinstance(error, dict), text[:300]
    assert "ctx" not in error
    assert "ctx" not in text
    assert '"input"' not in text
    message = error["message"]
    assert "body.scope" in message
    assert "nope" not in message
    assert error["code"]
