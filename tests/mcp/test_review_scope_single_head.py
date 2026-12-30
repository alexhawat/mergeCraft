"""A review scope binding is valid for one head only.

Binding head A then proving head B through ``establish_review_scope`` is refused
with an error naming both short SHAs; the earlier binding can no longer publish
a verdict, and no review is posted on A. Proving the same head twice stays a
no-op.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from tests.support.publication import (
    APP_DIFF,
    RecordingReviewGitHub,
    finding,
    publication_ctx,
    review_outcome,
    submit_verdict,
)
from tests.support.tool_context import github_client_from_ctx

from mergecraft.mcp.review_publish import publish_pull_request_review
from mergecraft.mcp.tool_state import primary_repo_state
from mergecraft.mcp.verdict import establish_review_scope_tool
from mergecraft.run_outcome import RunOutcome

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.mcp.context import ToolContext

_HEAD_A = "a" * 40
_HEAD_B = "b" * 40


class _SwitchingHeadGitHub(RecordingReviewGitHub):
    def __init__(self) -> None:
        super().__init__()
        self.head = _HEAD_A

    async def get_pull(self, owner: str, repo: str, pull_number: int) -> dict[str, Any]:
        del pull_number
        repo_ref = {"full_name": f"{owner}/{repo}"}
        return {
            "head": {"ref": "feature", "sha": self.head, "repo": repo_ref},
            "base": {"ref": "main", "sha": "0" * 40, "repo": repo_ref},
            "title": "PR",
            "html_url": "https://example.test/acme/demo/pull/7",
        }

    async def get(self, path: str, **kwargs: Any) -> Any:
        del kwargs
        if path.endswith("/files"):
            return [{"filename": "src/app.py", "patch": APP_DIFF.split("@@", 1)[1]}]
        return {}


def _ctx(tmp_path: Path, github: _SwitchingHeadGitHub) -> tuple[ToolContext, Path]:
    ctx = publication_ctx(
        tmp_path,
        github=github,
        trust_tier="trusted",
        pr_approve_enabled=True,
    )
    primary_repo_state(ctx.tool_state).checkout_sha = None
    diff_path = tmp_path / "scope.diff"
    diff_path.write_text(APP_DIFF, encoding="utf-8")
    return ctx, diff_path


def _scope_params(diff_path: Path, head: str) -> dict[str, str]:
    return {"diff_path": str(diff_path), "base_sha": "0" * 40, "head_sha": head}


@pytest.mark.asyncio
async def test_binding_a_then_proving_b_is_refused_naming_both_and_publishes_nothing(
    tmp_path: Path,
) -> None:
    github = _SwitchingHeadGitHub()
    ctx, diff_path = _ctx(tmp_path, github)
    first = await establish_review_scope_tool(ctx).execute(_scope_params(diff_path, _HEAD_A))
    assert first.is_error is False, first.content[0]["text"]

    github.head = _HEAD_B
    second = await establish_review_scope_tool(ctx).execute(_scope_params(diff_path, _HEAD_B))

    assert second.is_error is True
    message = str(second.content[0]["text"])
    assert _HEAD_A[:7] in message
    assert _HEAD_B[:7] in message
    from mergecraft.evidence.trajectory import record_tool_call

    record_tool_call(
        ctx.tool_state,
        tool="shell",
        arguments={"command": f"cat {diff_path}"},
        output=APP_DIFF,
        ok=True,
    )
    record_tool_call(ctx.tool_state, tool="shell", arguments={"command": "cat src/app.py"}, ok=True)
    await submit_verdict(ctx, "request_changes", [finding("Unchecked index.")])
    response = await publish_pull_request_review(ctx)

    assert response["success"] is False
    assert github.review_payloads == []
    assert review_outcome(ctx) is RunOutcome.inconclusive


@pytest.mark.asyncio
async def test_same_head_twice_is_a_noop_and_publishes_once(tmp_path: Path) -> None:
    github = _SwitchingHeadGitHub()
    ctx, diff_path = _ctx(tmp_path, github)
    first = await establish_review_scope_tool(ctx).execute(_scope_params(diff_path, _HEAD_A))
    second = await establish_review_scope_tool(ctx).execute(_scope_params(diff_path, _HEAD_A))

    assert first.is_error is False, first.content[0]["text"]
    assert second.is_error is False, second.content[0]["text"]
    assert primary_repo_state(ctx.tool_state).checkout_sha == _HEAD_A
    from mergecraft.evidence.trajectory import record_tool_call

    record_tool_call(
        ctx.tool_state,
        tool="shell",
        arguments={"command": f"cat {diff_path}"},
        output=APP_DIFF,
        ok=True,
    )
    record_tool_call(ctx.tool_state, tool="shell", arguments={"command": "cat src/app.py"}, ok=True)
    await submit_verdict(ctx, "request_changes", [finding("Unchecked index.")])
    await publish_pull_request_review(ctx)

    assert [payload.get("commit_id") for payload in github.review_payloads] == [_HEAD_A]
    assert github_client_from_ctx(ctx) is github
