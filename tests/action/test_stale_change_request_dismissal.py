"""A passing mergeCraft approval withdraws its own earlier change requests.

The withdrawal is strictly scoped: only a review with state
``CHANGES_REQUESTED``, the mergeCraft marker, the same author login as the
review this run published, and an id other than this run's own is dismissed.
A human review, another account's marked review, an approval or comment, and a
run that did not pass are untouched. A refused dismissal never changes the
run's outcome or checks; the trajectory records it.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from tests.support.finalize_harness import run_finalize
from tests.support.publication import (
    HEAD_SHA,
    RecordingReviewGitHub,
    finding,
    publication_ctx,
    submit_verdict,
)

from mergecraft.action import review_finalize
from mergecraft.run_outcome import RunOutcome

if TYPE_CHECKING:
    from mergecraft.mcp.context import ToolContext

_REVIEWER_LOGIN = "mergecraft-app[bot]"
_MARKER = "*via mergecraft*"


class _StaleReviewGitHub(RecordingReviewGitHub):
    """Recording GitHub that also serves review history and can fail dismissals."""

    def __init__(
        self,
        *,
        reviews: list[dict[str, Any]] | None = None,
        reviews_error: Exception | None = None,
        put_error: Exception | None = None,
        created_review_id: int = 1,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.reviews = list(reviews or [])
        self.reviews_error = reviews_error
        self.put_error = put_error
        self.created_review_id = created_review_id

    async def create_review(
        self, owner: str, repo: str, pull_number: int, **payload: Any
    ) -> dict[str, Any]:
        result = await super().create_review(owner, repo, pull_number, **payload)
        result["id"] = self.created_review_id
        result["node_id"] = f"n{self.created_review_id}"
        return result

    async def list_reviews(
        self, owner: str, repo: str, pull_number: int, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del owner, repo, pull_number, kwargs
        if self.reviews_error is not None:
            raise self.reviews_error
        return list(self.reviews)

    async def put(self, path: str, **kwargs: Any) -> Any:
        self.dismissals.append((path, dict(kwargs)))
        if self.put_error is not None:
            raise self.put_error
        return {"state": "DISMISSED"}


@pytest.fixture(autouse=True)
def _publisher_login(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MERGECRAFT_REVIEWER_BOT_LOGIN", _REVIEWER_LOGIN)
    monkeypatch.delenv("GITHUB_APP_ID", raising=False)
    monkeypatch.delenv("GITHUB_APP_PRIVATE_KEY", raising=False)


def _review(
    review_id: int,
    *,
    state: str = "CHANGES_REQUESTED",
    login: str = _REVIEWER_LOGIN,
    body: str = f"Earlier change request.\n{_MARKER}",
    commit_id: str = "0" * 40,
) -> dict[str, Any]:
    return {
        "id": review_id,
        "node_id": f"PRR_{review_id}",
        "state": state,
        "body": body,
        "user": {"login": login, "type": "Bot"},
        "commit_id": commit_id,
    }


def _approving_ctx(tmp_path: Path, github: RecordingReviewGitHub) -> ToolContext:
    return publication_ctx(
        tmp_path,
        github=github,
        trust_tier="trusted",
        pr_approve_enabled=True,
    )


def _http_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("PUT", "https://api.github.com/repos/acme/demo/pulls/7/reviews/41")
    response = httpx.Response(status, request=request, json={"message": "refused"})
    return httpx.HTTPStatusError(str(status), request=request, response=response)


def _dismissal_calls(ctx: ToolContext) -> list[Any]:
    return [
        call
        for call in ctx.tool_state.tool_calls
        if call.tool == "orchestrator.dismiss_change_request"
    ]


@pytest.mark.asyncio
async def test_a_passing_run_dismisses_its_own_earlier_change_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = _StaleReviewGitHub(reviews=[_review(41)])
    ctx = _approving_ctx(tmp_path, github)
    await submit_verdict(ctx, "approve", [])

    record = await run_finalize(ctx, monkeypatch=monkeypatch, real_publish=True)

    assert record.outcome is RunOutcome.passed
    assert len(github.dismissals) == 1, github.dismissals
    path, kwargs = github.dismissals[0]
    assert path == "/repos/acme/demo/pulls/7/reviews/41/dismissals"
    payload = kwargs["json"]
    assert payload["event"] == "DISMISS"
    assert payload["message"] == (
        f"mergeCraft: a later run on {HEAD_SHA[:7]} passed; this change request is withdrawn."
    )


@pytest.mark.asyncio
async def test_a_dismissed_approval_row_reaches_the_emitted_packet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.mcp.review import publish_pull_request_review

    github = _StaleReviewGitHub(reviews=[])
    ctx = _approving_ctx(tmp_path, github)
    await submit_verdict(ctx, "approve", [])
    published = await publish_pull_request_review(ctx)
    assert published["state"] == "APPROVE"
    monkeypatch.setattr(
        review_finalize, "_coverage_gate_reason", lambda *_a: "changed-line coverage incomplete"
    )

    record = await run_finalize(ctx, monkeypatch=monkeypatch, real_publish=True, real_emission=True)

    assert record.outcome is not RunOutcome.passed
    assert len(github.dismissals) == 1
    assert record.result.evidence_packet_path is not None
    raw_packet = await asyncio.to_thread(
        Path(record.result.evidence_packet_path).read_text, encoding="utf-8"
    )
    packet = json.loads(raw_packet)
    rows = [
        row
        for row in (packet.get("trajectory") or {}).get("tool_calls", [])
        if row.get("tool") == "orchestrator.dismiss_approval"
    ]
    assert len(rows) == 1, packet.get("trajectory")


@pytest.mark.asyncio
async def test_a_publish_failure_dismissal_row_reaches_the_emitted_packet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.support.publication import run_ctx_for

    import mergecraft.main as main_mod
    from mergecraft.config.settings import RepoSettings
    from mergecraft.mcp.review import publish_pull_request_review

    github = _StaleReviewGitHub(reviews=[])
    ctx = _approving_ctx(tmp_path, github)
    await submit_verdict(ctx, "approve", [])
    published = await publish_pull_request_review(ctx)
    assert published["state"] == "APPROVE"

    async def _noop(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(main_mod, "_publish", _noop)
    monkeypatch.setattr(main_mod, "_scan_sinks_after_run", lambda *_a, **_k: None)
    run = main_mod.RunContext(
        settings=RepoSettings(),
        tool_context=ctx,
        tool_state=ctx.tool_state,
        run_ctx=run_ctx_for(ctx),
        tmpdir=ctx.tmpdir,
    )
    run.publish_started = True

    result = await main_mod._action_failure_result(run, RuntimeError("engine blew up"))

    assert result.outcome is not RunOutcome.passed
    assert len(github.dismissals) == 1
    assert result.evidence_packet_path is not None
    raw_packet = await asyncio.to_thread(
        Path(result.evidence_packet_path).read_text, encoding="utf-8"
    )
    packet = json.loads(raw_packet)
    rows = [
        row
        for row in (packet.get("trajectory") or {}).get("tool_calls", [])
        if row.get("tool") == "orchestrator.dismiss_approval"
    ]
    assert len(rows) == 1, packet.get("trajectory")


@pytest.mark.asyncio
async def test_a_human_change_request_is_never_dismissed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = _StaleReviewGitHub(
        reviews=[_review(41, login="human-reviewer", body="Please change this.")]
    )
    ctx = _approving_ctx(tmp_path, github)
    await submit_verdict(ctx, "approve", [])

    record = await run_finalize(ctx, monkeypatch=monkeypatch, real_publish=True)

    assert record.outcome is RunOutcome.passed
    assert github.dismissals == []


@pytest.mark.asyncio
async def test_a_marked_review_from_another_account_is_never_dismissed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = _StaleReviewGitHub(reviews=[_review(41, login="other-mergecraft[bot]")])
    ctx = _approving_ctx(tmp_path, github)
    # Both accounts are expected publishers for this run, so the review survives
    # the listing filter and the dismissal rule must check the login itself.
    ctx.publisher_logins = frozenset({_REVIEWER_LOGIN, "other-mergecraft[bot]"})
    await submit_verdict(ctx, "approve", [])

    record = await run_finalize(ctx, monkeypatch=monkeypatch, real_publish=True)

    assert record.outcome is RunOutcome.passed
    assert github.dismissals == []


@pytest.mark.asyncio
async def test_this_runs_own_review_is_never_dismissed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = _StaleReviewGitHub(reviews=[_review(1)], created_review_id=1)
    ctx = _approving_ctx(tmp_path, github)
    await submit_verdict(ctx, "approve", [])

    record = await run_finalize(ctx, monkeypatch=monkeypatch, real_publish=True)

    assert record.outcome is RunOutcome.passed
    assert github.dismissals == []


@pytest.mark.parametrize("state", ["APPROVED", "COMMENTED"])
@pytest.mark.asyncio
async def test_an_approved_or_commented_review_is_never_dismissed(
    state: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = _StaleReviewGitHub(reviews=[_review(41, state=state)])
    ctx = _approving_ctx(tmp_path, github)
    await submit_verdict(ctx, "approve", [])

    record = await run_finalize(ctx, monkeypatch=monkeypatch, real_publish=True)

    assert record.outcome is RunOutcome.passed
    assert github.dismissals == []


@pytest.mark.asyncio
async def test_a_run_that_did_not_pass_dismisses_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = _StaleReviewGitHub(reviews=[_review(41)])
    ctx = _approving_ctx(tmp_path, github)
    await submit_verdict(ctx, "approve", [])
    monkeypatch.setattr(
        review_finalize, "_coverage_gate_reason", lambda *_a: "changed-line coverage incomplete"
    )

    record = await run_finalize(ctx, monkeypatch=monkeypatch, real_publish=True)

    assert record.outcome is not RunOutcome.passed
    assert github.dismissals == []


@pytest.mark.asyncio
async def test_a_passing_run_without_approval_success_dismisses_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = _StaleReviewGitHub(reviews=[_review(41)])
    ctx = _approving_ctx(tmp_path, github)
    await submit_verdict(
        ctx,
        "request_changes",
        [finding("Unchecked index.")],
    )

    record = await run_finalize(ctx, monkeypatch=monkeypatch, real_publish=True)

    assert record.outcome is RunOutcome.passed
    assert github.dismissals == []


@pytest.mark.asyncio
async def test_a_listing_failure_dismisses_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = _StaleReviewGitHub(
        reviews=[_review(41)],
        reviews_error=httpx.ReadTimeout("review listing unavailable"),
    )
    ctx = _approving_ctx(tmp_path, github)
    await submit_verdict(ctx, "approve", [])

    record = await run_finalize(ctx, monkeypatch=monkeypatch, real_publish=True)

    assert record.outcome is RunOutcome.passed
    assert github.dismissals == []


@pytest.mark.parametrize("status", [403, 422])
@pytest.mark.asyncio
async def test_a_refused_dismissal_leaves_the_passing_run_unchanged_and_is_recorded(
    status: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = _StaleReviewGitHub(reviews=[_review(41)], put_error=_http_error(status))
    ctx = _approving_ctx(tmp_path, github)
    await submit_verdict(ctx, "approve", [])

    record = await run_finalize(ctx, monkeypatch=monkeypatch, real_publish=True, real_emission=True)

    assert record.outcome is RunOutcome.passed
    assert record.publish_calls[-1]["conclusion"] == "success"
    assert len(github.dismissals) == 1
    calls = _dismissal_calls(ctx)
    assert len(calls) == 1, ctx.tool_state.tool_calls
    assert calls[0].ok is False
    assert str(status) in (calls[0].error or "")
    assert record.result.evidence_packet_path is not None
    raw_packet = await asyncio.to_thread(
        Path(record.result.evidence_packet_path).read_text, encoding="utf-8"
    )
    packet = json.loads(raw_packet)
    rows = [
        row
        for row in (packet.get("trajectory") or {}).get("tool_calls", [])
        if row.get("tool") == "orchestrator.dismiss_change_request"
    ]
    assert len(rows) == 1, packet.get("trajectory")
    assert rows[0]["ok"] is False
    assert str(status) in (rows[0].get("error") or "")
