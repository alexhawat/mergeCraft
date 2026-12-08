"""A skip gate publishes on the commit it judged, or not at all.

The audit's §G4 observation: the skip gates return before a checkout binds
``checkout_sha``, so ``report_status_checks`` falls back to the live pull-request
head. A conclusion decided for commit A could therefore land on a newer commit B
pushed meanwhile — and the same-head skip's ``failure`` did.

The event head is A; the live pull-request head moves to B.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from tests.support.publication import RecordingReviewGitHub, publication_ctx

from mergecraft.action import review_publish
from mergecraft.action.review_policy import _skip_without_review_diff
from mergecraft.action.review_state import RunContext, SkipAgentReview
from mergecraft.classify.triage import TriageDecision
from mergecraft.config.settings import RepoSettings
from mergecraft.evidence.run_packet import resolve_prepared_run_packet
from mergecraft.mcp.tool_state import primary_repo_state
from mergecraft.review_policy.same_head_review import (
    SAME_HEAD_RECOGNIZER,
    SUPERSEDED_HEAD_RECOGNIZER,
)
from mergecraft.utils.status_checks import report_status_checks

EVENT_HEAD = "a" * 40
LIVE_HEAD = "b" * 40


class Recording(RecordingReviewGitHub):
    """A GitHub client whose live head is B and which records posted checks."""

    def __init__(self) -> None:
        super().__init__()
        self.posts: list[tuple[str, Any]] = []

    async def get_pull(self, owner: str, repo: str, pull_number: int) -> dict[str, Any]:
        del owner, repo, pull_number
        return {"head": {"sha": LIVE_HEAD}}

    async def post(self, path: str, **kwargs: Any) -> Any:
        self.posts.append((path, kwargs.get("json")))
        return {}

    def check_runs(self) -> list[dict[str, Any]]:
        return [body for path, body in self.posts if path.endswith("/check-runs")]


class _Run:
    """Build the ``RunContext`` the skip gates receive, offline."""

    def __init__(self, tmp_path: Path, *, event: dict[str, Any]) -> None:
        self.recorder = Recording()
        self.ctx = publication_ctx(tmp_path, github=self.recorder, trust_tier="trusted")
        self.ctx.authority_trust = "trusted"
        self.ctx.payload.status_checks = True
        primary_repo_state(self.ctx.tool_state).checkout_sha = None
        self.run = RunContext(
            settings=RepoSettings(),
            tool_state=self.ctx.tool_state,
            tool_context=self.ctx,
            gh_event={"pull_request": {"number": 7, **event}},
        )

    def skip(self, *, label: str, tier: str = "skip", recognizer: str | None = None) -> None:
        self.ctx.tool_state.triage = TriageDecision(
            tier=tier,  # type: ignore[arg-type]
            recognizer=recognizer,
            reason=f"skip gate reproduction: {label}",
            relied_on_checks=("mergecraft",),
        )


SKIP_KINDS = [
    pytest.param("same-head", SAME_HEAD_RECOGNIZER, "skip", id="same-head"),
    pytest.param("superseded-head", SUPERSEDED_HEAD_RECOGNIZER, "skip", id="superseded-head"),
    pytest.param("ignore-paths", "ignorePaths", "skip", id="ignore-paths"),
    pytest.param("triage-skip", "documentationOnly", "skip", id="triage-skip"),
    pytest.param("triage-lite", None, "lite", id="triage-lite"),
]


@pytest.mark.xfail(reason="green after W5", strict=True)
@pytest.mark.parametrize(("label", "recognizer", "tier"), SKIP_KINDS)
@pytest.mark.asyncio
async def test_a_skip_gate_publishes_on_the_event_head(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    label: str,
    recognizer: str | None,
    tier: str,
) -> None:
    """Every posted check names the event head A, and none names the live head B."""
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    run = _Run(tmp_path, event={"head": {"sha": EVENT_HEAD}})
    run.skip(label=label, tier=tier, recognizer=recognizer)

    _skip_without_review_diff(run.run, SkipAgentReview(reason=f"skipped: {label}"))
    packet = resolve_prepared_run_packet(run.ctx, run_succeeded=True)
    assert packet is not None
    await report_status_checks(run.ctx, run_succeeded=True, packet=packet, conclusion="success")

    posted = run.recorder.check_runs()
    assert posted, f"{label}: the skip still publishes its checks"
    assert {row.get("head_sha") for row in posted} == {EVENT_HEAD}, posted
    assert packet.reviewed_head_sha == EVENT_HEAD


@pytest.mark.xfail(reason="green after W5", strict=True)
@pytest.mark.asyncio
async def test_skip_without_event_head_posts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A skip that cannot bind a revision posts no check at all."""
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    run = _Run(tmp_path, event={})
    run.skip(label="no head", recognizer="documentationOnly")

    _skip_without_review_diff(run.run, SkipAgentReview(reason="skipped: no head"))
    packet = resolve_prepared_run_packet(run.ctx, run_succeeded=True)
    assert packet is not None
    await report_status_checks(run.ctx, run_succeeded=True, packet=packet, conclusion="success")

    assert run.recorder.check_runs() == []


@pytest.mark.asyncio
async def test_policy_skip_still_binds_its_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pre-existing review-policy skip keeps binding the event head."""
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    run = _Run(tmp_path, event={"head": {"sha": EVENT_HEAD}})
    run.run.automatic_review = "skip"
    seen: dict[str, Any] = {}

    async def _report(context: Any, **kwargs: Any) -> None:
        del kwargs
        seen["head_sha"] = primary_repo_state(context.tool_state).checkout_sha

    monkeypatch.setattr(review_publish, "report_status_checks", _report)
    monkeypatch.setattr(review_publish, "emit_run_packet", lambda *a, **k: tmp_path / "packet.json")

    result = await review_publish._publish_policy_skip(run.run, "review policy skip")

    assert result.success is True
    assert seen["head_sha"] == EVENT_HEAD
