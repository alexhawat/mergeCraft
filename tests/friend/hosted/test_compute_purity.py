"""Purity of the compute routes (spec §3.4, K-HOST 3) and the deadline.

Marked RED for the wave that adds the compute routes and the deadline wrapper.
"""

from __future__ import annotations

import os
import socket
import subprocess
import tempfile
import traceback
from pathlib import Path
from typing import Any

import pytest

from tests.friend.hosted.contract_cases import CASES, CONTRACT_2_CASES, TOKEN

#: Every recorded case, in both contracts; the contract 2 routes must be as pure
#: as the contract 1 ones, so the same sweep covers both.
ALL_CASES = (*CASES, *CONTRACT_2_CASES)


class _Recorder:
    """Record every patched call with the first product frame that reached it."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def note(self, kind: str, detail: str) -> None:
        frames = traceback.extract_stack()
        for frame in reversed(frames[:-2]):
            if "/src/mergecraft/" in frame.filename.replace("\\", "/"):
                self.calls.append((kind, detail, f"{frame.filename}:{frame.lineno}"))
                return
        fallback = frames[-3] if len(frames) >= 3 else frames[0]
        self.calls.append((kind, detail, f"{fallback.filename}:{fallback.lineno}"))

    def product_calls(self) -> list[tuple[str, str, str]]:
        return [
            call
            for call in self.calls
            if "/src/mergecraft/friend/hosted/" in call[2].replace("\\", "/")
        ]


class _PatchedProcess:
    """Context manager patching the three impurity channels for one request."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.monkeypatch = monkeypatch
        self.recorder = _Recorder()

    def __enter__(self) -> _Recorder:
        real_popen = subprocess.Popen
        real_connect = socket.socket.connect
        real_create_connection = socket.create_connection
        environ_class = type(os.environ)
        real_getitem = environ_class.__getitem__
        real_get = environ_class.get

        def popen(*args: Any, **kwargs: Any) -> Any:
            self.recorder.note("subprocess.Popen", repr(args[:1]))
            return real_popen(*args, **kwargs)

        def connect(self_socket: Any, *args: Any, **kwargs: Any) -> Any:
            self.recorder.note("socket.connect", repr(args[:1]))
            return real_connect(self_socket, *args, **kwargs)

        def create_connection(*args: Any, **kwargs: Any) -> Any:
            self.recorder.note("socket.create_connection", repr(args[:1]))
            return real_create_connection(*args, **kwargs)

        def getitem(self_environ: Any, key: str) -> str:
            self.recorder.note("os.environ[]", key)
            return real_getitem(self_environ, key)

        def get(self_environ: Any, key: str, default: Any = None) -> Any:
            self.recorder.note("os.environ.get", key)
            return real_get(self_environ, key, default)

        self.monkeypatch.setattr(subprocess, "Popen", popen)
        self.monkeypatch.setattr(socket.socket, "connect", connect)
        self.monkeypatch.setattr(socket, "create_connection", create_connection)
        self.monkeypatch.setattr(environ_class, "__getitem__", getitem)
        self.monkeypatch.setattr(environ_class, "get", get)
        return self.recorder

    def __exit__(self, *exc_info: Any) -> None:
        """Leave restoration to monkeypatch; nothing else to undo here."""
        return


def _files_under(root: Path) -> set[str]:
    return {str(path.relative_to(root)) for path in root.rglob("*")}


def _send(client: Any, case: Any) -> Any:
    headers = {} if case.unauthorized else {"Authorization": f"Bearer {TOKEN}"}
    if case.method == "GET":
        return client.get(case.path, headers=headers)
    return client.post(case.path, json=case.body, headers=headers)


def test_every_compute_case_leaves_no_file_and_starts_nothing(
    hosted_client: Any, hosted_auth: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    watched = tmp_path / "watched"
    watched.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(watched))
    before = _files_under(watched)
    with _PatchedProcess(monkeypatch) as recorder:
        statuses = [(case.name, _send(hosted_client, case).status_code) for case in ALL_CASES]
    unexpected = [
        item for item in statuses if item[1] not in {200, 400, 401, 404, 405, 409, 413, 422}
    ]
    assert unexpected == []
    product_calls = recorder.product_calls()
    # Pydantic reads its own ``PYDANTIC_*`` switches while a model is built.
    non_environment = [call for call in product_calls if not call[0].startswith("os.environ")]
    assert non_environment == []
    credential_reads = [
        call
        for call in product_calls
        if any(word in call[1].upper() for word in ("API_KEY", "TOKEN", "SECRET", "PASSWORD"))
    ]
    assert credential_reads == []
    assert _files_under(watched) == before


def test_two_identical_requests_in_either_order_give_identical_bytes(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    # ``stage-schema-my-ci`` only exists once the stage routes do, so this case
    # list keeps the test red until the whole compute surface is present.
    cases = [case for case in CASES if case.name in {"check-valid", "stage-schema-my-ci"}]
    first = [
        (response.status_code, response.content)
        for response in (_send(hosted_client, case) for case in cases)
    ]
    assert [status for status, _body in first] == [200, 200]
    second = [
        (response.status_code, response.content)
        for response in (_send(hosted_client, case) for case in reversed(cases))
    ]
    assert first == list(reversed(second))


def test_a_handler_past_the_deadline_is_504(
    hosted_client: Any, hosted_auth: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.friend.hosted import api

    monkeypatch.setattr(api, "COMPUTE_DEADLINE_SECONDS", 0.0)
    response = hosted_client.post(
        "/api/hosted/check", json={"configText": None}, headers=hosted_auth
    )
    assert response.status_code == 504
    assert response.json()["error"]["code"] == "compute-timeout"


def test_the_real_deadline_answers_the_same_request(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    response = hosted_client.post(
        "/api/hosted/check", json={"configText": None}, headers=hosted_auth
    )
    assert response.status_code == 200


def test_the_my_ci_settings_are_read_without_the_environment(
    hosted_client: Any, hosted_auth: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The route reads ``secretNames`` from the *request*, never a key's value or
    # a variable: a document naming a key that is not in the environment still
    # answers.
    with _PatchedProcess(monkeypatch) as recorder:
        response = hosted_client.post(
            "/api/hosted/stages/parse",
            json={
                "stage": "my-ci",
                "text": "review: true\nfailureThreshold: major\n"
                "ciRequiresReview: true\ntimeoutSeconds: 60\ntokenCeiling: null\n"
                "publishWorkflowReview: false\nrunBotPrs: false\n",
            },
            headers=hosted_auth,
        )
    assert response.status_code == 200
    assert response.json()["value"]["timeoutSeconds"] == 60
    # Pydantic reads its own ``PYDANTIC_*`` switches while a model is built; no
    # *credential-shaped* variable is read anywhere in the package.
    credential_reads = [
        call
        for call in recorder.product_calls()
        if any(word in call[1].upper() for word in ("API_KEY", "TOKEN", "SECRET", "PASSWORD"))
    ]
    assert credential_reads == []


@pytest.mark.xfail(reason="green after W3", strict=True)
@pytest.mark.parametrize("path", ["/api/hosted/plan", "/api/hosted/catalog"])
def test_the_new_routes_need_the_token_and_the_body_limit(
    hosted_client: Any, hosted_auth: dict[str, str], path: str
) -> None:
    from mergecraft.friend.guard import MAX_BODY_BYTES

    assert hosted_client.post(path, json={}).status_code == 401
    large = hosted_client.post(
        path,
        content=b"x" * (MAX_BODY_BYTES + 1),
        headers={**hosted_auth, "content-type": "application/json"},
    )
    assert large.status_code == 413
    assert large.json()["error"]["code"] == "body-too-large"
    # The route exists and validates its body: an empty body is a refused shape,
    # not a missing route.
    assert hosted_client.post(path, json={}, headers=hosted_auth).status_code == 422


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_the_laptop_app_mounts_neither_new_route() -> None:
    from mergecraft.friend.server import create_friend_app
    from mergecraft.friend.state import FriendState
    from tests.support.app_routes import route_table

    app = create_friend_app(FriendState(token="hosted-test-token", port=1))
    table = route_table(app)
    paths = [path for _methods, path in table]
    assert [path for path in paths if path.startswith("/api/hosted")] == []

    from mergecraft.friend.hosted.server import HostedSettings, create_hosted_app

    hosted = create_hosted_app(
        HostedSettings(
            token="hosted-test-token",
            frame_ancestor="http://localhost:8787",
            socket_path=Path("/tmp/friend-test.sock"),
            token_path=Path("/tmp/friend-test.token"),
        )
    )
    hosted_table = {path for methods, path in route_table(hosted) if methods == ["POST"]}
    assert {"/api/hosted/plan", "/api/hosted/catalog"} <= hosted_table
