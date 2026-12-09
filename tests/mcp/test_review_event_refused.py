"""A review event GitHub refuses on the author's own pull request.

GitHub does not let the account that opened a pull request request changes on
it (or approve it). It answers the review POST with a 422 whose ``errors[]``
holds one string, for example "Review Can not request changes on your own pull
request". Before this suite the publisher kept the requested event, failed the
same way twice and published nothing, so the blocking findings never reached
the pull request.

Contracts:

- a refused ``REQUEST_CHANGES`` is published once more as a ``COMMENT`` with
  the same commit, body and inline comments, the body opens with a line saying
  changes were requested, and the tool result names the downgrade;
- the approval check and the run outcome are what they are for a published
  ``REQUEST_CHANGES``: the block is not softened;
- every other 422, the ``APPROVE`` downgrade and an accepted
  ``REQUEST_CHANGES`` behave as before.

The 422 bodies are the shape GitHub returns for review validation failures
(``message`` plus ``errors[]``); the refusal strings are GitHub's own wording.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx
import pytest
from tests.support.finalize_harness import run_finalize
from tests.support.publication import (
    RecordingReviewGitHub,
    finding,
    publication_ctx,
    review_outcome,
    submit_verdict,
)

from mergecraft.mcp.review import publish_pull_request_review

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.mcp.context import ToolContext

_DOCS_URL = "https://docs.github.com/rest/pulls/reviews#create-a-review-for-a-pull-request"
_OWN_PR_REQUEST_CHANGES = "Review Can not request changes on your own pull request"
_OWN_PR_APPROVE = "Review Can not approve your own pull request"
_DOWNGRADE_LINE = (
    "Changes requested. GitHub does not accept a change request from the account that "
    "opened this pull request, so this review is posted as a comment."
)
_FINDING_BODY = "Verified Major: the retry loop never backs off."


def _github_422(body: dict[str, Any]) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://api.github.com/repos/acme/demo/pulls/7/reviews")
    response = httpx.Response(422, request=request, json=body)
    return httpx.HTTPStatusError("422", request=request, response=response)


def _refusal_body(message: str) -> dict[str, Any]:
    return {
        "message": "Unprocessable Entity",
        "errors": [message],
        "documentation_url": _DOCS_URL,
        "status": "422",
    }


class _RefusesEventGitHub(RecordingReviewGitHub):
    """Answers a review POST carrying ``refused_event`` with ``body`` as a 422."""

    def __init__(self, *, refused_event: str, body: dict[str, Any]) -> None:
        super().__init__()
        self._refused_event = refused_event
        self._body = body

    async def create_review(
        self, owner: str, repo: str, pull_number: int, **payload: Any
    ) -> dict[str, Any]:
        if payload.get("event") == self._refused_event:
            self.review_payloads.append(dict(payload))
            raise _github_422(self._body)
        return await super().create_review(owner, repo, pull_number, **payload)


class _RefusesAnchorGitHub(RecordingReviewGitHub):
    """Refuses any review that still carries inline comments, as for a line outside the diff."""

    async def create_review(
        self, owner: str, repo: str, pull_number: int, **payload: Any
    ) -> dict[str, Any]:
        if payload.get("comments"):
            self.review_payloads.append(dict(payload))
            raise _github_422(
                _refusal_body("Pull request review thread line must be part of the diff")
            )
        return await super().create_review(owner, repo, pull_number, **payload)


def _first_raw_line(body: object) -> str:
    return str(body).lstrip().splitlines()[0]


def _first_visible_line(body: object) -> str:
    """First line a reader sees: hidden HTML comment lines are not rendered."""
    lines = [line for line in str(body).splitlines() if line.strip()]
    return next(line for line in lines if not line.lstrip().startswith("<!--"))


def _without_line(body: object) -> list[str]:
    return [line for line in str(body).splitlines() if line.strip() and line != _DOWNGRADE_LINE]


async def _request_changes_ctx(tmp_path: Path, github: RecordingReviewGitHub) -> ToolContext:
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted", pr_approve_enabled=True)
    await submit_verdict(ctx, "request_changes", [finding(_FINDING_BODY, line=12)])
    return ctx


@pytest.mark.parametrize(
    "message",
    [_OWN_PR_REQUEST_CHANGES, _OWN_PR_REQUEST_CHANGES.lower(), _OWN_PR_REQUEST_CHANGES.upper()],
    ids=["github-wording", "lower-case", "upper-case"],
)
async def test_refused_request_changes_is_published_as_a_comment(
    tmp_path: Path, message: str
) -> None:
    github = _RefusesEventGitHub(refused_event="REQUEST_CHANGES", body=_refusal_body(message))
    ctx = await _request_changes_ctx(tmp_path, github)

    try:
        result = await publish_pull_request_review(ctx)
    except httpx.HTTPStatusError:
        events = [post["event"] for post in github.review_payloads]
        pytest.fail(f"the refused change request published nothing (POSTs: {events})")

    refused, published = github.review_payloads
    assert [refused["event"], published["event"]] == ["REQUEST_CHANGES", "COMMENT"]
    assert published["commit_id"] == refused["commit_id"]
    assert published["comments"] == refused["comments"]
    assert published["comments"], "the inline findings must survive the downgrade"
    assert _first_visible_line(published["body"]) == _DOWNGRADE_LINE
    assert _without_line(published["body"]) == _without_line(refused["body"])
    # The hidden record marker that later runs find the review by stays first.
    assert _first_raw_line(published["body"]) == _first_raw_line(refused["body"])
    assert result["success"] is True
    assert result["eventDowngraded"] == {"requested": "REQUEST_CHANGES", "published": "COMMENT"}
    assert ctx.tool_state.terminal_submission is not None
    assert ctx.tool_state.terminal_submission.verdict == "request_changes"


async def _finalized(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, github: RecordingReviewGitHub
) -> tuple[Any, Any]:
    from tests.support import publication

    monkeypatch.setattr(publication, "HEAD_SHA", "a" * 40)
    monkeypatch.setenv("MERGECRAFT_EVIDENCE_DIR", str(tmp_path / "artifacts"))
    ctx = await _request_changes_ctx(tmp_path, github)
    record = await run_finalize(ctx, monkeypatch=monkeypatch, real_publish=True, real_emission=True)
    packet = record.publish_calls[-1]["packet"]
    return record, packet


@pytest.fixture
def run_dirs(tmp_path: Path) -> tuple[Path, Path]:
    """One working directory per finalized run."""
    accepted, refused = tmp_path / "accepted", tmp_path / "refused"
    accepted.mkdir()
    refused.mkdir()
    return accepted, refused


async def test_refused_request_changes_blocks_exactly_like_a_published_one(
    run_dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    accepted_dir, refused_dir = run_dirs
    accepted_github = RecordingReviewGitHub()
    refused_github = _RefusesEventGitHub(
        refused_event="REQUEST_CHANGES", body=_refusal_body(_OWN_PR_REQUEST_CHANGES)
    )
    accepted, accepted_packet = await _finalized(accepted_dir, monkeypatch, accepted_github)
    refused, refused_packet = await _finalized(refused_dir, monkeypatch, refused_github)

    assert [post["event"] for post in accepted_github.review_payloads] == ["REQUEST_CHANGES"]
    assert [post["event"] for post in refused_github.review_payloads] == [
        "REQUEST_CHANGES",
        "COMMENT",
    ]
    # The run record is written onto the posted review afterwards; the line stays first.
    (final_body,) = refused_github.review_bodies.values()
    assert _first_visible_line(final_body) == _DOWNGRADE_LINE
    assert final_body.count(_DOWNGRADE_LINE) == 1
    assert _FINDING_BODY in final_body
    assert accepted_packet.decision.verdict == "failure"
    assert refused_packet.decision.verdict == accepted_packet.decision.verdict
    assert refused_packet.decision.reason == accepted_packet.decision.reason
    assert accepted.outcome is not None
    assert accepted.outcome.value == "passed"
    assert refused.outcome is accepted.outcome
    assert refused.failure_reason == accepted.failure_reason
    assert refused_packet.agent_terminal_verdict == "request_changes"


async def test_refused_approve_is_still_downgraded_and_inconclusive(tmp_path: Path) -> None:
    github = _RefusesEventGitHub(refused_event="APPROVE", body=_refusal_body(_OWN_PR_APPROVE))
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted", pr_approve_enabled=True)
    await submit_verdict(ctx, "approve", [])

    result = await publish_pull_request_review(ctx)

    refused, published = github.review_payloads
    assert [refused["event"], published["event"]] == ["APPROVE", "COMMENT"]
    assert published["body"] == refused["body"]
    assert result["eventDowngraded"] == {"requested": "APPROVE", "published": "COMMENT"}
    assert result["approveFallbackDueTo422"] is True
    assert review_outcome(ctx).value == "inconclusive"


async def test_a_line_outside_the_diff_keeps_the_requested_event(tmp_path: Path) -> None:
    github = _RefusesAnchorGitHub()
    ctx = await _request_changes_ctx(tmp_path, github)

    result = await publish_pull_request_review(ctx)

    assert {post["event"] for post in github.review_payloads} == {"REQUEST_CHANGES"}
    assert "comments" not in github.review_payloads[-1]
    assert _FINDING_BODY in str(github.review_payloads[-1]["body"])
    assert "eventDowngraded" not in result
    assert _DOWNGRADE_LINE not in str(github.review_payloads[-1]["body"])


@pytest.mark.parametrize(
    "body",
    [
        {
            "message": "Validation Failed",
            "errors": [{"resource": "PullRequestReview", "field": "event", "code": "invalid"}],
            "documentation_url": _DOCS_URL,
        },
        {"message": "Unprocessable Entity", "documentation_url": _DOCS_URL},
    ],
    ids=["event-invalid-object", "no-errors"],
)
async def test_any_other_422_still_publishes_nothing(tmp_path: Path, body: dict[str, Any]) -> None:
    github = _RefusesEventGitHub(refused_event="REQUEST_CHANGES", body=body)
    ctx = await _request_changes_ctx(tmp_path, github)

    with pytest.raises(httpx.HTTPStatusError):
        await publish_pull_request_review(ctx)

    assert {post["event"] for post in github.review_payloads} == {"REQUEST_CHANGES"}
    assert github.review_bodies == {}
    assert ctx.tool_state.terminal_publication_failed is True
    assert review_outcome(ctx).value == "inconclusive"


async def test_accepted_request_changes_is_unchanged(tmp_path: Path) -> None:
    github = RecordingReviewGitHub()
    ctx = await _request_changes_ctx(tmp_path, github)

    result = await publish_pull_request_review(ctx)

    (posted,) = github.review_payloads
    assert posted["event"] == "REQUEST_CHANGES"
    assert _DOWNGRADE_LINE not in str(posted["body"])
    assert "eventDowngraded" not in result
    assert review_outcome(ctx).value == "passed"
