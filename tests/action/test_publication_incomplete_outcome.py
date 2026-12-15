"""An incomplete publication ends the run ``inconclusive`` (exit 20).

When GitHub holds the review but a recorded finding is missing from its inline
comments (``publicationIncomplete``), the run outcome is ``inconclusive``, the
completion check is ``neutral`` and the approval check is not ``success``. A
run with no inline comments to lose is unaffected.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from tests.support.finalize_harness import run_finalize
from tests.support.github_error_bodies import github_http_error
from tests.support.publication import (
    HEAD_SHA,
    RecordingReviewGitHub,
    finding,
    publication_ctx,
    submit_verdict,
)

from mergecraft.run_outcome import RunOutcome, exit_code_for_outcome

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.mcp.context import ToolContext

_REVIEW_URL = "https://api.github.com/repos/acme/demo/pulls/7/reviews"
_LINE_12_PATCH = "@@ -10,4 +10,4 @@\n line 10\n line 11\n+added 12\n line 13\n"


class _MixedRejectingGitHub(RecordingReviewGitHub):
    """Reject a review mixing an anchorable comment with a line-20 comment."""

    async def create_review(
        self, owner: str, repo: str, pull_number: int, **payload: Any
    ) -> dict[str, Any]:
        comments = payload.get("comments") or []
        if any(comment.get("line") == 20 for comment in comments):
            raise github_http_error("review_422_mixed", method="POST", url=_REVIEW_URL)
        return await super().create_review(owner, repo, pull_number, **payload)

    async def get(self, path: str, **kwargs: Any) -> Any:
        del kwargs
        if path.endswith("/files"):
            return [{"filename": "src/app.py", "patch": _LINE_12_PATCH}]
        return {}

    async def get_pull(self, owner: str, repo: str, pull_number: int) -> dict[str, Any]:
        del pull_number
        repo_ref = {"full_name": f"{owner}/{repo}"}
        return {
            "head": {"ref": "feature", "sha": HEAD_SHA, "repo": repo_ref},
            "base": {"ref": "main", "sha": "0" * 40, "repo": repo_ref},
        }


def _ctx(tmp_path: Path, github: RecordingReviewGitHub) -> ToolContext:
    return publication_ctx(
        tmp_path,
        github=github,
        trust_tier="trusted",
        pr_approve_enabled=True,
    )


@pytest.mark.asyncio
@pytest.mark.xfail(reason="green after W8", strict=True)
async def test_publication_incomplete_is_inconclusive_with_neutral_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = _MixedRejectingGitHub()
    ctx = _ctx(tmp_path, github)
    await submit_verdict(ctx, "approve", [finding("Minor note on line 20.", line=20)])

    record = await run_finalize(ctx, monkeypatch=monkeypatch, real_publish=True)

    assert ctx.tool_state.publication_incomplete
    assert record.outcome is RunOutcome.inconclusive
    call = record.publish_calls[-1]
    assert call["conclusion"] == "neutral"
    packet = call["packet"]
    assert packet is not None
    assert packet.decision is not None
    assert packet.decision.verdict != "success"
    assert exit_code_for_outcome(record.outcome) == 20


@pytest.mark.asyncio
async def test_a_run_with_no_inline_comments_to_lose_stays_passed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = RecordingReviewGitHub()
    ctx = _ctx(tmp_path, github)
    await submit_verdict(ctx, "approve")

    record = await run_finalize(ctx, monkeypatch=monkeypatch, real_publish=True)

    assert list(ctx.tool_state.publication_incomplete) == []
    assert record.outcome is RunOutcome.passed
    assert record.publish_calls[-1]["conclusion"] == "success"
    assert exit_code_for_outcome(record.outcome) == 0
