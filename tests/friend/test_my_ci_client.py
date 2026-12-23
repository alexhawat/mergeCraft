"""The my-ci agent client (D3, D12): routes, answers, errors, token hygiene."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.friend.support_my_ci import ORIGIN, TOKEN, Stub, answer, client

REPO = Path(__file__).resolve().parents[2]
MARK = "DO-NOT-LEAK"


def _error(call: Any) -> Any:
    from mergecraft.friend.hosted.client import MyCiError

    with pytest.raises(MyCiError) as raised:
        call()
    return raised.value


def _call(stub: Stub, method: str) -> Any:
    client_ = client(stub)
    if method == "meta":
        return client_.meta()
    if method == "repos":
        return client_.repos()
    if method == "load":
        return client_.load("o", "r")
    if method == "effective":
        draft = answer("effective")["request"]["body"]
        return client_.effective("o", "r", draft)
    if method == "save_review":
        body = answer("review")["request"]["body"]
        return client_.save_review("o", "r", body["revision"], body["settings"], body["pipeline"])
    if method == "decisions":
        return client_.decisions()
    raise AssertionError(method)


def test_each_method_sends_the_right_verb_and_path() -> None:
    stub = Stub()
    _call(stub, "meta")
    _call(stub, "repos")
    _call(stub, "load")
    _call(stub, "effective")
    _call(stub, "save_review")
    _call(stub, "decisions")
    assert stub.calls == [
        ("GET", "/api/agent/v1/editor"),
        ("GET", "/api/agent/v1/editor/repos"),
        ("GET", "/api/agent/v1/editor/repos/o/r"),
        ("POST", "/api/agent/v1/editor/repos/o/r/effective"),
        ("PUT", "/api/agent/v1/editor/repos/o/r/review"),
        ("GET", "/api/agent/v1/editor/decisions"),
    ]


def test_every_request_carries_only_the_bearer_token() -> None:
    stub = Stub()
    _call(stub, "effective")
    request = stub.requests[0]
    assert request["headers"]["authorization"] == f"Bearer {TOKEN}"
    assert request["url"].startswith(ORIGIN)
    others = [value for name, value in request["headers"].items() if name != "authorization"]
    assert [value for value in others if TOKEN in value] == []


def test_every_recorded_answer_parses() -> None:
    stub = Stub()
    assert _call(stub, "meta")["contract"] == 1
    assert isinstance(_call(stub, "repos"), list)
    loaded = _call(stub, "load")
    assert loaded["repo"] == "o/r"
    assert _call(stub, "effective")["config"]
    assert _call(stub, "save_review")["revision"]
    decisions = _call(stub, "decisions")
    assert len(decisions) == 4


def test_an_unknown_key_is_bad_answer() -> None:
    stub = Stub()
    body = dict(answer("effective")["body"])
    body["extra"] = "not-in-the-contract"
    stub.reply("POST", "/api/agent/v1/editor/repos/o/r/effective", 200, body)
    error = _error(lambda: _call(stub, "effective"))
    assert error.code == "bad-answer"


@pytest.mark.parametrize(
    ("method", "scenario", "code", "status"),
    [
        ("meta", "forbidden", "forbidden", 403),
        ("meta", "addon-off", "not-found", 404),
        ("repos", "forbidden", "forbidden", 403),
        ("load", "unknown", "unknown-repo", 404),
        ("effective", "not-loaded", "not-loaded", 409),
        ("effective", "unknown", "unknown-repo", 404),
        ("save_review", "stale", "stale", 409),
        ("save_review", "read-only", "read-only", 409),
        ("save_review", "forbidden", "forbidden", 403),
    ],
)
def test_each_recorded_error_maps_to_its_code(
    method: str, scenario: str, code: str, status: int
) -> None:
    route = {
        "meta": "editor",
        "repos": "repos",
        "load": "repo",
        "effective": "effective",
        "save_review": "review",
    }[method]
    stub = Stub({route: scenario})
    error = _error(lambda: _call(stub, method))
    assert error.code == code
    assert error.status == status


def test_stale_carries_the_current_revision() -> None:
    stub = Stub({"review": "stale"})
    error = _error(lambda: _call(stub, "save_review"))
    assert error.revision == answer("review", "stale")["body"]["revision"]


def test_not_loaded_from_effective_calls_load_once_and_repeats() -> None:
    seen = {"effective": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/effective"):
            seen["effective"] += 1
            recorded = answer("effective", "not-loaded" if seen["effective"] == 1 else "success")
        else:
            recorded = answer("repo", "success")
        return httpx.Response(recorded["status"], json=recorded["body"])

    client_ = _client_with(httpx.MockTransport(handler))
    result = client_.effective("o", "r", answer("effective")["request"]["body"])
    assert result["config"]
    assert seen["effective"] == 2


def _client_with(transport: httpx.BaseTransport) -> Any:
    from mergecraft.friend.hosted.client import MyCiClient

    return MyCiClient(ORIGIN, TOKEN, transport=transport)


def test_a_transport_error_is_unreachable_and_is_not_chained() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"boom {request.headers.get('authorization')}", request=request)

    error = _error(lambda: _client_with(httpx.MockTransport(handler)).meta())
    assert error.code == "unreachable"
    assert error.__cause__ is None
    assert error.__suppress_context__ is True


def test_a_redirect_is_not_followed_and_the_token_stays_home() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(307, headers={"Location": "https://evil.example/steal"})

    error = _error(lambda: _client_with(httpx.MockTransport(handler)).meta())
    assert error.code == "bad-answer"
    assert calls == [f"{ORIGIN}/api/agent/v1/editor"]
    assert not any("evil.example" in call for call in calls)


def test_an_oversize_answer_is_bad_answer() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * (2 * 1024 * 1024 + 1))

    error = _error(lambda: _client_with(httpx.MockTransport(handler)).meta())
    assert error.code == "bad-answer"


def test_proxy_variables_and_redirects_are_off(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    real = httpx.Client

    def factory(*args: Any, **kwargs: Any) -> Any:
        seen.update(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:9")
    monkeypatch.setattr(httpx, "Client", factory)
    _client_with(Stub().transport())
    assert seen["trust_env"] is False
    assert seen["follow_redirects"] is False


def test_the_token_is_not_in_any_error_text() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(
            f"failed with {request.headers.get('authorization')}", request=request
        )

    error = _error(lambda: _client_with(httpx.MockTransport(handler)).repos())
    assert MARK not in str(error)
    assert MARK not in repr(error)


def test_the_client_bounds_each_call_with_the_ten_second_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D12: the outbound client is built with the 10 second timeout."""
    from mergecraft.friend.hosted import client as my_ci_client

    seen: dict[str, Any] = {}
    real = httpx.Client

    def factory(*args: Any, **kwargs: Any) -> Any:
        seen.update(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", factory)
    _client_with(Stub().transport())

    assert my_ci_client.TIMEOUT_SECONDS == 10.0
    assert seen["timeout"] == my_ci_client.TIMEOUT_SECONDS


def test_a_timed_out_answer_is_unreachable_and_does_not_leak_the_token() -> None:
    """A timeout is refused as unreachable without echoing the bearer token."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(
            f"timed out with {request.headers.get('authorization')}", request=request
        )

    error = _error(lambda: _client_with(httpx.MockTransport(handler)).meta())
    assert error.code == "unreachable"
    assert MARK not in str(error)
