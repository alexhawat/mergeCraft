"""Shared helpers for the laptop-editor-connected-to-my-ci tests (D3, D4, D11).

The module imports no product symbol at import time: the product does not
exist during the RED wave. Every helper that needs one imports it inside the
function body, so the suite collects and the red lands on an assertion or on
the lazy import.
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any

import httpx

FIXTURES = Path(__file__).parent / "fixtures" / "my_ci_agent"
TOKEN = "agent-test-DO-NOT-LEAK-91c2"
ORIGIN = "https://my-ci.example"
PORT = 43117

#: The route name of each recorded answer file.
ROUTES = ("editor", "repos", "repo", "effective", "review", "decisions")

#: The refusal my-ci sends for a body it cannot read: ``detail`` and ``code``.
MY_CI_INVALID_STATUS = 422
MY_CI_INVALID_BODY: dict[str, str] = {"detail": "not valid", "code": "invalid"}


def refusing_answer() -> httpx.Response:
    """Return my-ci's own refusal for an unreadable body.

    It is my-ci's shape, not a provider's or GitHub's, so it is named here once
    instead of being written inline in a test.
    """
    return httpx.Response(MY_CI_INVALID_STATUS, json=MY_CI_INVALID_BODY)


def answer(route: str, scenario: str = "success") -> dict[str, Any]:
    """Return one recorded scenario of *route*."""
    return json.loads((FIXTURES / f"{route}.json").read_text(encoding="utf-8"))[scenario]


def route_for(method: str, path: str) -> str:
    """Return the recorded route a request path belongs to."""
    suffix = path.split("/api/agent/v1/editor", 1)[1]
    parts = [part for part in suffix.split("/") if part]
    if not parts:
        return "editor"
    if parts[0] == "decisions" and len(parts) == 1:
        return "decisions"
    if parts[0] == "repos":
        if len(parts) == 1:
            return "repos"
        if len(parts) == 3:
            return "repo"
        if parts[3] == "effective":
            return "effective"
        if parts[3] == "review":
            return "review"
    raise AssertionError(f"no recorded route for {method} {path}")


class Stub:
    """An ``httpx.MockTransport`` that answers from the recordings."""

    def __init__(self, scenarios: dict[str, str] | None = None) -> None:
        self.scenarios = dict(scenarios or {})
        self.calls: list[tuple[str, str]] = []
        self.requests: list[dict[str, Any]] = []
        self.replies: dict[tuple[str, str], tuple[int, Any]] = {}

    def reply(self, method: str, path: str, status: int, body: Any) -> None:
        """Override one exact request with *status* and *body*."""
        self.replies[(method, path)] = (status, body)

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, request.url.path))
        self.requests.append(
            {
                "method": request.method,
                "path": request.url.path,
                "body": body,
                "headers": dict(request.headers),
                "url": str(request.url),
            }
        )
        override = self.replies.get((request.method, request.url.path))
        if override is not None:
            status, payload = override
            return httpx.Response(status, json=payload)
        route = route_for(request.method, request.url.path)
        recorded = answer(route, self.scenarios.get(route, "success"))
        return httpx.Response(recorded["status"], json=recorded["body"])

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def paths(self) -> list[str]:
        return [path for _method, path in self.calls]


def client(stub: Stub, *, origin: str = ORIGIN, token: str = TOKEN) -> Any:
    """Return a real :class:`MyCiClient` over *stub*'s transport."""
    from mergecraft.friend.hosted.client import MyCiClient

    return MyCiClient(origin, token, transport=stub.transport())


def connection(
    stub: Stub | None = None,
    *,
    state: str = "ok",
    contract: int | None = 1,
    detail: str | None = None,
    origin: str = ORIGIN,
) -> Any:
    """Return a :class:`MyCiConnection` over *stub* (or a stub with no calls)."""
    from mergecraft.friend.state import MyCiConnection

    stub = stub or Stub()
    return MyCiConnection(
        origin=origin,
        client=client(stub, origin=origin),
        contract=contract,
        state=state,
        detail=detail,
    )


def state_with_my_ci(
    root: Path,
    my_ci: Any,
    *,
    github: Any = None,
    workspaces: tuple[Any, ...] | None = None,
) -> Any:
    """Build the real ``FriendState`` for *root* with *my_ci* when supported."""
    from mergecraft.friend.state import FriendState
    from mergecraft.friend.workspaces import local_workspace
    from tests.friend.support_github import UnavailableGitHub

    if workspaces is None:
        workspace = local_workspace(root)
        workspaces = (workspace,) if workspace is not None else ()
    kwargs: dict[str, Any] = {
        "token": TOKEN,
        "port": PORT,
        "workspaces": workspaces,
        "github": github if github is not None else UnavailableGitHub(),
        "my_ci": my_ci,
    }
    accepted = inspect.signature(FriendState).parameters
    return FriendState(**{key: value for key, value in kwargs.items() if key in accepted})


def laptop_client(state: Any) -> Any:
    """A ``TestClient`` for *state*, addressed through the loopback origin."""
    from fastapi.testclient import TestClient

    from mergecraft.friend.server import create_friend_app

    return TestClient(create_friend_app(state), base_url=f"http://127.0.0.1:{PORT}")


def auth() -> dict[str, str]:
    """The bearer header the page sends."""
    return {"Authorization": f"Bearer {TOKEN}"}
