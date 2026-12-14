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
from tests.support.github_error_bodies import github_error_body, github_http_error
from tests.support.publication import (
    RecordingReviewGitHub,
    finding,
    publication_ctx,
    review_outcome,
    submit_verdict,
)

from mergecraft.mcp.review import publish_pull_request_review

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from mergecraft.mcp.context import ToolContext

_DOWNGRADE_LINE = (
    "Changes requested. GitHub does not accept a change request from the account that "
    "opened this pull request, so this review is posted as a comment."
)
_FINDING_BODY = "Verified Major: the retry loop never backs off."


def _github_422(kind: str, *, wording: Callable[[str], str] | None = None) -> httpx.HTTPStatusError:
    """The scripted 422 for ``kind``; ``wording`` re-cases its ``errors[]`` strings."""
    error = github_http_error(
        kind, method="POST", url="https://api.github.com/repos/acme/demo/pulls/7/reviews"
    )
    if wording is None:
        return error
    body = github_error_body(kind)
    body["errors"] = [wording(text) for text in body["errors"]]
    response = httpx.Response(error.response.status_code, request=error.request, json=body)
    return httpx.HTTPStatusError(str(error), request=error.request, response=response)


class _RefusesEventGitHub(RecordingReviewGitHub):
    """Answers a review POST carrying ``refused_event`` with the 422 named ``kind``."""

    def __init__(
        self, *, refused_event: str, kind: str, wording: Callable[[str], str] | None = None
    ) -> None:
        super().__init__()
        self._refused_event = refused_event
        self._kind = kind
        self._wording = wording

    async def create_review(
        self, owner: str, repo: str, pull_number: int, **payload: Any
    ) -> dict[str, Any]:
        if payload.get("event") == self._refused_event:
            self.review_payloads.append(dict(payload))
            raise _github_422(self._kind, wording=self._wording)
        return await super().create_review(owner, repo, pull_number, **payload)


class _RefusesAnchorGitHub(RecordingReviewGitHub):
    """Refuses any review that still carries inline comments, as for a line outside the diff."""

    async def create_review(
        self, owner: str, repo: str, pull_number: int, **payload: Any
    ) -> dict[str, Any]:
        if payload.get("comments"):
            self.review_payloads.append(dict(payload))
            raise _github_422("review_422_unanchorable_strings")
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
    "wording",
    [None, str.lower, str.upper],
    ids=["github-wording", "lower-case", "upper-case"],
)
async def test_refused_request_changes_is_published_as_a_comment(
    tmp_path: Path, wording: Callable[[str], str] | None
) -> None:
    github = _RefusesEventGitHub(
        refused_event="REQUEST_CHANGES",
        kind="review_422_own_pr_request_changes",
        wording=wording,
    )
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
        refused_event="REQUEST_CHANGES", kind="review_422_own_pr_request_changes"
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
    github = _RefusesEventGitHub(refused_event="APPROVE", kind="review_422_own_pr_approve")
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
    "kind",
    ["review_422_commit_not_in_pr", "review_422_approve_rejected", "review_422_no_errors"],
    ids=["commit-not-in-pr", "event-invalid-object", "no-errors"],
)
async def test_any_other_422_still_publishes_nothing(tmp_path: Path, kind: str) -> None:
    github = _RefusesEventGitHub(refused_event="REQUEST_CHANGES", kind=kind)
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


class _AnchorsThenRefusalGitHub(RecordingReviewGitHub):
    """Refuses inline comments by index, and ``REQUEST_CHANGES`` for the PR's author.

    ``refusal_first`` decides which check GitHub answers first when a POST
    would fail both.
    """

    def __init__(self, *, refusal_first: bool) -> None:
        super().__init__()
        self._refusal_first = refusal_first

    async def create_review(
        self, owner: str, repo: str, pull_number: int, **payload: Any
    ) -> dict[str, Any]:
        refused = payload.get("event") == "REQUEST_CHANGES"
        unanchored = bool(payload.get("comments"))
        if refused and (self._refusal_first or not unanchored):
            self.review_payloads.append(dict(payload))
            raise _github_422("review_422_own_pr_request_changes")
        if unanchored:
            self.review_payloads.append(dict(payload))
            raise _github_422("review_422_comments_object_index")
        return await super().create_review(owner, repo, pull_number, **payload)


@pytest.mark.parametrize("comment_count", [7, 8, 9, 12])
@pytest.mark.parametrize("refusal_first", [False, True], ids=["anchors-first", "refusal-first"])
async def test_a_refusal_after_many_anchor_422s_still_publishes_the_comment(
    tmp_path: Path, comment_count: int, refusal_first: bool
) -> None:
    """The retry ceiling never turns the own-pull-request refusal into a lost review."""
    from mergecraft.mcp.review_publish import create_github_review_with_anchor_recovery

    github = _AnchorsThenRefusalGitHub(refusal_first=refusal_first)
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted")
    payload = {
        "event": "REQUEST_CHANGES",
        "body": _FINDING_BODY,
        "commit_id": "abc123",
        "comments": [
            {"path": "src/app.py", "line": 12, "body": f"finding {index}"}
            for index in range(comment_count)
        ],
    }
    posted: list[dict[str, Any]] = []

    try:
        await create_github_review_with_anchor_recovery(
            ctx, pull_number=7, payload=payload, posted=posted
        )
    except httpx.HTTPStatusError:
        events = [post["event"] for post in github.review_payloads]
        pytest.fail(f"the refused change request published nothing (POSTs: {events})")

    (published,) = posted
    assert published["event"] == "COMMENT"
    assert _first_visible_line(published["body"]) == _DOWNGRADE_LINE
    assert str(published["body"]).count(_DOWNGRADE_LINE) == 1
    assert _FINDING_BODY in str(published["body"])
    # The refusal is answered once; every later attempt keeps the COMMENT event.
    events = [post["event"] for post in github.review_payloads] + [published["event"]]
    first_comment = events.index("COMMENT")
    assert set(events[:first_comment]) == {"REQUEST_CHANGES"}
    assert set(events[first_comment:]) == {"COMMENT"}


class _RefusedThenLostGitHub(_RefusesEventGitHub):
    """Refuses the change request, then accepts the COMMENT but loses its response.

    ``lost`` is the error the run sees instead of the create response. GitHub
    lists the accepted review afterwards, as the trusted publisher's.
    """

    def __init__(self, *, lost: Exception | None) -> None:
        super().__init__(refused_event="REQUEST_CHANGES", kind="review_422_own_pr_request_changes")
        self._lost: Exception | None = lost

    async def create_review(
        self, owner: str, repo: str, pull_number: int, **payload: Any
    ) -> dict[str, Any]:
        result = await super().create_review(owner, repo, pull_number, **payload)
        if self._lost is not None:
            lost, self._lost = self._lost, None
            raise lost
        return result

    async def list_reviews(
        self, owner: str, repo: str, pull_number: int, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del owner, repo, pull_number, kwargs
        return [
            {
                "id": review_id,
                "node_id": f"n{review_id}",
                "state": "COMMENTED",
                "commit_id": self.review_payloads[review_id - 1].get("commit_id"),
                "user": {"login": "github-actions[bot]", "type": "Bot"},
                "body": body,
            }
            for review_id, body in self.review_bodies.items()
        ]


@pytest.fixture
def finalize_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.support import publication

    monkeypatch.setattr(publication, "HEAD_SHA", "a" * 40)
    monkeypatch.setenv("MERGECRAFT_EVIDENCE_DIR", str(tmp_path / "artifacts"))
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")


@pytest.mark.usefixtures("finalize_env")
async def test_a_lost_comment_response_keeps_the_line_and_stays_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GitHub accepted the downgraded review, but its create response was lost."""
    lost = github_http_error(
        "server_error_502",
        method="POST",
        url="https://api.github.com/repos/acme/demo/pulls/7/reviews",
    )
    github = _RefusedThenLostGitHub(lost=lost)
    ctx = await _request_changes_ctx(tmp_path, github)
    ctx.run_id = 42

    record = await run_finalize(ctx, monkeypatch=monkeypatch, real_publish=True)

    created = [post["event"] for post in github.review_payloads]
    assert created == ["REQUEST_CHANGES", "COMMENT"], "no second review is posted"
    (final_body,) = github.review_bodies.values()
    assert github.review_updates, "the record is written onto the accepted review"
    assert _first_visible_line(final_body) == _DOWNGRADE_LINE
    assert final_body.count(_DOWNGRADE_LINE) == 1
    receipt = ctx.tool_state.review
    assert receipt is not None
    assert (receipt.requested_event, receipt.published_event) == ("REQUEST_CHANGES", "COMMENT")
    # GitHub shows a COMMENT, which proves no verdict: the run stays fail-closed.
    assert receipt.verdict is None
    assert record.outcome is not None
    assert record.outcome.value == "inconclusive"


@pytest.mark.usefixtures("finalize_env")
async def test_a_record_found_again_after_a_lost_receipt_keeps_the_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record is rewritten onto this attempt's review found by its markers."""
    from mergecraft.action.review_record import publish_deterministic_record

    github = _RefusedThenLostGitHub(lost=None)
    ctx = await _request_changes_ctx(tmp_path, github)
    ctx.run_id = 42
    record = await run_finalize(ctx, monkeypatch=monkeypatch, real_publish=True)
    (review_id,) = github.review_bodies
    assert _first_visible_line(github.review_bodies[review_id]) == _DOWNGRADE_LINE
    ctx.tool_state.review = None  # the receipt of the record's own write was lost

    await publish_deterministic_record(
        pull_number=7, packet=record.publish_calls[-1]["packet"], ctx=ctx
    )

    assert [post["event"] for post in github.review_payloads] == ["REQUEST_CHANGES", "COMMENT"]
    assert github.review_updates[-1][0] == review_id
    final_body = github.review_bodies[review_id]
    assert _first_visible_line(final_body) == _DOWNGRADE_LINE
    assert final_body.count(_DOWNGRADE_LINE) == 1
    receipt = ctx.tool_state.review
    assert receipt is not None
    assert (receipt.requested_event, receipt.published_event) == ("REQUEST_CHANGES", "COMMENT")
    assert receipt.verdict is None
