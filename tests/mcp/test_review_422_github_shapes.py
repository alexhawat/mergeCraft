"""GitHub's real 422 bodies: both shapes recognised, anchorable comments kept.

GitHub answers an unanchorable inline comment with either the object form (a
dict per error, optionally with an index) or the string form (a plain list of
messages, no index). A string-form rejection used to be read as "not an anchor
problem", so every inline comment was dropped and the event quietly downgraded.

Contracts:

* the string form is recognised as an anchor 422 and carries no index;
* when the index is unknown, the publisher re-anchors against the pull's own
  files, demotes only the comments those files cannot anchor, and keeps the
  event;
* when nothing can be re-anchored it demotes every comment and still keeps the
  event;
* an event change is recorded on the receipt and reads ``inconclusive``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import pytest
from tests.support.github_error_bodies import github_http_error
from tests.support.publication import (
    HEAD_SHA,
    PR_NUMBER,
    RecordingReviewGitHub,
    finding,
    publication_ctx,
    review_outcome,
    submit_verdict,
)

from mergecraft.mcp.inline_anchors import is_comments_anchor_422_response, parse_comment_422_index
from mergecraft.mcp.review_publish import (
    create_github_review_with_anchor_recovery,
    publish_github_review,
    publish_pull_request_review,
)
from mergecraft.run_outcome import RunOutcome

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.mcp.context import ToolContext

_REVIEW_URL = "https://api.github.com/repos/acme/demo/pulls/7/reviews"

# A files-API patch that anchors RIGHT-side lines 10-13 only, so a finding on
# line 12 re-anchors and a finding on line 20 cannot.
_LINE_12_PATCH = "@@ -10,4 +10,4 @@\n line 10\n line 11\n+added 12\n line 13\n"

Reject = Callable[[dict[str, Any]], "str | None"]


class _ScriptedReviewGitHub(RecordingReviewGitHub):
    """Reject a review POST with a scripted error kind, then record what is retried."""

    def __init__(self, reject: Reject, *, patch: str = _LINE_12_PATCH) -> None:
        super().__init__()
        self._reject = reject
        self._patch = patch

    async def create_review(
        self, owner: str, repo: str, pull_number: int, **payload: Any
    ) -> dict[str, Any]:
        kind = self._reject(payload)
        if kind is not None:
            self.review_payloads.append(dict(payload))
            raise github_http_error(kind, method="POST", url=_REVIEW_URL)
        return await super().create_review(owner, repo, pull_number, **payload)

    async def get(self, path: str, **kwargs: Any) -> Any:
        del kwargs
        if path.endswith("/files"):
            return [{"filename": "src/app.py", "patch": self._patch}]
        return {}

    async def get_pull(self, owner: str, repo: str, pull_number: int) -> dict[str, Any]:
        del pull_number
        repo_ref = {"full_name": f"{owner}/{repo}"}
        return {
            "head": {"ref": "feature", "sha": HEAD_SHA, "repo": repo_ref},
            "base": {"ref": "main", "sha": "0" * 40, "repo": repo_ref},
        }


def _line_of(comment: dict[str, Any]) -> int | None:
    line = comment.get("line")
    return int(line) if isinstance(line, int) else None


def _rejects_line_20(payload: dict[str, Any]) -> str | None:
    # GitHub's recorded answer to a review mixing an anchorable and an
    # unanchorable comment: the whole review is refused, no index.
    if any(_line_of(comment) == 20 for comment in payload.get("comments") or []):
        return "review_422_mixed"
    return None


def _rejects_any_comment(payload: dict[str, Any]) -> str | None:
    return "review_422_unanchorable_strings" if payload.get("comments") else None


def _ctx(
    tmp_path: Path,
    github: RecordingReviewGitHub,
    *,
    pr_approve_enabled: bool = False,
) -> ToolContext:
    return publication_ctx(
        tmp_path,
        github=github,
        trust_tier="trusted",
        pr_approve_enabled=pr_approve_enabled,
    )


def _posts(github: RecordingReviewGitHub) -> list[tuple[str, list[int | None]]]:
    return [
        (
            str(payload.get("event")),
            [_line_of(comment) for comment in payload.get("comments") or []],
        )
        for payload in github.review_payloads
    ]


def test_string_errors_are_recognised_as_anchor_422() -> None:
    """A string-form 422 is anchor-related, and it names no comment index."""
    error = github_http_error("review_422_unanchorable_strings", method="POST", url=_REVIEW_URL)

    assert is_comments_anchor_422_response(error.response) is True
    assert parse_comment_422_index(error.response) is None


@pytest.mark.asyncio
async def test_string_422_keeps_anchorable_comments_and_event(tmp_path: Path) -> None:
    """A string 422 re-anchors against the PR files: line 12 inline, line 20 in the body."""
    github = _ScriptedReviewGitHub(_rejects_line_20)
    ctx = _ctx(tmp_path, github)
    await submit_verdict(
        ctx, "request_changes", [finding("line 12", line=12), finding("line 20", line=20)]
    )

    response = await publish_pull_request_review(ctx)

    assert _posts(github) == [("REQUEST_CHANGES", [12, 20]), ("REQUEST_CHANGES", [12])]
    assert response["success"] is True
    assert "line 20" in str(github.review_payloads[-1].get("body") or "")
    receipt = ctx.tool_state.review
    assert receipt is not None
    assert getattr(receipt, "published_event", None) == "REQUEST_CHANGES"
    assert review_outcome(ctx) is RunOutcome.passed


@pytest.mark.asyncio
async def test_unresolvable_string_422_demotes_all_but_keeps_event(tmp_path: Path) -> None:
    """Nothing re-anchors: every comment is demoted, the event stays REQUEST_CHANGES."""
    github = _ScriptedReviewGitHub(_rejects_any_comment)
    ctx = _ctx(tmp_path, github)
    await submit_verdict(
        ctx, "request_changes", [finding("line 12", line=12), finding("line 20", line=20)]
    )

    response = await publish_pull_request_review(ctx)

    assert response["success"] is True
    final = github.review_payloads[-1]
    assert final["event"] == "REQUEST_CHANGES"
    assert "comments" not in final
    body = str(final.get("body") or "")
    assert "line 12" in body
    assert "line 20" in body
    receipt = ctx.tool_state.review
    assert receipt is not None
    assert getattr(receipt, "published_event", None) == "REQUEST_CHANGES"


@pytest.mark.asyncio
async def test_event_downgrade_is_recorded_and_inconclusive(tmp_path: Path) -> None:
    """An APPROVE GitHub refuses is published as COMMENT, recorded, and inconclusive."""
    github = _ScriptedReviewGitHub(
        lambda payload: "review_422_own_pr_approve" if payload.get("event") == "APPROVE" else None
    )
    ctx = _ctx(tmp_path, github, pr_approve_enabled=True)
    await submit_verdict(ctx, "approve")

    response = await publish_pull_request_review(ctx)

    assert [payload["event"] for payload in github.review_payloads] == ["APPROVE", "COMMENT"]
    assert response.get("eventDowngraded") == {"requested": "APPROVE", "published": "COMMENT"}
    receipt = ctx.tool_state.review
    assert receipt is not None
    assert getattr(receipt, "requested_event", None) == "APPROVE"
    assert getattr(receipt, "published_event", None) == "COMMENT"
    assert review_outcome(ctx) is RunOutcome.inconclusive


@pytest.mark.asyncio
async def test_object_form_with_index_demotes_only_that_comment(tmp_path: Path) -> None:
    """Characterisation: the object form with an index demotes exactly that comment."""
    github = _ScriptedReviewGitHub(
        lambda payload: (
            "review_422_comments_object_index"
            if any(_line_of(comment) == 20 for comment in payload.get("comments") or [])
            else None
        )
    )
    ctx = _ctx(tmp_path, github)
    await submit_verdict(
        ctx, "request_changes", [finding("line 12", line=12), finding("line 20", line=20)]
    )

    response = await publish_pull_request_review(ctx)

    assert response["success"] is True
    assert _posts(github)[-1] == ("REQUEST_CHANGES", [12])


@pytest.mark.asyncio
async def test_approve_with_approvals_disabled_is_not_a_downgrade(tmp_path: Path) -> None:
    """Characterisation: with approvals off the run requests COMMENT, so nothing changed."""
    github = RecordingReviewGitHub()
    ctx = _ctx(tmp_path, github, pr_approve_enabled=False)
    await submit_verdict(ctx, "approve")

    response = await publish_pull_request_review(ctx)

    assert [payload["event"] for payload in github.review_payloads] == ["COMMENT"]
    assert "eventDowngraded" not in response
    assert review_outcome(ctx) is RunOutcome.passed


@pytest.mark.asyncio
async def test_non_anchor_422_without_comments_is_unchanged(tmp_path: Path) -> None:
    """Characterisation: a non-anchor 422 on a comment-less review keeps its event."""
    calls = {"n": 0}

    def _reject_first(payload: dict[str, Any]) -> str | None:
        calls["n"] += 1
        return "review_422_approve_rejected" if calls["n"] == 1 else None

    github = _ScriptedReviewGitHub(_reject_first)
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted")

    response = await publish_github_review(
        ctx,
        {
            "pull_number": PR_NUMBER,
            "body": "A comment review.",
            "comments": [],
        },
    )

    assert response["success"] is True
    assert [payload["event"] for payload in github.review_payloads] == ["COMMENT", "COMMENT"]
    checked_payloads = list(github.review_payloads)
    assert checked_payloads
    assert all("comments" not in payload for payload in checked_payloads)


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", ["", "\n```suggestion\nreplacement\n```"])
async def test_reanchoring_that_only_moves_an_anchor_is_progress(
    tmp_path: Path, suffix: str
) -> None:
    """A re-anchor that only adjusts anchor fields is progress, not a no-op."""
    calls = {"n": 0}

    def _reject_first(payload: dict[str, Any]) -> str | None:
        calls["n"] += 1
        return "review_422_unanchorable_strings" if calls["n"] == 1 else None

    github = _ScriptedReviewGitHub(_reject_first)
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted")
    payload = {
        "event": "REQUEST_CHANGES",
        "commit_id": HEAD_SHA,
        "body": "Body",
        # start_line 99 is outside the PR's patch; re-anchoring drops it and
        # leaves line 12, changing anchor fields only.
        "comments": [
            {"path": "src/app.py", "line": 12, "start_line": 99, "body": "Inline." + suffix}
        ],
    }

    result, _approve_fallback = await create_github_review_with_anchor_recovery(
        ctx, pull_number=PR_NUMBER, payload=payload
    )

    assert result["id"] == 2
    assert _posts(github) == [("REQUEST_CHANGES", [12]), ("REQUEST_CHANGES", [12])]
    final = github.review_payloads[-1]
    (recovered,) = final["comments"]
    assert "start_line" not in recovered
    assert recovered["body"] == "Inline."
    assert "demoted inline finding" not in str(final.get("body") or "")
