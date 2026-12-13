"""A moving pull ref must not attach a review to another revision."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any

import pytest
from tests.mcp.test_checkout import _ctx_for, _git, _pr_repo_with_two_commits, _StubGitHub

from mergecraft.mcp.checkout import checkout_pr_tool
from mergecraft.mcp.tool_state import primary_repo_state

if TYPE_CHECKING:
    from pathlib import Path


class _OfflineGitHub(_StubGitHub):
    async def get(self, path: str, **kwargs: Any) -> Any:
        return [] if path.endswith("/files") else {}


@pytest.mark.asyncio
async def test_checkout_ref_moving_after_api_lookup_is_refused(tmp_path: Path) -> None:
    repo, advertised, _fetched = await asyncio.to_thread(_pr_repo_with_two_commits, tmp_path)
    await asyncio.to_thread(_git, repo, "checkout", "base")
    ctx = _ctx_for(
        repo,
        _OfflineGitHub(head_sha=advertised, reviews=[]),
        tmp_path,
        mode="Review",
        analyzers_mode="off",
    )

    result = await checkout_pr_tool(ctx).execute({"pull_number": 1})

    assert result.is_error, result.content
    assert "head changed" in str(result.content)
    assert primary_repo_state(ctx.tool_state).checkout_sha is None
    assert ctx.tool_state.scope_provenance is None
    assert not await asyncio.to_thread((repo / "new.py").exists)


@pytest.mark.asyncio
@pytest.mark.parametrize("missing_api_sha", [False, True])
async def test_checkout_records_the_verified_commit(tmp_path: Path, missing_api_sha: bool) -> None:
    repo, _first, fetched = await asyncio.to_thread(_pr_repo_with_two_commits, tmp_path)
    ctx = _ctx_for(
        repo,
        _OfflineGitHub(head_sha="" if missing_api_sha else fetched, reviews=[]),
        tmp_path,
        mode="Review",
        analyzers_mode="off",
    )

    result = await checkout_pr_tool(ctx).execute({"pull_number": 1})

    assert not result.is_error, result.content
    payload = json.loads(result.content[0]["text"])
    assert payload["headSha"] == fetched
    assert primary_repo_state(ctx.tool_state).checkout_sha == fetched
    assert ctx.tool_state.scope_provenance == "checkout"


@pytest.mark.asyncio
@pytest.mark.parametrize("head_fetch_fails", [False, True])
async def test_files_api_cannot_rebind_to_a_new_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, head_fetch_fails: bool
) -> None:
    from mergecraft.mcp import checkout as checkout_module

    repo, previous, fetched = await asyncio.to_thread(_pr_repo_with_two_commits, tmp_path)

    class MovingGitHub(_OfflineGitHub):
        async def get(self, path: str, **kwargs: Any) -> Any:
            if path.endswith("/files"):
                self._head_sha = previous
                return []
            return await super().get(path, **kwargs)

    if head_fetch_fails:
        monkeypatch.setattr(
            checkout_module, "_fetch_head_with_retry", lambda **kw: (False, "offline")
        )
    else:
        real_git = checkout_module._run_git

        def fail_diff(args: list[str], **kwargs: Any) -> str:
            if args[:2] == ["diff", "--merge-base"]:
                raise RuntimeError("unavailable base")
            return real_git(args, **kwargs)

        monkeypatch.setattr(checkout_module, "_run_git", fail_diff)
    ctx = _ctx_for(
        repo,
        MovingGitHub(head_sha=fetched, reviews=[]),
        tmp_path,
        mode="Review",
        analyzers_mode="off",
    )

    result = await checkout_pr_tool(ctx).execute({"pull_number": 1})

    assert result.is_error, result.content
    assert "head changed" in str(result.content)
    assert ctx.tool_state.scope_provenance is None


def _bind_run(
    ctx: Any, monkeypatch: pytest.MonkeyPatch, *, event_name: str, event_sha: str
) -> None:
    """Make ``ctx`` a run started by ``event_name`` for head ``event_sha`` (#1704)."""
    monkeypatch.setenv("GITHUB_EVENT_NAME", event_name)
    ctx.gh_event = {"pull_request": {"number": 1, "head": {"sha": event_sha}}}


@pytest.mark.asyncio
@pytest.mark.parametrize("event_name", ["pull_request", "pull_request_target"])
async def test_checkout_refuses_a_head_newer_than_the_run_was_started_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, event_name: str
) -> None:
    """The pull request moved after the run started: review nothing, publish nothing."""
    repo, started_for, newer = await asyncio.to_thread(_pr_repo_with_two_commits, tmp_path)
    await asyncio.to_thread(_git, repo, "checkout", "base")
    ctx = _ctx_for(
        repo,
        _OfflineGitHub(head_sha=newer, reviews=[]),
        tmp_path,
        mode="Review",
        analyzers_mode="off",
    )
    _bind_run(ctx, monkeypatch, event_name=event_name, event_sha=started_for)

    result = await checkout_pr_tool(ctx).execute({"pull_number": 1})

    assert result.is_error, result.content
    text = str(result.content)
    assert started_for[:12] in text
    assert newer[:12] in text
    assert "do not review" in text
    decision = ctx.tool_state.superseded_at_checkout
    assert decision is not None
    assert decision.tier == "skip"
    assert decision.recognizer == "supersededHead"
    assert primary_repo_state(ctx.tool_state).checkout_sha is None
    assert ctx.tool_state.scope_provenance is None
    assert not await asyncio.to_thread((repo / "new.py").exists)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("event_name", "bound_to_newer"),
    [
        ("pull_request_target", True),
        ("pull_request", True),
        # A comment or a dispatch asks for the pull request as it is now.
        ("issue_comment", False),
        ("workflow_dispatch", False),
    ],
)
async def test_checkout_proceeds_on_the_head_the_run_is_bound_to(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, event_name: str, bound_to_newer: bool
) -> None:
    repo, first, fetched = await asyncio.to_thread(_pr_repo_with_two_commits, tmp_path)
    ctx = _ctx_for(
        repo,
        _OfflineGitHub(head_sha=fetched, reviews=[]),
        tmp_path,
        mode="Review",
        analyzers_mode="off",
    )
    _bind_run(
        ctx, monkeypatch, event_name=event_name, event_sha=fetched if bound_to_newer else first
    )

    result = await checkout_pr_tool(ctx).execute({"pull_number": 1})

    assert not result.is_error, result.content
    assert primary_repo_state(ctx.tool_state).checkout_sha == fetched
    assert ctx.tool_state.superseded_at_checkout is None


async def _checkout_without_an_api_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, event_matches_ref: bool
) -> tuple[Any, Any, str]:
    repo, first, fetched = await asyncio.to_thread(_pr_repo_with_two_commits, tmp_path)
    ctx = _ctx_for(
        repo,
        _OfflineGitHub(head_sha="", reviews=[]),
        tmp_path,
        mode="Review",
        analyzers_mode="off",
    )
    _bind_run(
        ctx,
        monkeypatch,
        event_name="pull_request_target",
        event_sha=fetched if event_matches_ref else first,
    )
    result = await checkout_pr_tool(ctx).execute({"pull_number": 1})
    return ctx, result, fetched


@pytest.mark.asyncio
async def test_checkout_without_an_api_head_accepts_the_run_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, result, fetched = await _checkout_without_an_api_head(
        tmp_path, monkeypatch, event_matches_ref=True
    )

    assert not result.is_error, result.content
    assert primary_repo_state(ctx.tool_state).checkout_sha == fetched


@pytest.mark.asyncio
async def test_checkout_without_an_api_head_refuses_another_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no head in the API answer, the fetched ref must be the run's own commit."""
    ctx, result, _fetched = await _checkout_without_an_api_head(
        tmp_path, monkeypatch, event_matches_ref=False
    )

    assert result.is_error, result.content
    assert "head changed" in str(result.content)
    assert primary_repo_state(ctx.tool_state).checkout_sha is None
