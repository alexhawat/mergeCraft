"""Rate-limited and transient review writes are retried within a bound.

A review POST is a write: the generic GitHub retry policy never re-sends one.
Publication is idempotent per ``(pull, commit, verdict)`` after the binding
work, so a refused write is safe to re-send — within a bound, only when nothing
could have landed, and never when a review this run already posted is found.

Contracts:

* a 403 secondary limit or a 429 waits what GitHub asked and re-sends;
* a 5xx re-sends only when the run has a URL and no recovered review exists;
* a recovered review is bound instead of re-sent;
* at most two re-sends, and a ``Retry-After`` beyond the budget fails now;
* a plain permission 403, a 5xx without a run URL, and the GET retry policy are
  unchanged.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx
import pytest
from tests.support.github_error_bodies import github_http_error
from tests.support.github_fakes import StrictGitHubClient
from tests.support.publication import (
    HEAD_SHA,
    RecordingReviewGitHub,
    finding,
    publication_ctx,
    submit_verdict,
)

import mergecraft.mcp.review_publish as review_publish_module
from mergecraft.findings.ledger import DETERMINISTIC_RECORD_MARKER
from mergecraft.mcp.review_publish import publish_pull_request_review
from mergecraft.mcp.tool_state import primary_repo_state

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.mcp.context import ToolContext

_REVIEW_URL = "https://api.github.com/repos/acme/demo/pulls/7/reviews"
_RECOVERED_ID = 99


class _ScriptedFailureGitHub(RecordingReviewGitHub):
    """Fail the next review POSTs with scripted error kinds, then accept."""

    def __init__(
        self,
        kinds: list[str],
        *,
        reviews: list[dict[str, Any]] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__()
        self._kinds = list(kinds)
        self._reviews = list(reviews or [])
        self._headers = headers

    async def create_review(
        self, owner: str, repo: str, pull_number: int, **payload: Any
    ) -> dict[str, Any]:
        if self._kinds:
            kind = self._kinds.pop(0)
            self.review_payloads.append(dict(payload))
            raise github_http_error(
                kind,
                method="POST",
                url=_REVIEW_URL,
                headers=self._headers,
            )
        return await super().create_review(owner, repo, pull_number, **payload)

    async def list_reviews(
        self, owner: str, repo: str, pull_number: int, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del owner, repo, pull_number, kwargs
        return list(self._reviews)


def _run_url(run_id: int = 42) -> str:
    server = "https://github.com"
    return f"{server}/acme/demo/actions/runs/{run_id}"


def _recovered_review(run_id: int = 42) -> dict[str, Any]:
    return {
        "id": _RECOVERED_ID,
        "node_id": f"n{_RECOVERED_ID}",
        "state": "CHANGES_REQUESTED",
        "body": f"{DETERMINISTIC_RECORD_MARKER}\n- **Run:** {_run_url(run_id)}",
        "commit_id": HEAD_SHA,
        "user": {"login": "github-actions[bot]", "type": "Bot"},
    }


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record the waits the retry loop asks for instead of sleeping them."""
    recorded: list[float] = []

    async def _record(seconds: float) -> None:
        recorded.append(float(seconds))

    monkeypatch.setattr(review_publish_module, "_sleep_publication_retry", _record, raising=False)
    return recorded


def _ctx(
    tmp_path: Path,
    github: RecordingReviewGitHub,
    *,
    run_id: int | None = 42,
) -> ToolContext:
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted")
    ctx.run_id = run_id
    return ctx


async def _publish_after_retry(ctx: ToolContext) -> dict[str, Any]:
    """Publish, turning an unanswered refusal into an assertion failure (K-RED)."""
    try:
        return await publish_pull_request_review(ctx)
    except httpx.HTTPStatusError as exc:
        pytest.fail(
            f"publication raised {exc.response.status_code} instead of retrying within the bound"
        )


@pytest.mark.asyncio
async def test_secondary_rate_limit_is_retried_after_the_asked_wait(
    tmp_path: Path, sleeps: list[float]
) -> None:
    """One secondary-limit 403, then success: two POSTs, one receipt, the asked wait."""
    github = _ScriptedFailureGitHub(["secondary_rate_limit_403"])
    ctx = _ctx(tmp_path, github)
    await submit_verdict(ctx, "request_changes", [finding("Unchecked index.")])

    response = await _publish_after_retry(ctx)

    assert response["success"] is True
    assert len(github.review_payloads) == 2
    assert ctx.tool_state.review is not None
    assert sleeps == [1.0]


@pytest.mark.asyncio
async def test_429_is_retried_after_the_asked_wait(tmp_path: Path, sleeps: list[float]) -> None:
    """A 429 rate-limit refusal is retried like the 403 secondary limit."""
    github = _ScriptedFailureGitHub(["rate_limit_429"])
    ctx = _ctx(tmp_path, github)
    await submit_verdict(ctx, "request_changes", [finding("Unchecked index.")])

    response = await _publish_after_retry(ctx)

    assert response["success"] is True
    assert len(github.review_payloads) == 2
    assert sleeps == [1.0]


@pytest.mark.asyncio
async def test_502_with_a_run_url_is_resent_when_nothing_was_found(tmp_path: Path) -> None:
    """A 5xx with a run URL and no recovered review is re-sent once."""
    github = _ScriptedFailureGitHub(["server_error_502"])
    ctx = _ctx(tmp_path, github)
    await submit_verdict(ctx, "request_changes", [finding("Unchecked index.")])

    response = await _publish_after_retry(ctx)

    assert response["success"] is True
    assert len(github.review_payloads) == 2


@pytest.mark.asyncio
async def test_502_with_a_recovered_review_is_not_resent(tmp_path: Path) -> None:
    """When GitHub already holds this run's review, bind it instead of re-sending."""
    github = _ScriptedFailureGitHub(["server_error_502"], reviews=[_recovered_review()])
    ctx = _ctx(tmp_path, github)
    await submit_verdict(ctx, "request_changes", [finding("Unchecked index.")])

    response = await _publish_after_retry(ctx)

    assert response["success"] is True
    assert len(github.review_payloads) == 1, "the recovered review must not be re-sent"
    receipt = ctx.tool_state.review
    assert receipt is not None
    assert receipt.id == _RECOVERED_ID
    assert receipt.reviewed_sha == HEAD_SHA
    # The receipt is bound from GitHub's view, never from the payload whose
    # response was lost: the fake cannot list the recovered review's inline
    # comments, so the inline set is unknown rather than claimed from the send.
    assert receipt.inline_fingerprints is None
    assert receipt.payload_hash is None


@pytest.mark.asyncio
async def test_three_rate_limit_responses_fail_after_the_retry_budget(
    tmp_path: Path, sleeps: list[float]
) -> None:
    """At most two re-sends: the third refusal fails the publication."""
    github = _ScriptedFailureGitHub(
        ["secondary_rate_limit_403", "secondary_rate_limit_403", "secondary_rate_limit_403"]
    )
    ctx = _ctx(tmp_path, github)
    await submit_verdict(ctx, "request_changes", [finding("Unchecked index.")])

    with pytest.raises(httpx.HTTPStatusError):
        await publish_pull_request_review(ctx)

    assert len(github.review_payloads) == 3
    assert len(sleeps) == 2
    assert ctx.tool_state.terminal_publication_failed is True


@pytest.mark.asyncio
async def test_retry_after_beyond_the_budget_is_not_retried(
    tmp_path: Path, sleeps: list[float]
) -> None:
    """A ``Retry-After`` longer than the budget fails now, without sleeping."""
    github = _ScriptedFailureGitHub(["secondary_rate_limit_403"], headers={"retry-after": "300"})
    ctx = _ctx(tmp_path, github)
    await submit_verdict(ctx, "request_changes", [finding("Unchecked index.")])

    with pytest.raises(httpx.HTTPStatusError):
        await publish_pull_request_review(ctx)

    assert len(github.review_payloads) == 1
    assert sleeps == []


@pytest.mark.asyncio
async def test_403_permission_error_is_not_retried(tmp_path: Path, sleeps: list[float]) -> None:
    """Characterisation: a permission 403 carries no rate-limit signal and is not retried."""
    github = _ScriptedFailureGitHub(["permission_403"])
    ctx = _ctx(tmp_path, github)
    await submit_verdict(ctx, "request_changes", [finding("Unchecked index.")])

    with pytest.raises(httpx.HTTPStatusError):
        await publish_pull_request_review(ctx)

    assert len(github.review_payloads) == 1
    assert sleeps == []


@pytest.mark.asyncio
async def test_502_without_run_url_is_not_retried(tmp_path: Path, sleeps: list[float]) -> None:
    """Characterisation: without a run URL a 5xx cannot be checked for a landed review."""
    github = _ScriptedFailureGitHub(["server_error_502"])
    ctx = _ctx(tmp_path, github, run_id=None)
    await submit_verdict(ctx, "request_changes", [finding("Unchecked index.")])

    with pytest.raises(httpx.HTTPStatusError):
        await publish_pull_request_review(ctx)

    assert len(github.review_payloads) == 1
    assert sleeps == []
    assert primary_repo_state(ctx.tool_state).checkout_sha == HEAD_SHA


@pytest.mark.asyncio
async def test_get_retry_policy_unchanged() -> None:
    """Characterisation: a safe GET still retries a transient 503."""
    calls = {"n": 0}

    def _answer(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(503, request=request, json={"message": "Server Error"})
        return httpx.Response(200, request=request, json={"ok": True})

    client = StrictGitHubClient(routes={("GET", "/probe"): _answer})

    assert await client.get("/probe") == {"ok": True}
    assert calls["n"] == 2
