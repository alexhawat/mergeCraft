"""A pull request the triage fast path takes away from the agent still meets policy.

``review.fastPath`` can skip the agent (a ``skip`` tier) or replace it with one capped
call (a ``lite`` tier) for, say, a lockfile-only pull request. Neither writes a review
diff, so policy has to be evaluated before the tier returns, on the complete
changed-path list pinned to the run's head and base, exactly as the all-ignored gate
does. A blocking rule then reaches the evidence packet and fails
``mergecraft-approval``. When policy cannot be evaluated there (an unpinned or
truncated listing, a base commit the checkout does not hold), the normal review runs.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from tests.action.test_all_ignored_policy import HEAD_SHA, LOCK_RULE, _PullGitHub
from tests.support.policy_fixtures import commit_all, init_git_repo, rule, write_policy
from tests.support.tool_context import make_tool_context

from mergecraft.action import review_policy
from mergecraft.action.review_policy import _skip_without_review_diff, _triage_gate
from mergecraft.action.review_state import LiteAgentReview, RunContext, SkipAgentReview
from mergecraft.agents.lite import LiteOutcome
from mergecraft.classify.triage import TriageInputs
from mergecraft.config.settings import RepoSettings
from mergecraft.evidence.run_packet import resolve_prepared_run_packet

ABSENT_BASE_SHA = "b" * 40
_LOCK_DIFF = (
    "diff --git a/poetry.lock b/poetry.lock\n--- a/poetry.lock\n+++ b/poetry.lock\n"
    "@@ -1 +1 @@\n-# base lock\n+# new lock\n"
)


def _settings(tier: str) -> RepoSettings:
    fast_path: dict[str, Any] = {"enabled": True, "skipLlm": ["generated"]}
    if tier == "lite":
        fast_path = {
            "enabled": True,
            "skipLlm": [],
            "lite": {"enabled": True, "provider": "cheapo", "model": "tiny-1", "tokenCap": 9000},
        }
    return RepoSettings.model_validate({"review": {"fastPath": fast_path}})


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    tier: str,
    rules: list[dict[str, Any]],
    event_base: str | None = None,
    full_pages: bool = False,
) -> tuple[RunContext, _PullGitHub]:
    repo = init_git_repo(tmp_path / "repo")
    (repo / "poetry.lock").write_text("# base lock\n", encoding="utf-8")
    write_policy(repo, rules=rules)
    base_sha = event_base or commit_all(repo, "base with policy")
    github = _PullGitHub(
        ["poetry.lock"], head_sha=HEAD_SHA, base_sha=base_sha, full_pages=full_pages
    )
    tmpdir = tmp_path / "run"
    tmpdir.mkdir()
    ctx = make_tool_context(tmpdir, trust_tier="trusted", github=github)
    from mergecraft.mcp.tool_state import primary_repo_state

    primary_repo_state(ctx.tool_state).dir = str(repo)
    ctx.tool_state.pr_number = 7
    ctx.authority_trust = "trusted"
    ctx.payload.status_checks = True

    async def inputs(*_args: Any, **_kwargs: Any) -> TriageInputs:
        return TriageInputs(diff_text=_LOCK_DIFF)

    async def lite(**_kwargs: Any) -> LiteOutcome:
        return LiteOutcome(
            status="reviewed",
            reason="single-call review completed",
            tokens_used=100,
            usage_estimated=False,
            cap_hit=False,
            findings=[],
            summary="Nothing stands out.",
            prompt_version="lite-test-v1",
        )

    monkeypatch.setattr(review_policy, "load_triage_inputs", inputs)
    monkeypatch.setattr(review_policy, "run_lite_review", lite)
    run = RunContext(
        settings=_settings(tier),
        tool_state=ctx.tool_state,
        tool_context=ctx,
        gh_event={
            "pull_request": {"number": 7, "base": {"sha": base_sha}, "head": {"sha": HEAD_SHA}}
        },
        settings_snapshot_operator_owned=True,
    )
    return run, github


@pytest.fixture(autouse=True)
def _pull_request_event(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request_target")
    monkeypatch.delenv("GITHUB_BASE_REF", raising=False)


def _rule_ids(packet: Any) -> set[str]:
    return {str(getattr(row, "rule_id", "")) for row in packet.findings}


@pytest.mark.asyncio
@pytest.mark.parametrize("tier", ["skip", "lite"])
async def test_blocking_policy_on_a_fast_path_tier_fails_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tier: str
) -> None:
    """The tier still takes the agent's place, and the lockfile rule still fires."""
    run, github = _run(
        tmp_path, monkeypatch, tier=tier, rules=[rule(LOCK_RULE, scope={"path": "**/*.lock"})]
    )

    out = await _triage_gate(run)

    assert isinstance(out, SkipAgentReview if tier == "skip" else LiteAgentReview), out
    _skip_without_review_diff(run, out)
    assert run.tool_context is not None
    packet = resolve_prepared_run_packet(run.tool_context, run_succeeded=True)
    assert packet is not None
    assert LOCK_RULE in _rule_ids(packet), packet.findings
    assert packet.decision is not None
    assert packet.decision.verdict == "failure", packet.decision
    from mergecraft.utils.status_checks import report_status_checks

    await report_status_checks(run.tool_context, run_succeeded=True, packet=packet)
    conclusions = [body.get("conclusion") for body in github.approval_checks()]
    assert conclusions == ["failure"], github.approval_checks()


@pytest.mark.asyncio
@pytest.mark.parametrize("tier", ["skip", "lite"])
async def test_no_matching_rule_keeps_the_tier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tier: str
) -> None:
    run, _github = _run(
        tmp_path, monkeypatch, tier=tier, rules=[rule("src.owner", scope={"path": "src/**"})]
    )

    out = await _triage_gate(run)

    assert isinstance(out, SkipAgentReview if tier == "skip" else LiteAgentReview), out
    assert run.tool_state is not None
    assert run.tool_state.triage is not None
    assert run.tool_state.triage.tier == tier


def _assert_full_review(run: RunContext) -> None:
    assert run.tool_state is not None
    assert run.tool_state.triage is not None
    assert run.tool_state.triage.tier == "full"
    assert run.tool_state.lite_review is None, "the lite call is not spent on a doubted run"


@pytest.mark.asyncio
@pytest.mark.parametrize("tier", ["skip", "lite"])
async def test_an_absent_base_commit_reviews(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tier: str
) -> None:
    run, _github = _run(
        tmp_path,
        monkeypatch,
        tier=tier,
        rules=[rule(LOCK_RULE, scope={"path": "**/*.lock"})],
        event_base=ABSENT_BASE_SHA,
    )

    assert await _triage_gate(run) is None
    _assert_full_review(run)


@pytest.mark.asyncio
@pytest.mark.parametrize("tier", ["skip", "lite"])
async def test_a_truncated_listing_reviews(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tier: str
) -> None:
    run, _github = _run(tmp_path, monkeypatch, tier=tier, rules=[], full_pages=True)

    assert await _triage_gate(run) is None
    _assert_full_review(run)


@pytest.mark.asyncio
@pytest.mark.parametrize("tier", ["skip", "lite"])
async def test_a_listing_without_a_pinned_base_reviews(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tier: str
) -> None:
    run, _github = _run(tmp_path, monkeypatch, tier=tier, rules=[])
    assert isinstance(run.gh_event, dict)
    del run.gh_event["pull_request"]["base"]

    assert await _triage_gate(run) is None
    _assert_full_review(run)


@pytest.mark.asyncio
@pytest.mark.parametrize("tier", ["skip", "lite"])
async def test_a_policy_evaluation_error_reviews(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tier: str
) -> None:
    run, _github = _run(tmp_path, monkeypatch, tier=tier, rules=[])

    def broken(*_args: Any, **_kwargs: Any) -> Any:
        msg = "policy evaluator failed"
        raise RuntimeError(msg)

    monkeypatch.setattr("mergecraft.policy.review._evaluate_change_set", broken)

    assert await _triage_gate(run) is None
    _assert_full_review(run)
