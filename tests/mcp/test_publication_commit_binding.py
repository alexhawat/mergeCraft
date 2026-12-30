"""A review is published only on the commit this run reviewed, once per commit.

Contracts:

* no bound commit -> nothing is posted, the refusal is recorded, the run reads
  ``inconclusive``;
* ``establish_review_scope`` binds the API head it validated, so the route that
  used to leave the SHA unbound now publishes on it;
* a second publication for the same commit and verdict posts nothing;
* a different verdict on the same commit keeps the mismatch response and posts
  no second review.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from tests.support.publication import (
    APP_DIFF,
    HEAD_SHA,
    RecordingReviewGitHub,
    finding,
    publication_ctx,
    review_outcome,
    submit_verdict,
)

from mergecraft.mcp.review_publish import publish_pull_request_review
from mergecraft.mcp.tool_state import primary_repo_state
from mergecraft.mcp.verdict import establish_review_scope_tool
from mergecraft.run_outcome import RunOutcome
from mergecraft.utils.agent_resolve import _prepare_chain_attempt

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.mcp.context import ToolContext


class _PRHeadGitHub(RecordingReviewGitHub):
    """Recording GitHub that also serves the PR head and its changed files."""

    def __init__(self, *, head_sha: str = HEAD_SHA) -> None:
        super().__init__()
        self._head_sha = head_sha

    async def get_pull(self, owner: str, repo: str, pull_number: int) -> dict[str, Any]:
        del pull_number
        repo_ref = {"full_name": f"{owner}/{repo}"}
        return {
            "head": {"ref": "feature", "sha": self._head_sha, "repo": repo_ref},
            "base": {"ref": "main", "sha": "0" * 40, "repo": repo_ref},
            "title": "PR",
            "html_url": "https://example.test/acme/demo/pull/7",
        }

    async def get(self, path: str, **kwargs: Any) -> Any:
        del kwargs
        if path.endswith("/files"):
            return [{"filename": "src/app.py", "patch": APP_DIFF.split("@@", 1)[1]}]
        return {}


def _unbound_ctx(tmp_path: Path) -> ToolContext:
    """A Review context whose scope diff is registered but no checkout is bound."""
    ctx = publication_ctx(
        tmp_path,
        github=_PRHeadGitHub(),
        trust_tier="trusted",
        pr_approve_enabled=True,
    )
    primary_repo_state(ctx.tool_state).checkout_sha = None
    return ctx


def _review_outcome(ctx: ToolContext) -> RunOutcome:
    """Classify this run's outcome through the production publication classifier."""
    return review_outcome(ctx)


def _read_the_scope_diff(ctx: ToolContext) -> None:
    """Record the reviewer reading the diff the scope tool just registered.

    Re-registering the scope moves ``review_scope_tool_call_start``, so the read
    ``publication_ctx`` made no longer covers this scope. The fixture diff adds no
    line, and a hunk that adds nothing is evidenced only by its diff section.
    """
    from mergecraft.evidence.trajectory import record_tool_call

    diff_path = primary_repo_state(ctx.tool_state).diff_path
    assert diff_path is not None
    record_tool_call(
        ctx.tool_state,
        tool="shell",
        arguments={"command": f"cat {diff_path}"},
        output=APP_DIFF,
        ok=True,
    )


@pytest.mark.asyncio
async def test_review_is_not_published_without_a_bound_commit(tmp_path: Path) -> None:
    """No reviewed commit bound: no POST, the refusal is recorded, run inconclusive."""
    ctx = _unbound_ctx(tmp_path)
    await submit_verdict(ctx, "approve")

    response = await publish_pull_request_review(ctx)

    client = _client(ctx)
    assert client.review_payloads == []
    assert response["success"] is False
    assert "no reviewed commit" in str(response["reason"])
    assert ctx.tool_state.terminal_publication_failed is True
    assert _review_outcome(ctx) is RunOutcome.inconclusive


@pytest.mark.asyncio
async def test_establish_review_scope_binds_the_validated_head(tmp_path: Path) -> None:
    """The scope tool binds the lower-case API head; publishing posts it as commit_id."""
    ctx = _unbound_ctx(tmp_path)
    diff_path = tmp_path / "scope.diff"
    diff_path.write_text(APP_DIFF, encoding="utf-8")

    scoped = await establish_review_scope_tool(ctx).execute(
        {"diff_path": str(diff_path), "base_sha": "0" * 40, "head_sha": HEAD_SHA.upper()}
    )

    assert scoped.is_error is False, scoped.content[0]["text"]
    assert primary_repo_state(ctx.tool_state).checkout_sha == HEAD_SHA.lower()
    _read_the_scope_diff(ctx)
    await submit_verdict(ctx, "approve")
    await publish_pull_request_review(ctx)
    assert [payload["commit_id"] for payload in _client(ctx).review_payloads] == [HEAD_SHA]


@pytest.mark.asyncio
async def test_second_publish_on_same_commit_posts_nothing(tmp_path: Path) -> None:
    """Two publications after the scope tool: one POST, the second says ``skipped``."""
    ctx = _unbound_ctx(tmp_path)
    diff_path = tmp_path / "scope.diff"
    diff_path.write_text(APP_DIFF, encoding="utf-8")
    await establish_review_scope_tool(ctx).execute(
        {"diff_path": str(diff_path), "base_sha": "0" * 40, "head_sha": HEAD_SHA}
    )
    _read_the_scope_diff(ctx)
    await submit_verdict(ctx, "request_changes", [finding("Unchecked index.")])

    first = await publish_pull_request_review(ctx)
    second = await publish_pull_request_review(ctx)

    assert first["success"] is True
    assert len(_client(ctx).review_payloads) == 1
    assert second["skipped"] is True
    assert second["success"] is True


@pytest.mark.asyncio
async def test_checkout_bound_publish_posts_once_with_commit_id(tmp_path: Path) -> None:
    """Characterisation: a bound checkout publishes one review carrying its commit id."""
    ctx = publication_ctx(
        tmp_path,
        github=RecordingReviewGitHub(),
        trust_tier="trusted",
    )
    await submit_verdict(ctx, "request_changes", [finding("Unchecked index.")])

    await publish_pull_request_review(ctx)

    payloads = _client(ctx).review_payloads
    assert len(payloads) == 1
    assert payloads[0]["commit_id"] == HEAD_SHA
    assert payloads[0]["event"] == "REQUEST_CHANGES"


@pytest.mark.asyncio
async def test_different_verdict_same_commit_keeps_mismatch_response(tmp_path: Path) -> None:
    """Characterisation: GitHub holds attempt 1's verdict; no second review is posted."""
    ctx = publication_ctx(
        tmp_path,
        github=RecordingReviewGitHub(),
        trust_tier="trusted",
    )
    await submit_verdict(ctx, "request_changes", [finding("Unchecked index.")])
    await publish_pull_request_review(ctx)

    _prepare_chain_attempt(ctx.tool_state, 1)
    await submit_verdict(ctx, "approve")
    response = await publish_pull_request_review(ctx)

    assert len(_client(ctx).review_payloads) == 1
    assert response["success"] is False
    assert response["publicationMismatch"] is True
    assert ctx.tool_state.terminal_publication_mismatch is True


def _client(ctx: ToolContext) -> RecordingReviewGitHub:
    from tests.support.tool_context import github_client_from_ctx

    client = github_client_from_ctx(ctx)
    assert isinstance(client, RecordingReviewGitHub)
    return client
