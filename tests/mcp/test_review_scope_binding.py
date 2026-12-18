"""GREEN — review publication bound to run scope (AG2 / MCB-05)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pytest
from tests.support.github_fakes import StrictGitHubClient
from tests.support.tool_context import bind_github_client, github_client_from_ctx

from mergecraft.mcp.context import PayloadEvent, RepoIdentity, ResolvedPayload, ToolContext
from mergecraft.mcp.review import create_pull_request_review_tool
from mergecraft.mcp.tool_state import init_tool_state, primary_repo_state
from mergecraft.modes import compute_modes

if TYPE_CHECKING:
    from pathlib import Path


class _RecordingGitHub(StrictGitHubClient):
    """Capture review payloads and count SCM create_review calls."""

    def __init__(self) -> None:
        super().__init__(token="test-token")
        self.review_payloads: list[dict[str, Any]] = []
        self.review_pull_numbers: list[int] = []
        self.create_review_calls: int = 0

    async def create_review(
        self, owner: str, repo: str, pull_number: int, **payload: Any
    ) -> dict[str, Any]:
        self.create_review_calls += 1
        self.review_pull_numbers.append(pull_number)
        self.review_payloads.append(payload)
        return {"id": 1, "node_id": "n1", "html_url": "https://x/1", "state": "COMMENTED"}


def _review_ctx(tmp_path: Path, *, pr_number: int = 7) -> ToolContext:
    ctx = ToolContext(
        agent_id="claude",
        repo=RepoIdentity(owner="acme", name="demo"),
        payload=ResolvedPayload(event=PayloadEvent(trigger="unknown")),
        github=_RecordingGitHub(),
        github_installation_token="",
        git_token="",
        api_token="",
        modes=compute_modes("claude"),
        tool_state=init_tool_state(owner="acme", name="demo", dir=str(tmp_path)),
        mcp_server_url="",
        tmpdir=str(tmp_path),
        trust_tier="trusted",
    )
    bind_github_client(ctx, _RecordingGitHub())
    state = ctx.tool_state
    state.pr_number = pr_number
    state.selected_mode = "Review"
    primary = primary_repo_state(state)
    primary.issue_number = pr_number
    primary.checkout_sha = "deadbeef"
    diff_path = tmp_path / "diff.patch"
    diff_path.write_text("diff --git a/x b/x\n", encoding="utf-8")
    primary.diff_path = str(diff_path)
    return ctx


def _bound_client(ctx: ToolContext) -> _RecordingGitHub:
    return cast("_RecordingGitHub", github_client_from_ctx(ctx))


def _error_text(result: object) -> str:
    from mergecraft.mcp.shared import ToolResult

    assert isinstance(result, ToolResult)
    assert result.is_error is True
    return str(result.content[0]["text"])


@pytest.mark.asyncio
async def test_mismatched_pull_number_raises(tmp_path: Path) -> None:
    ctx = _review_ctx(tmp_path, pr_number=7)
    spec = create_pull_request_review_tool(ctx)
    result = await spec.execute({"pull_number": 8, "body": "review body", "comments": []})
    assert "PR #8" in _error_text(result)


@pytest.mark.asyncio
async def test_mismatched_pull_number_makes_zero_scm_calls(tmp_path: Path) -> None:
    ctx = _review_ctx(tmp_path, pr_number=7)
    client = _bound_client(ctx)
    spec = create_pull_request_review_tool(ctx)
    result = await spec.execute({"pull_number": 8, "body": "review body", "comments": []})
    assert result.is_error is True
    assert client.create_review_calls == 0


@pytest.mark.asyncio
async def test_mismatched_pull_number_leaves_issue_number_unchanged(tmp_path: Path) -> None:
    ctx = _review_ctx(tmp_path, pr_number=7)
    primary = primary_repo_state(ctx.tool_state)
    spec = create_pull_request_review_tool(ctx)
    result = await spec.execute({"pull_number": 8, "body": "review body", "comments": []})
    assert result.is_error is True
    assert primary.issue_number == 7


@pytest.mark.asyncio
async def test_mismatched_commit_id_raises(tmp_path: Path) -> None:
    ctx = _review_ctx(tmp_path, pr_number=7)
    spec = create_pull_request_review_tool(ctx)
    result = await spec.execute(
        {
            "pull_number": 7,
            "body": "review body",
            "comments": [],
            "commit_id": "not-the-checkout-sha",
        }
    )
    message = _error_text(result).lower()
    assert any(token in message for token in ("commit", "sha", "checkout"))


@pytest.mark.asyncio
async def test_unbound_run_rejects_caller_supplied_pull_number(tmp_path: Path) -> None:
    ctx = _review_ctx(tmp_path, pr_number=7)
    primary = primary_repo_state(ctx.tool_state)
    primary.issue_number = None
    ctx.tool_state.pr_number = None
    spec = create_pull_request_review_tool(ctx)
    result = await spec.execute({"pull_number": 8, "body": "review body", "comments": []})
    assert "bound" in _error_text(result).lower()


@pytest.mark.asyncio
async def test_unbound_run_rejects_caller_supplied_commit_id(tmp_path: Path) -> None:
    ctx = _review_ctx(tmp_path, pr_number=7)
    primary = primary_repo_state(ctx.tool_state)
    primary.checkout_sha = None
    spec = create_pull_request_review_tool(ctx)
    result = await spec.execute(
        {
            "pull_number": 7,
            "body": "review body",
            "comments": [],
            "commit_id": "deadbeef",
        }
    )
    assert "checkout" in _error_text(result).lower()


_MUTATING_REVIEW_TOOLS: tuple[tuple[str, dict[str, Any]], ...] = (
    (
        "create_pull_request_review",
        {"pull_number": 8, "body": "x", "comments": []},
    ),
)


@pytest.mark.asyncio
async def test_get_issue_mutation_does_not_retarget_publication(tmp_path: Path) -> None:
    """get_issue mutating primary.issue_number must not retarget publication."""
    ctx = _review_ctx(tmp_path, pr_number=7)
    primary = primary_repo_state(ctx.tool_state)
    primary.issue_number = 8
    client = _bound_client(ctx)
    spec = create_pull_request_review_tool(ctx)
    result = await spec.execute({"body": "review body", "comments": []})
    assert result.is_error is not True, _error_text(result) if result.is_error else ""
    assert client.create_review_calls == 1
    assert client.review_pull_numbers == [7]


@pytest.mark.asyncio
async def test_get_issue_mutation_with_wrong_legacy_pull_number_refuses(tmp_path: Path) -> None:
    ctx = _review_ctx(tmp_path, pr_number=7)
    primary = primary_repo_state(ctx.tool_state)
    primary.issue_number = 8
    client = _bound_client(ctx)
    spec = create_pull_request_review_tool(ctx)
    result = await spec.execute({"pull_number": 8, "body": "review body", "comments": []})
    assert result.is_error is True
    assert "PR #8" in _error_text(result)
    assert client.create_review_calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(("tool_name", "params"), _MUTATING_REVIEW_TOOLS)
async def test_hypothesis_arbitrary_mismatched_targets_never_reach_io(
    tmp_path: Path,
    tool_name: str,
    params: dict[str, Any],
) -> None:
    """Every mutating review tool refuses a PR target that differs from run scope."""
    ctx = _review_ctx(tmp_path, pr_number=7)
    client = _bound_client(ctx)
    if tool_name != "create_pull_request_review":
        pytest.fail(f"unknown mutating review tool {tool_name!r}")
    spec = create_pull_request_review_tool(ctx)
    result = await spec.execute(params)
    assert result.is_error is True
    assert "PR" in _error_text(result)
    assert client.create_review_calls == 0
