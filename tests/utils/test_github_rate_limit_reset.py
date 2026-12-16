"""A primary rate limit waits for GitHub's reset within the cap or stops.

New behaviour (D9, green after W3): ``rate_limit_wait_s`` returns the uncapped
wait GitHub asked for, and the client's read retry stops instead of waiting its
cap and re-sending when the wait is above it. Characterisation kept unmarked:
a ``Retry-After: 5`` within the cap still waits 5 s and retries.

Every primary-limit response goes through ``tests/support/github_error_bodies.py``
(the saved ``review_created`` rate-limit headers with remaining forced to 0);
no body is written inline here.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

import httpx
import pytest

from mergecraft.utils import github as github_mod
from mergecraft.utils.github import GitHubClient, rate_limit_wait_s
from tests.support.github_error_bodies import github_error_entry, github_http_error

if TYPE_CHECKING:
    from _pytest.monkeypatch import MonkeyPatch

_URL = "https://api.github.com/repos/acme/demo"


def _primary_headers(reset_in_s: float, *, now: float) -> dict[str, str]:
    headers = dict(github_error_entry("primary_rate_limit_403").headers)
    headers["x-ratelimit-reset"] = str(int(now + reset_in_s))
    return headers


def _client(responses: list[httpx.Response]) -> tuple[GitHubClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return responses[min(len(seen), len(responses)) - 1]

    transport = httpx.MockTransport(_handler)
    http = httpx.AsyncClient(base_url="https://api.github.test", transport=transport)
    return GitHubClient(token="t", base_url="https://api.github.test", client=http), seen


@pytest.fixture
def waits(monkeypatch: MonkeyPatch) -> list[float]:
    recorded: list[float] = []

    async def _record(seconds: float) -> None:
        recorded.append(seconds)

    monkeypatch.setattr(getattr(GitHubClient._send, "retry"), "sleep", _record)  # noqa: B009
    return recorded


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_primary_rate_limit_wait_is_uncapped() -> None:
    exc = github_http_error(
        "primary_rate_limit_403",
        method="GET",
        url=_URL,
        headers=_primary_headers(1800, now=time.time()),
    )

    wait = rate_limit_wait_s(exc)

    assert wait is not None
    assert wait > 1700, f"the primary reset wait was capped to {wait}"


@pytest.mark.xfail(reason="green after W3", strict=True)
@pytest.mark.asyncio
async def test_read_retry_stops_when_the_reset_is_beyond_the_cap(
    waits: list[float], monkeypatch: MonkeyPatch
) -> None:
    monkeypatch.setattr(github_mod.time, "time", lambda: 1000.0)
    headers = _primary_headers(1800, now=1000.0)
    client, seen = _client(
        [
            github_http_error(
                "primary_rate_limit_403", method="GET", url=_URL, headers=headers
            ).response,
            httpx.Response(200, json={"ok": True}),
        ]
    )

    with pytest.raises(httpx.HTTPStatusError):
        await client.get("/repos/acme/demo")

    assert len(seen) == 1, "a wait above the cap must not re-send the request"
    assert waits == []


@pytest.mark.asyncio
async def test_retry_after_five_seconds_still_waits_and_retries(waits: list[float]) -> None:
    client, seen = _client(
        [
            github_http_error(
                "secondary_rate_limit_403",
                method="GET",
                url=_URL,
                headers={"retry-after": "5"},
            ).response,
            httpx.Response(200, json={"ok": True}),
        ]
    )

    await client.get("/repos/acme/demo")

    assert len(seen) == 2
    assert waits == [5.0]


@pytest.mark.asyncio
async def test_primary_reset_within_the_cap_waits_until_it(
    waits: list[float], monkeypatch: MonkeyPatch
) -> None:
    monkeypatch.setattr(github_mod.time, "time", lambda: 1000.0)
    headers = _primary_headers(30, now=1000.0)
    client, seen = _client(
        [
            github_http_error(
                "primary_rate_limit_403", method="GET", url=_URL, headers=headers
            ).response,
            httpx.Response(200, json={"ok": True}),
        ]
    )

    await client.get("/repos/acme/demo")

    assert len(seen) == 2
    assert waits == [30.0]


def test_primary_reset_time_is_read_before_other_waits_fall_back() -> None:
    now = time.time()
    exc = github_http_error(
        "primary_rate_limit_403",
        method="GET",
        url=_URL,
        headers=_primary_headers(15, now=now),
    )

    wait = rate_limit_wait_s(exc)

    assert wait is not None
    assert 0 < wait <= 16
