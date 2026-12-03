"""The request guard: token, Host, Origin, body limits and response headers."""

from __future__ import annotations

import pytest

from tests.friend.conftest import PORT, TOKEN

pytestmark = pytest.mark.xfail(reason="green after W2", strict=True)

FOREIGN_HOST = "evil.example:43117"
WRONG_PORT_HOST = "127.0.0.1:9999"
OWN_ORIGIN = f"http://127.0.0.1:{PORT}"
SECURITY_HEADERS = {
    "content-security-policy": "default-src 'self'; frame-ancestors 'none'",
    "x-content-type-options": "nosniff",
    "cache-control": "no-store",
}


def test_api_without_token_is_401(client: object) -> None:
    response = client.get("/api/session")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_api_with_wrong_token_is_401(client: object) -> None:
    response = client.get("/api/session", headers={"Authorization": "Bearer wrong-token"})
    assert response.status_code == 401


def test_api_with_token_is_200(client: object, auth: dict[str, str]) -> None:
    response = client.get("/api/session", headers=auth)
    assert response.status_code == 200


def test_foreign_host_is_refused(client: object, auth: dict[str, str]) -> None:
    api = client.get("/api/session", headers={**auth, "Host": FOREIGN_HOST})
    page = client.get("/", headers={"Host": FOREIGN_HOST})
    assert api.status_code == 403
    assert api.json()["error"]["code"] == "bad-host"
    assert page.status_code == 403


def test_localhost_host_is_accepted(client: object, auth: dict[str, str]) -> None:
    response = client.get("/api/session", headers={**auth, "Host": f"localhost:{PORT}"})
    assert response.status_code == 200


def test_wrong_port_in_host_is_refused(client: object, auth: dict[str, str]) -> None:
    response = client.get("/api/session", headers={**auth, "Host": WRONG_PORT_HOST})
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "bad-host"


def test_foreign_origin_is_refused(client: object, auth: dict[str, str]) -> None:
    response = client.get("/api/session", headers={**auth, "Origin": "https://evil.example"})
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "bad-origin"


def test_own_origin_is_accepted(client: object, auth: dict[str, str]) -> None:
    response = client.get("/api/session", headers={**auth, "Origin": OWN_ORIGIN})
    assert response.status_code == 200


def test_preflight_gets_no_cors_headers(client: object, auth: dict[str, str]) -> None:
    response = client.options(
        "/api/session",
        headers={
            **auth,
            "Origin": OWN_ORIGIN,
            "Access-Control-Request-Method": "GET",
        },
    )
    assert not [name for name in response.headers if name.startswith("access-control-")]


def test_body_must_be_json(client: object, auth: dict[str, str]) -> None:
    response = client.post(
        "/api/session",
        content="plain text",
        headers={**auth, "Content-Type": "text/plain"},
    )
    assert response.status_code == 415


def test_body_over_limit_is_413(client: object, auth: dict[str, str]) -> None:
    payload = b"x" * (1024 * 1024 + 1)
    response = client.post(
        "/api/session",
        content=payload,
        headers={**auth, "Content-Type": "application/json"},
    )
    assert response.status_code == 413


def test_security_headers_on_every_response(client: object, auth: dict[str, str]) -> None:
    responses = (
        client.get("/"),
        client.get("/api/session", headers=auth),
        client.get("/api/session"),
    )
    wrong = [
        f"{name}={response.headers.get(name)!r}"
        for response in responses
        for name, value in SECURITY_HEADERS.items()
        if response.headers.get(name) != value
    ]
    assert wrong == []


def test_static_needs_no_token_and_holds_none(client: object) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert TOKEN not in response.text


def test_unauthorized_body_names_no_reason(client: object) -> None:
    missing = client.get("/api/session")
    wrong = client.get("/api/session", headers={"Authorization": "Bearer wrong-token"})
    assert missing.json() == wrong.json()
