"""A draft pull request on ``review.drafts: lite`` still meets policy.

The draft ``lite`` run replaces the agent with one capped call and stops there
without escalating to a full review, so no review diff is written. Policy is
evaluated on the complete changed-path list, pinned to the run's head and base,
before the capped call. A blocking rule reaches the evidence packet and fails
``mergecraft-approval``, as on the triage ``lite`` tier. When policy cannot be
evaluated the draft stops without the capped call, as an unavailable draft
``lite`` run does: inconclusive, never a clean result. A repository without a
policy file runs the draft ``lite`` review as before.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from tests.action.test_all_ignored_policy import HEAD_SHA, LOCK_RULE, MOVED_HEAD_SHA, _PullGitHub
from tests.support.policy_fixtures import commit_all, init_git_repo, rule, write_policy
from tests.support.tool_context import make_tool_context

from mergecraft.action import review_policy
from mergecraft.action.review_policy import _run_draft_lite
from mergecraft.action.review_state import (
    LiteAgentReview,
    MainResult,
    RunContext,
    SkipAgentReview,
)
from mergecraft.agents.lite import LiteOutcome, LiteStatus
from mergecraft.config.settings import RepoSettings
from mergecraft.evidence.run_packet import resolve_prepared_run_packet
from mergecraft.run_outcome import RunOutcome
from mergecraft.utils.status_checks import report_status_checks

ABSENT_BASE_SHA = "b" * 40


_LITE: dict[str, Any] = {
    "enabled": True,
    "provider": "cheapo",
    "model": "tiny-1",
    "tokenCap": 9000,
}


def _settings(lite: dict[str, Any] | None = None) -> RepoSettings:
    return RepoSettings.model_validate(
        {"review": {"drafts": "lite", "fastPath": {"lite": _LITE if lite is None else lite}}}
    )


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    rules: list[dict[str, Any]] | None,
    event_base: str | None = None,
    full_pages: bool = False,
    lite_status: LiteStatus = "reviewed",
    lite_settings: dict[str, Any] | None = None,
    live_head_sha: str | None = None,
) -> tuple[RunContext, _PullGitHub, list[dict[str, Any]]]:
    repo = init_git_repo(tmp_path / "repo")
    (repo / "poetry.lock").write_text("# base lock\n", encoding="utf-8")
    if rules is not None:
        write_policy(repo, rules=rules)
    base_sha = event_base or commit_all(repo, "base")
    github = _PullGitHub(
        ["poetry.lock"],
        head_sha=HEAD_SHA,
        base_sha=base_sha,
        full_pages=full_pages,
        live_head_sha=live_head_sha,
    )
    tmpdir = tmp_path / "run"
    tmpdir.mkdir()
    ctx = make_tool_context(tmpdir, trust_tier="trusted", github=github)
    from mergecraft.mcp.tool_state import primary_repo_state

    primary_repo_state(ctx.tool_state).dir = str(repo)
    ctx.tool_state.pr_number = 7
    ctx.authority_trust = "trusted"
    ctx.payload.status_checks = True

    calls: list[dict[str, Any]] = []

    async def lite(**kwargs: Any) -> LiteOutcome:
        calls.append(kwargs)
        return LiteOutcome(
            status=lite_status,
            reason="single-call review completed",
            tokens_used=100,
            usage_estimated=False,
            cap_hit=False,
            findings=[],
            summary="Nothing stands out.",
            prompt_version="lite-test-v1",
        )

    monkeypatch.setattr(review_policy, "run_lite_review", lite)
    settings = _settings(lite_settings)
    run = RunContext(
        settings=settings,
        tool_state=ctx.tool_state,
        tool_context=ctx,
        gh_event={
            "pull_request": {
                "number": 7,
                "draft": True,
                "base": {"sha": base_sha},
                "head": {"sha": HEAD_SHA},
            }
        },
        settings_snapshot_operator_owned=True,
        automatic_review="lite",
        automatic_review_reason="Draft pull request configured for a lite review.",
        draft_lite_settings=settings,
    )
    return run, github, calls


@pytest.fixture(autouse=True)
def _pull_request_event(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request_target")
    monkeypatch.delenv("GITHUB_BASE_REF", raising=False)


def _rule_ids(packet: Any) -> set[str]:
    return {str(getattr(row, "rule_id", "")) for row in packet.findings}


async def _approval_conclusions(run: RunContext, github: _PullGitHub) -> list[Any]:
    assert run.tool_context is not None
    packet = resolve_prepared_run_packet(run.tool_context, run_succeeded=True)
    assert packet is not None
    await report_status_checks(run.tool_context, run_succeeded=True, packet=packet)
    return [body.get("conclusion") for body in github.approval_checks()]


@pytest.mark.asyncio
async def test_no_policy_file_keeps_the_draft_lite_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, github, calls = _run(tmp_path, monkeypatch, rules=None)

    out = await _run_draft_lite(run)

    assert isinstance(out, LiteAgentReview), out
    assert len(calls) == 1
    assert await _approval_conclusions(run, github) == ["neutral"]


@pytest.mark.asyncio
async def test_a_rule_that_does_not_match_keeps_the_draft_lite_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, github, calls = _run(
        tmp_path, monkeypatch, rules=[rule("src.owner", scope={"path": "src/**"})]
    )

    out = await _run_draft_lite(run)

    assert isinstance(out, LiteAgentReview), out
    assert len(calls) == 1
    assert await _approval_conclusions(run, github) == ["neutral"]


@pytest.mark.asyncio
async def test_a_blocking_rule_on_a_draft_fails_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The draft still stops at the capped call, and the lockfile rule still fires."""
    run, github, calls = _run(
        tmp_path, monkeypatch, rules=[rule(LOCK_RULE, scope={"path": "**/*.lock"})]
    )

    out = await _run_draft_lite(run)

    assert isinstance(out, LiteAgentReview), out
    assert len(calls) == 1
    assert run.tool_context is not None
    packet = resolve_prepared_run_packet(run.tool_context, run_succeeded=True)
    assert packet is not None
    assert LOCK_RULE in _rule_ids(packet), packet.findings
    assert packet.decision is not None
    assert packet.decision.verdict == "failure", packet.decision
    assert await _approval_conclusions(run, github) == ["failure"]


def _assert_stopped_unevaluated(out: Any, calls: list[dict[str, Any]], run: RunContext) -> None:
    assert isinstance(out, SkipAgentReview), out
    assert "policy could not be evaluated" in out.reason
    assert calls == [], "the capped call is not spent on a draft whose policy is unknown"
    assert run.tool_state is not None
    assert run.tool_state.lite_review is None


@pytest.mark.asyncio
async def test_an_absent_base_commit_stops_the_draft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, _github, calls = _run(tmp_path, monkeypatch, rules=[], event_base=ABSENT_BASE_SHA)

    _assert_stopped_unevaluated(await _run_draft_lite(run), calls, run)


@pytest.mark.asyncio
async def test_a_policy_evaluation_error_stops_the_draft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, _github, calls = _run(tmp_path, monkeypatch, rules=[])

    def broken(*_args: Any, **_kwargs: Any) -> Any:
        msg = "policy evaluator failed"
        raise RuntimeError(msg)

    monkeypatch.setattr("mergecraft.policy.review._evaluate_change_set", broken)

    _assert_stopped_unevaluated(await _run_draft_lite(run), calls, run)


@pytest.mark.asyncio
@pytest.mark.parametrize("lite_status", ["downgraded", "failed"])
async def test_a_blocking_rule_fails_a_draft_whose_capped_call_was_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lite_status: LiteStatus
) -> None:
    """The draft stops inconclusive, and the policy row it recorded still fails both checks."""
    from mergecraft.action.review_publish import _publish_policy_skip

    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path / "runner-temp"))
    (tmp_path / "runner-temp").mkdir()
    run, github, calls = _run(
        tmp_path,
        monkeypatch,
        rules=[rule(LOCK_RULE, scope={"path": "**/*.lock"})],
        lite_status=lite_status,
    )

    out = await _run_draft_lite(run)

    assert isinstance(out, SkipAgentReview), out
    assert len(calls) == 1
    result = await _publish_policy_skip(run, out.reason)
    assert not result.success
    assert result.evidence_packet_path is not None
    conclusions = {
        body.get("name"): body.get("conclusion")
        for path, body in github.posts
        if path.endswith("/check-runs")
    }
    assert conclusions == {"mergecraft": "failure", "mergecraft-approval": "failure"}
    approval = next(
        body for body in github.approval_checks() if body.get("conclusion") == "failure"
    )
    assert LOCK_RULE in str(approval.get("output")), approval


async def _publish_stopped_draft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run: RunContext
) -> MainResult:
    from mergecraft.action.review_publish import _publish_policy_skip

    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path / "runner-temp"))
    (tmp_path / "runner-temp").mkdir()
    out = await _run_draft_lite(run)
    assert isinstance(out, SkipAgentReview), out
    return await _publish_policy_skip(run, out.reason)


def _check_conclusions(github: _PullGitHub) -> dict[Any, Any]:
    return {
        body.get("name"): body.get("conclusion")
        for path, body in github.posts
        if path.endswith("/check-runs")
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("lite", "live_head_sha"),
    [
        pytest.param({**_LITE, "enabled": False}, None, id="lite-disabled"),
        pytest.param({"enabled": True}, None, id="no-lite-model"),
    ],
)
async def test_a_blocking_rule_fails_a_draft_that_stops_before_the_capped_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lite: dict[str, Any] | None,
    live_head_sha: str | None,
) -> None:
    """Every early stop of a draft lite run still carries its policy verdict."""
    run, github, calls = _run(
        tmp_path,
        monkeypatch,
        rules=[rule(LOCK_RULE, scope={"path": "**/*.lock"})],
        lite_settings=lite,
        live_head_sha=live_head_sha,
    )

    result = await _publish_stopped_draft(tmp_path, monkeypatch, run)

    assert calls == []
    assert not result.success
    assert result.outcome is RunOutcome.failed
    assert result.evidence_packet_path is not None
    assert _check_conclusions(github) == {
        "mergecraft": "failure",
        "mergecraft-approval": "failure",
    }


@pytest.mark.asyncio
async def test_a_policy_block_on_a_stopped_draft_keeps_the_failed_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, _github, _calls = _run(
        tmp_path,
        monkeypatch,
        rules=[rule(LOCK_RULE, scope={"path": "**/*.lock"})],
        lite_status="downgraded",
    )

    result = await _publish_stopped_draft(tmp_path, monkeypatch, run)

    assert result.outcome is RunOutcome.failed


@pytest.mark.asyncio
async def test_a_failure_verdict_without_a_policy_block_keeps_the_previous_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a blocking policy row publishes a stopped draft's failing packet."""
    from mergecraft.action import review_publish

    run, github, _calls = _run(tmp_path, monkeypatch, rules=None, lite_status="downgraded")
    real = review_publish.resolve_prepared_run_packet

    def failing(*args: Any, **kwargs: Any) -> Any:
        packet = real(*args, **kwargs)
        assert packet is not None
        assert packet.decision is not None
        decision = packet.decision.model_copy(update={"verdict": "failure"})
        return packet.model_copy(update={"decision": decision})

    monkeypatch.setattr(review_publish, "resolve_prepared_run_packet", failing)

    result = await _publish_stopped_draft(tmp_path, monkeypatch, run)

    assert not result.success
    assert result.outcome is RunOutcome.failed
    assert result.evidence_packet_path is None
    assert result.error == "Could not record the review policy skip in the evidence packet."
    assert _check_conclusions(github) == {
        "mergecraft": "failure",
        "mergecraft-approval": "neutral",
    }


@pytest.mark.asyncio
async def test_a_moved_head_stops_the_draft_before_its_policy_can_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The listing is pinned to the event's head, so a moved head is doubt, not clean."""
    run, _github, calls = _run(
        tmp_path,
        monkeypatch,
        rules=[rule(LOCK_RULE, scope={"path": "**/*.lock"})],
        live_head_sha=MOVED_HEAD_SHA,
    )

    _assert_stopped_unevaluated(await _run_draft_lite(run), calls, run)
