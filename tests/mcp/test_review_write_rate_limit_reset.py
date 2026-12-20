"""A primary rate limit on a review write waits for the reset or stops at once.

D9/D10: the write retry waits the reset plus one second and re-sends when it
fits the run's wait budget (``min(900, time left before the deadline - 120)``,
or 60 s when no deadline is known); otherwise it raises
``GitHubRateLimitExceeded`` naming the reset time in UTC without sleeping or
re-sending. Characterisation kept unmarked: ``retry-after: 5`` waits 5 s and a
5xx with an Actions URL keeps today's recovery.

The primary-limit responses use ``tests/support/github_error_bodies.py`` (the
saved ``review_created`` headers with remaining forced to 0), never an inline
body.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from tests.support.github_error_bodies import github_error_entry
from tests.support.publication import (
    HEAD_SHA,
    RecordingReviewGitHub,
    finding,
    publication_ctx,
    submit_verdict,
)

import mergecraft.mcp.review_publish as review_publish_module
from mergecraft.mcp.review_publish import publish_pull_request_review
from mergecraft.utils import github as github_mod

if TYPE_CHECKING:
    from pathlib import Path

    from _pytest.monkeypatch import MonkeyPatch

    from mergecraft.mcp.context import ToolContext

_REVIEW_URL = "https://api.github.com/repos/acme/demo/pulls/7/reviews"


class _ScriptedFailureGitHub(RecordingReviewGitHub):
    """Fail the next review POSTs with one error kind and headers, then accept."""

    def __init__(
        self,
        kinds: list[str],
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__()
        self._kinds = list(kinds)
        self._headers = headers

    async def create_review(
        self, owner: str, repo: str, pull_number: int, **payload: Any
    ) -> dict[str, Any]:
        if self._kinds:
            kind = self._kinds.pop(0)
            self.review_payloads.append(dict(payload))
            from tests.support.github_error_bodies import github_http_error

            raise github_http_error(
                kind,
                method="POST",
                url=_REVIEW_URL,
                headers=self._headers,
            )
        return await super().create_review(owner, repo, pull_number, **payload)


def _primary_headers(reset_in_s: float, *, now: float) -> dict[str, str]:
    headers = dict(github_error_entry("primary_rate_limit_403").headers)
    headers["x-ratelimit-reset"] = str(int(now + reset_in_s))
    return headers


@pytest.fixture
def sleeps(monkeypatch: MonkeyPatch) -> list[float]:
    recorded: list[float] = []

    async def _record(seconds: float) -> None:
        recorded.append(float(seconds))

    monkeypatch.setattr(review_publish_module, "_sleep_publication_retry", _record, raising=False)
    return recorded


def _ctx(tmp_path: Path, github: RecordingReviewGitHub, *, run_id: int | None = 42) -> ToolContext:
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted")
    ctx.run_id = run_id
    return ctx


@pytest.mark.asyncio
async def test_primary_limit_beyond_the_budget_stops_at_once_with_utc_reset(
    tmp_path: Path, sleeps: list[float], monkeypatch: MonkeyPatch
) -> None:
    """Reset 1800 s away and no deadline: budget 60 s, no sleep, one POST."""
    from mergecraft.utils.github import GitHubRateLimitExceeded

    monkeypatch.setattr(github_mod.time, "time", lambda: 1000.0)
    github = _ScriptedFailureGitHub(
        ["primary_rate_limit_403"], headers=_primary_headers(1800, now=1000.0)
    )
    ctx = _ctx(tmp_path, github)
    await submit_verdict(ctx, "request_changes", [finding("Unchecked index.")])

    with pytest.raises(GitHubRateLimitExceeded) as caught:
        await publish_pull_request_review(ctx)

    assert len(github.review_payloads) == 1
    assert sleeps == []
    reset = datetime.fromtimestamp(1000.0 + 1800.0, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert reset in str(caught.value)
    assert "UTC" in str(caught.value)
    failure = ctx.tool_state.terminal_publication_failure or ""
    assert reset in failure
    assert "UTC" in failure


@pytest.mark.asyncio
async def test_primary_limit_within_the_budget_sleeps_reset_plus_one_and_resends_once(
    tmp_path: Path, sleeps: list[float], monkeypatch: MonkeyPatch
) -> None:
    """Reset 30 s away and no deadline: one sleep of 31 s, two POSTs."""
    monkeypatch.setattr(github_mod.time, "time", lambda: 1000.0)
    github = _ScriptedFailureGitHub(
        ["primary_rate_limit_403"], headers=_primary_headers(30, now=1000.0)
    )
    ctx = _ctx(tmp_path, github)
    await submit_verdict(ctx, "request_changes", [finding("Unchecked index.")])

    response = await publish_pull_request_review(ctx)

    assert response["success"] is True
    assert len(github.review_payloads) == 2
    assert sleeps == [31.0]


@pytest.mark.asyncio
async def test_primary_limit_uses_the_deadline_budget_not_the_default(
    tmp_path: Path, sleeps: list[float], monkeypatch: MonkeyPatch
) -> None:
    """A deadline 200 s away leaves an 80 s budget, so a 100 s reset stops."""
    from mergecraft.utils.github import GitHubRateLimitExceeded

    monkeypatch.setattr(github_mod.time, "time", lambda: 5000.0)
    github = _ScriptedFailureGitHub(
        ["primary_rate_limit_403"], headers=_primary_headers(100, now=5000.0)
    )
    ctx = _ctx(tmp_path, github)
    ctx.tool_state.agent_started_monotonic = time.monotonic()
    ctx.tool_state.agent_deadline_s = 200.0
    await submit_verdict(ctx, "request_changes", [finding("Unchecked index.")])

    with pytest.raises(GitHubRateLimitExceeded) as caught:
        await publish_pull_request_review(ctx)

    assert caught.value.budget_s > 70, caught.value
    assert caught.value.budget_s <= 80, caught.value
    assert len(github.review_payloads) == 1
    assert sleeps == []


@pytest.mark.asyncio
async def test_retry_after_five_seconds_still_waits_five_and_resends(
    tmp_path: Path, sleeps: list[float]
) -> None:
    github = _ScriptedFailureGitHub(["secondary_rate_limit_403"], headers={"retry-after": "5"})
    ctx = _ctx(tmp_path, github)
    await submit_verdict(ctx, "request_changes", [finding("Unchecked index.")])

    response = await publish_pull_request_review(ctx)

    assert response["success"] is True
    assert len(github.review_payloads) == 2
    assert sleeps == [5.0]


@pytest.mark.asyncio
async def test_the_resend_limit_reports_the_time_already_waited(
    tmp_path: Path, sleeps: list[float]
) -> None:
    from mergecraft.utils.github import GitHubRateLimitExceeded

    github = _ScriptedFailureGitHub(["secondary_rate_limit_403"] * 3, headers={"retry-after": "5"})
    ctx = _ctx(tmp_path, github)
    await submit_verdict(ctx, "request_changes", [finding("Unchecked index.")])

    with pytest.raises(GitHubRateLimitExceeded, match=r"after waiting 10\.0s") as caught:
        await publish_pull_request_review(ctx)

    assert sleeps == [5.0, 5.0]
    assert caught.value.wait_s == 10.0


@pytest.mark.asyncio
async def test_502_with_an_actions_url_keeps_todays_recovery(
    tmp_path: Path, sleeps: list[float]
) -> None:
    github = _ScriptedFailureGitHub(["server_error_502"])
    ctx = _ctx(tmp_path, github, run_id=42)
    await submit_verdict(ctx, "request_changes", [finding("Unchecked index.")])

    response = await publish_pull_request_review(ctx)

    assert response["success"] is True
    assert len(github.review_payloads) == 2
    assert len(sleeps) == 1
    assert ctx.tool_state.review is not None
    assert ctx.tool_state.review.reviewed_sha == HEAD_SHA


@pytest.mark.asyncio
async def test_a_plain_permission_403_is_still_not_retried(
    tmp_path: Path, sleeps: list[float]
) -> None:
    github = _ScriptedFailureGitHub(["permission_403"])
    ctx = _ctx(tmp_path, github)
    await submit_verdict(ctx, "request_changes", [finding("Unchecked index.")])

    with pytest.raises(httpx.HTTPStatusError):
        await publish_pull_request_review(ctx)

    assert len(github.review_payloads) == 1
    assert sleeps == []
