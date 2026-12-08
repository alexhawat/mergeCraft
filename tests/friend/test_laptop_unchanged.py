"""The loopback editor does not change when hosted mode arrives (K-LOCAL, K-HOST 7).

These tests carry no RED marker: they pass on the base and after every wave. They
pin the loopback app's route table, its headers, its guard refusals and the
uvicorn configuration ``mergecraft friend`` builds without ``--hosted``.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from typer.testing import CliRunner

from mergecraft.cli.app import app
from tests.support.cli_text import compact_cli_text

if TYPE_CHECKING:
    from fastapi import FastAPI

ENV = {"COLUMNS": "200", "NO_COLOR": "1", "TERM": "dumb"}

#: The loopback route table recorded from ``main`` before hosted mode existed.
LAPTOP_ROUTES: list[tuple[list[str], str]] = [
    (["<mount>"], ""),
    (["GET"], "/api/library"),
    (["DELETE"], "/api/library/{name:path}"),
    (["GET"], "/api/library/{name:path}"),
    (["PUT"], "/api/library/{name:path}"),
    (["GET"], "/api/repos"),
    (["POST"], "/api/repos/{owner}/{name}/open"),
    (["GET"], "/api/repos/{owner}/{name}/status"),
    (["DELETE"], "/api/runs/{run_id}"),
    (["GET"], "/api/runs/{run_id}/events"),
    (["GET"], "/api/session"),
    (["POST"], "/api/stages/parse"),
    (["POST"], "/api/stages/render"),
    (["GET"], "/api/stages/{stage_id}/schema"),
    (["GET"], "/api/templates"),
    (["POST"], "/api/workspaces/{workspace_id}/apply"),
    (["GET"], "/api/workspaces/{workspace_id}/catalog"),
    (["GET"], "/api/workspaces/{workspace_id}/credentials"),
    (["PUT"], "/api/workspaces/{workspace_id}/credentials/{provider}"),
    (["GET"], "/api/workspaces/{workspace_id}/pipeline"),
    (["PUT"], "/api/workspaces/{workspace_id}/pipeline"),
    (["POST"], "/api/workspaces/{workspace_id}/pipeline/check"),
    (["POST"], "/api/workspaces/{workspace_id}/pipeline/edit"),
    (["POST"], "/api/workspaces/{workspace_id}/pipeline/preview"),
    (["GET"], "/api/workspaces/{workspace_id}/refs"),
    (["POST"], "/api/workspaces/{workspace_id}/runs"),
    (["POST"], "/api/workspaces/{workspace_id}/save"),
    (["POST"], "/api/workspaces/{workspace_id}/scaffold"),
    (["GET"], "/api/workspaces/{workspace_id}/targets"),
]

#: The three headers every loopback response carries, as exact strings.
LAPTOP_HEADERS = {
    "content-security-policy": "default-src 'self'; frame-ancestors 'none'",
    "x-content-type-options": "nosniff",
    "cache-control": "no-store",
}


def _route_table(application: FastAPI) -> list[tuple[list[str], str]]:
    """Return ``(methods, path)`` rows for *application*, prefixes included."""
    rows: list[tuple[list[str], str]] = []

    def walk(routes: Any, prefix: str) -> None:
        for route in routes:
            context = getattr(route, "include_context", None)
            inner = getattr(route, "original_router", None)
            if inner is not None:
                walk(inner.routes, prefix + str(getattr(context, "prefix", "") or ""))
                continue
            methods = getattr(route, "methods", None)
            path = prefix + str(getattr(route, "path", "") or "")
            rows.append((["<mount>"], path) if methods is None else (sorted(methods), path))

    walk(application.routes, "")
    return sorted(rows, key=lambda item: (item[1], item[0]))


def test_laptop_route_table_is_the_recorded_one(friend_state: Any) -> None:
    from mergecraft.friend.server import create_friend_app

    recorded = _route_table(create_friend_app(friend_state))
    assert recorded == LAPTOP_ROUTES


def test_laptop_app_has_no_hosted_route(
    friend_state: Any, client: Any, auth: dict[str, str]
) -> None:
    from mergecraft.friend.server import create_friend_app

    paths = [path for _methods, path in _route_table(create_friend_app(friend_state))]
    assert [path for path in paths if path.startswith("/api/hosted")] == []
    response = client.get("/host-origin.js", headers=auth)
    assert response.status_code == 404


def test_laptop_security_headers_are_the_recorded_bytes(client: Any, auth: dict[str, str]) -> None:
    response = client.get("/api/session", headers=auth)
    assert response.status_code == 200
    wrong = [
        (name, response.headers.get(name))
        for name, value in LAPTOP_HEADERS.items()
        if response.headers.get(name) != value
    ]
    assert wrong == []


def test_laptop_guard_still_checks_host_origin_and_token(client: Any, auth: dict[str, str]) -> None:
    foreign_host = client.get("/api/session", headers={**auth, "Host": "elsewhere.example"})
    assert foreign_host.status_code == 403
    assert foreign_host.json()["error"]["code"] == "bad-host"

    foreign_origin = client.get(
        "/api/session", headers={**auth, "Origin": "https://elsewhere.example"}
    )
    assert foreign_origin.status_code == 403
    assert foreign_origin.json()["error"]["code"] == "bad-origin"

    anonymous = client.get("/api/session")
    assert anonymous.status_code == 401
    assert anonymous.json()["error"]["code"] == "unauthorized"


def test_friend_without_hosted_gives_uvicorn_loopback_and_no_uds(
    monkeypatch: Any,
) -> None:
    import uvicorn

    from mergecraft.cli import friend_cmd

    captured: dict[str, Any] = {}

    def fake_run(self: Any) -> None:
        captured["config"] = self.config

    monkeypatch.setattr(uvicorn.Server, "run", fake_run)
    monkeypatch.setattr(friend_cmd, "select_port", lambda: 43117)
    monkeypatch.setattr(friend_cmd.webbrowser, "open", lambda _url: True)
    result = CliRunner().invoke(app, ["friend", "--no-open"], env=ENV)
    assert result.exit_code == 0
    config = captured["config"]
    assert config.host == "127.0.0.1"
    assert config.uds is None
    assert config.port == 43117


def test_help_has_no_bare_host_option() -> None:
    result = CliRunner().invoke(app, ["friend", "--help"], env=ENV)
    assert result.exit_code == 0
    text = compact_cli_text(result.stdout)
    assert re.search(r"--host(?![\w-])", text) is None
