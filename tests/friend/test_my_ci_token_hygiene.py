"""Convention 12: the agent token has one way in and no way out (D2, D3, D12)."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.friend.support_my_ci import (
    ORIGIN,
    TOKEN,
    Stub,
    answer,
    auth,
    connection,
    laptop_client,
    state_with_my_ci,
)

pytestmark = pytest.mark.xfail(reason="green after W3", strict=True)

MARK = "DO-NOT-LEAK"


def _logs() -> tuple[list[str], list[str], Any, Any]:
    from loguru import logger

    loguru_lines: list[str] = []
    stdlib_lines: list[str] = []

    def loguru_sink(message: Any) -> None:
        loguru_lines.append(str(message))

    class StdlibSink(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            stdlib_lines.append(record.getMessage())

    handler = StdlibSink()
    root = logging.getLogger()
    root.addHandler(handler)
    handler_id = logger.add(loguru_sink, level="TRACE", format="{message}")
    return loguru_lines, stdlib_lines, handler_id, (root, handler)


def _restore(state: Any) -> None:
    from loguru import logger

    handler_id, (root, handler) = state
    logger.remove(handler_id)
    root.removeHandler(handler)


def _app(root: Path, stub: Stub) -> Any:
    return laptop_client(state_with_my_ci(root, connection(stub)))


def test_token_is_in_no_response_body(friend_repo: Path) -> None:
    stub = Stub()
    client = _app(friend_repo, stub)
    draft = answer("effective")["request"]["body"]
    review = answer("review")["request"]["body"]
    bodies = [
        client.get("/api/session", headers=auth()).text,
        client.get("/api/my-ci", headers=auth()).text,
        client.get("/api/my-ci/repos", headers=auth()).text,
        client.get("/api/my-ci/repos/o/r", headers=auth()).text,
        client.post("/api/my-ci/repos/o/r/effective", json=draft, headers=auth()).text,
        client.put("/api/my-ci/repos/o/r/review", json=review, headers=auth()).text,
    ]
    for scenario in ("forbidden", "addon-off"):
        failing = _app(friend_repo, Stub({"editor": scenario}))
        bodies.append(failing.get("/api/my-ci", headers=auth()).text)
    assert [body for body in bodies if TOKEN in body] == []


def test_token_is_in_no_log_record(friend_repo: Path) -> None:
    loguru_lines, stdlib_lines, handler_id, root_state = _logs()
    try:
        client = _app(friend_repo, Stub())
        client.get("/api/my-ci", headers=auth())
        client.get("/api/my-ci/repos/o/r", headers=auth())
        client.get("/api/my-ci", headers={"Authorization": "Bearer wrong"})

        def boom(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError(
                f"failed {request.headers.get('authorization')}", request=request
            )

        from mergecraft.friend.hosted.client import MyCiClient, MyCiError

        broken = MyCiClient(ORIGIN, TOKEN, transport=httpx.MockTransport(boom))
        with pytest.raises(MyCiError):
            broken.meta()

        def misshapen(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"nonsense": True})

        wrong = MyCiClient(ORIGIN, TOKEN, transport=httpx.MockTransport(misshapen))
        with pytest.raises(MyCiError):
            wrong.meta()
    finally:
        _restore((handler_id, root_state))
    assert not [line for line in loguru_lines if TOKEN in line]
    assert not [line for line in stdlib_lines if TOKEN in line]


def test_token_is_in_no_exception_text(friend_repo: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(
            f"header was {request.headers.get('authorization')}", request=request
        )

    from mergecraft.friend.hosted.client import MyCiClient, MyCiError

    client = MyCiClient(ORIGIN, TOKEN, transport=httpx.MockTransport(handler))
    with pytest.raises(MyCiError) as raised:
        client.meta()
    assert MARK not in str(raised.value)
    assert MARK not in repr(raised.value)
    assert raised.value.__cause__ is None


def test_token_is_only_in_the_authorization_header_to_the_configured_origin() -> None:
    stub = Stub()
    from mergecraft.friend.hosted.client import MyCiClient

    client = MyCiClient(ORIGIN, TOKEN, transport=stub.transport())
    client.meta()
    client.repos()
    client.load("o", "r")
    urls = [request["url"] for request in stub.requests]
    authorizations = [
        value
        for request in stub.requests
        for name, value in request["headers"].items()
        if name == "authorization"
    ]
    others = [
        value
        for request in stub.requests
        for name, value in request["headers"].items()
        if name != "authorization"
    ]
    assert [url for url in urls if not url.startswith(ORIGIN)] == []
    assert authorizations == [f"Bearer {TOKEN}"] * len(stub.requests)
    assert [value for value in others if TOKEN in value] == []


def test_connection_repr_hides_the_token(friend_repo: Path) -> None:
    connection_ = connection(Stub())
    from mergecraft.friend.hosted.client import MyCiClient

    client = MyCiClient(ORIGIN, TOKEN)
    assert TOKEN not in repr(connection_)
    assert TOKEN not in repr(client)


def test_no_file_under_the_workspace_library_or_temporary_root_holds_the_token(
    friend_repo: Path,
) -> None:
    state = state_with_my_ci(friend_repo, connection(Stub()))
    laptop_client(state).get("/api/my-ci", headers=auth())
    roots = [friend_repo, state.library_dir]
    if state.workspaces:
        roots.extend(workspace.root for workspace in state.workspaces)
    texts = [
        path.read_text(encoding="utf-8", errors="ignore")
        for root in roots
        if root.exists()
        for path in root.rglob("*")
        if path.is_file()
    ]
    assert [text for text in texts if TOKEN in text] == []


def test_child_environments_lack_the_token(
    monkeypatch: pytest.MonkeyPatch, friend_repo: Path
) -> None:
    from mergecraft.cli import friend_cmd

    seen: dict[str, Any] = {}

    def fake_run(self: Any) -> None:
        seen["env"] = dict(os.environ)

    import uvicorn

    monkeypatch.setattr(uvicorn.Server, "run", fake_run)
    monkeypatch.setattr(friend_cmd, "select_port", lambda: 43117)
    monkeypatch.setattr(friend_cmd.webbrowser, "open", lambda _url: True)
    from mergecraft.friend.hosted import client as my_ci_client

    monkeypatch.setattr(
        my_ci_client.MyCiClient,
        "meta",
        lambda _self: {
            "contract": 1,
            "editor": {"state": "not-running", "detail": "", "contract": None},
        },
    )
    from typer.testing import CliRunner

    from mergecraft.cli.app import app

    result = CliRunner().invoke(
        app,
        ["friend", "--my-ci", "https://my-ci.example", "--no-open"],
        env={"COLUMNS": "200", "NO_COLOR": "1", "TERM": "dumb", "MERGECRAFT_MY_CI_TOKEN": TOKEN},
    )
    assert result.exit_code == 0, result.stderr
    assert "MERGECRAFT_MY_CI_TOKEN" not in seen["env"]
