"""A failed Action run dismisses the APPROVE it already posted.

A failure after the publication stage (a timeout, an exception, or a publish
stage that produced no result) leaves the run without an accepted verdict;
GitHub must not keep an approval from it. The failure path reuses the finalize
path's dismissal helper.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from loguru import logger
from tests.support.publication import (
    RecordingReviewGitHub,
    finding,
    publication_ctx,
    run_ctx_for,
    submit_verdict,
)
from tests.support.run_main_harness import run_main_for_test

import mergecraft.main as main_mod
from mergecraft.action import review_publish as action_review_publish
from mergecraft.config.settings import RepoSettings
from mergecraft.mcp.review_publish import publish_pull_request_review

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.mcp.context import ToolContext


class _DismissalFailingGitHub(RecordingReviewGitHub):
    """Recording GitHub whose dismissal PUT fails."""

    async def put(self, path: str, **kwargs: Any) -> Any:
        self.dismissals.append((path, dict(kwargs)))
        msg = "simulated dismissal failure"
        raise RuntimeError(msg)


async def _noop(*_args: Any, **_kwargs: Any) -> None:
    return None


def _failure_run(ctx: ToolContext) -> main_mod.RunContext:
    return main_mod.RunContext(
        settings=RepoSettings(),
        tool_context=ctx,
        tool_state=ctx.tool_state,
        run_ctx=run_ctx_for(ctx),
        tmpdir=ctx.tmpdir,
    )


async def _approved_ctx(tmp_path: Path, github: RecordingReviewGitHub) -> ToolContext:
    ctx = publication_ctx(
        tmp_path,
        github=github,
        trust_tier="trusted",
        pr_approve_enabled=True,
    )
    await submit_verdict(ctx, "approve")
    published = await publish_pull_request_review(ctx)
    assert published["state"] == "APPROVE", "fixture: the run must have posted an APPROVE"
    return ctx


def _dismissal_payload(github: RecordingReviewGitHub) -> dict[str, Any]:
    assert len(github.dismissals) == 1, github.dismissals
    path, kwargs = github.dismissals[0]
    assert path == "/repos/acme/demo/pulls/7/reviews/1/dismissals"
    payload = kwargs["json"]
    assert isinstance(payload, dict)
    return payload


@pytest.mark.asyncio
async def test_timeout_after_approve_dismisses_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A timeout after the APPROVE reached GitHub withdraws that approval."""
    github = RecordingReviewGitHub()
    ctx = await _approved_ctx(tmp_path, github)
    monkeypatch.setattr(action_review_publish, "report_status_checks", _noop)
    monkeypatch.setattr(action_review_publish, "persist_learnings", _noop)

    result = await main_mod._action_failure_result(_failure_run(ctx), TimeoutError("timed out"))

    assert result.success is False
    assert _dismissal_payload(github)["event"] == "DISMISS"


@pytest.mark.asyncio
async def test_exception_after_approve_dismisses_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Any exception on the failure path withdraws the approval the run posted."""
    github = RecordingReviewGitHub()
    ctx = await _approved_ctx(tmp_path, github)
    monkeypatch.setattr(action_review_publish, "report_status_checks", _noop)
    monkeypatch.setattr(action_review_publish, "persist_learnings", _noop)

    result = await main_mod._action_failure_result(
        _failure_run(ctx), RuntimeError("engine blew up")
    )

    assert result.success is False
    payload = _dismissal_payload(github)
    assert payload["event"] == "DISMISS"
    assert "engine blew up" in str(payload["message"])


@pytest.mark.asyncio
async def test_comment_only_review_is_not_dismissed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A review published as COMMENT is never an approval to withdraw."""
    github = RecordingReviewGitHub()
    ctx = publication_ctx(
        tmp_path,
        github=github,
        trust_tier="trusted",
        pr_approve_enabled=True,
    )
    ctx.comment_only_review = True
    await submit_verdict(ctx, "approve")
    published = await publish_pull_request_review(ctx)
    assert published["state"] == "COMMENT", "fixture: review_event comment publishes as COMMENT"
    receipt = ctx.tool_state.review
    assert receipt is not None
    assert receipt.verdict == "approve"
    assert receipt.published_event == "COMMENT"
    monkeypatch.setattr(action_review_publish, "report_status_checks", _noop)
    monkeypatch.setattr(action_review_publish, "persist_learnings", _noop)

    result = await main_mod._action_failure_result(_failure_run(ctx), TimeoutError("timed out"))

    assert result.success is False
    assert github.dismissals == [], "a COMMENT review has no approval to dismiss"
    failed_dismissals = [
        call
        for call in ctx.tool_state.tool_calls
        if call.tool == "orchestrator.dismiss_approval" and call.ok is False
    ]
    assert failed_dismissals == [], "a skipped dismissal must not record a failure"


@pytest.mark.asyncio
async def test_failure_without_approve_dismisses_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Characterisation: a request_changes receipt has no approval to withdraw."""
    github = RecordingReviewGitHub()
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted")
    await submit_verdict(
        ctx,
        "request_changes",
        [{"path": "src/app.py", "line": 12, "severity": "Major", "body": "Unchecked index."}],
    )
    await publish_pull_request_review(ctx)
    monkeypatch.setattr(action_review_publish, "report_status_checks", _noop)
    monkeypatch.setattr(action_review_publish, "persist_learnings", _noop)

    result = await main_mod._action_failure_result(_failure_run(ctx), TimeoutError("timed out"))

    assert result.success is False
    assert github.dismissals == []


@pytest.mark.asyncio
async def test_dismissal_error_is_logged_not_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failing dismissal PUT is logged; the failure path still returns."""
    github = _DismissalFailingGitHub()
    ctx = await _approved_ctx(tmp_path, github)
    monkeypatch.setattr(action_review_publish, "report_status_checks", _noop)
    monkeypatch.setattr(action_review_publish, "persist_learnings", _noop)
    messages: list[str] = []
    handler_id = logger.add(lambda msg: messages.append(msg.record["message"]), level="WARNING")
    try:
        result = await main_mod._action_failure_result(_failure_run(ctx), TimeoutError("timed out"))
    finally:
        logger.remove(handler_id)

    assert result.success is False
    assert len(github.dismissals) == 1, "the PUT was attempted"
    assert any("could not dismiss" in message for message in messages), messages


class _NoPublishedResult:
    """Engine result whose publish stage produced no value."""

    output = None

    def published_or(self, missing: Any) -> Any:
        return missing


async def _run_main_with_no_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ctx: ToolContext,
) -> Any:
    """Drive ``main()`` with the run's publish stage producing no result."""

    async def _fake_engine_run(_engine: Any, driver: Any, **_kwargs: Any) -> Any:
        driver.tool_context = ctx
        return _NoPublishedResult()

    monkeypatch.setattr(main_mod.ReviewEngine, "run", _fake_engine_run)
    return await run_main_for_test(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        event_name="workflow_dispatch",
        event_payload={"action": "workflow_dispatch"},
        env={
            "INPUT_MODEL": "anthropic/claude-sonnet",
            "CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat-test-token",
        },
    )


@pytest.mark.xfail(reason="green after W6", strict=True)
@pytest.mark.asyncio
async def test_no_result_path_dismisses_an_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The no-result end withdraws the APPROVE this run posted."""
    github = RecordingReviewGitHub()
    ctx = await _approved_ctx(tmp_path, github)

    record = await _run_main_with_no_result(tmp_path, monkeypatch, ctx)

    assert record.result is not None
    assert record.result.error == "review engine returned no result"
    assert record.result.outcome is main_mod.RunOutcome.infra_error
    assert _dismissal_payload(github)["event"] == "DISMISS"


@pytest.mark.asyncio
async def test_no_result_without_approve_dismisses_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Characterisation: a no-result run holding no approval withdraws nothing."""
    github = RecordingReviewGitHub()
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted")
    await submit_verdict(ctx, "request_changes", [finding("Unchecked index.")])
    await publish_pull_request_review(ctx)

    record = await _run_main_with_no_result(tmp_path, monkeypatch, ctx)

    assert record.result is not None
    assert record.result.error == "review engine returned no result"
    assert github.dismissals == []
