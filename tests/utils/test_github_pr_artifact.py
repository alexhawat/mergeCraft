"""The pull request artifact client sends GitHub's documented PUT shape."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from mergecraft.utils.github import GitHubClient
from tests.support.github_error_bodies import github_error_entry

_SHA = "0123456789abcdef0123456789abcdef01234567"


async def _call(
    *,
    name: str = "mergecraft-review",
    body: str = "<html>report</html>",
    artifact_type: str = "embedded_html",
    commit_oid: str | None = _SHA,
    status: int = 201,
    response: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[httpx.Request]]:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            status,
            json=response
            if response is not None
            else {"id": 11, "number": 3, "name": name, "type": artifact_type},
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://api.github.com"
    ) as raw:
        result = await GitHubClient("t", client=raw).put_pull_artifact(
            "acme",
            "demo",
            7,
            name,
            body=body,
            artifact_type=artifact_type,
            commit_oid=commit_oid,
        )
    return result, requests


async def test_put_pull_artifact_sends_type_body_and_commit_oid_as_json() -> None:
    result, requests = await _call()

    assert result == {"id": 11, "number": 3, "name": "mergecraft-review", "type": "embedded_html"}
    assert len(requests) == 1
    request = requests[0]
    assert request.method == "PUT"
    assert request.url.raw_path == b"/repos/acme/demo/pulls/7/artifacts/mergecraft-review"
    assert request.headers["content-type"] == "application/json"
    assert json.loads(request.content) == {
        "type": "embedded_html",
        "body": "<html>report</html>",
        "commit_oid": _SHA,
    }


async def test_put_pull_artifact_encodes_name_and_omits_unset_commit() -> None:
    _result, requests = await _call(
        name="mergecraft review/one",
        artifact_type="generic",
        body="# Markdown report",
        commit_oid=None,
        status=200,
        response={"id": 11, "number": 3},
    )

    request = requests[0]
    assert request.method == "PUT"
    assert request.url.raw_path == b"/repos/acme/demo/pulls/7/artifacts/mergecraft%20review%2Fone"
    assert json.loads(request.content) == {
        "type": "generic",
        "body": "# Markdown report",
    }


@pytest.mark.parametrize(
    ("name", "artifact_type"),
    [("   ", "generic"), ("mergecraft-review", "markdown"), ("mergecraft-review", "html")],
)
async def test_put_pull_artifact_rejects_invalid_arguments_without_a_request(
    name: str, artifact_type: str
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(201, json={})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://api.github.com"
    ) as raw:
        client = GitHubClient("t", client=raw)
        with pytest.raises(ValueError, match=r"artifact type|must not be blank"):
            await client.put_pull_artifact(
                "acme",
                "demo",
                7,
                name,
                body="x",
                artifact_type=artifact_type,
            )
    assert requests == []


@pytest.mark.parametrize("status", [403, 404, 422, 500])
async def test_put_pull_artifact_propagates_http_errors_without_retrying(status: int) -> None:
    """The caller degrades gracefully; the mutation is sent exactly once."""
    with pytest.raises(httpx.HTTPStatusError) as raised:
        await _call(status=status, response={"message": "refused"})

    assert raised.value.response.status_code == status


async def test_put_pull_artifact_5xx_is_not_replayed() -> None:
    calls = 0
    entry = github_error_entry("server_error_502")

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(entry.status, json=entry.body)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://api.github.com"
    ) as raw:
        with pytest.raises(httpx.HTTPStatusError):
            await GitHubClient("t", client=raw).put_pull_artifact(
                "acme", "demo", 7, "mergecraft-review", body="x", commit_oid=_SHA
            )
    assert calls == 1
