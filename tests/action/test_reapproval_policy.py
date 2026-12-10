"""A re-approval carries a prior pass over only when policy has nothing to say.

``review.fastPath.reapproval`` reuses a trusted pass on a new head and skips the
agent, so no review diff is written. Policy is evaluated on the pull request's
complete changed-path list, pinned to the run's head and base, before the prior
pass is reused. A policy row on that list, or any doubt (an unpinned or truncated
listing, a base commit the checkout does not hold, an evaluation error), means
no re-approval: the run goes on to the normal triage and review. A repository
without a policy file re-approves as before.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from tests.action.test_all_ignored_policy import HEAD_SHA, _PullGitHub
from tests.support.policy_fixtures import commit_all, init_git_repo, rule, write_policy
from tests.support.tool_context import make_tool_context

import mergecraft.reapproval as reapproval_mod
from mergecraft.action import review_policy
from mergecraft.action.review_policy import _triage_gate
from mergecraft.action.review_state import RunContext, SkipAgentReview
from mergecraft.classify.reapproval import (
    REAPPROVAL_RECOGNIZER,
    ReapprovalRecord,
    ReapprovalVerdict,
    ReviewStamp,
)
from mergecraft.classify.triage import TriageInputs
from mergecraft.config.settings import RepoSettings
from mergecraft.reapproval import ReapprovalOutcome

ABSENT_BASE_SHA = "b" * 40
CHANGELOG_RULE = "docs.changelog-owner"
_STAMP = ReviewStamp(pull_number=7, base_ref="main", policy_digest="d" * 64)


def _record() -> ReapprovalRecord:
    return ReapprovalRecord(
        prior_url="https://github.com/acme/demo/actions/runs/1",
        prior_check_id=101,
        prior_head_sha="e" * 40,
        head_sha=HEAD_SHA,
        prior_merge_base="1" * 40,
        merge_base="2" * 40,
        qualifying_paths=("CHANGELOG.md",),
        preserved_paths=("src/app.py",),
        inherited_paths=(),
    )


def _settings() -> RepoSettings:
    return RepoSettings.model_validate(
        {
            "review": {
                "fastPath": {
                    "enabled": True,
                    "reapproval": {"enabled": True, "trustedCheckApps": ["mergecraft-reviewer"]},
                }
            }
        }
    )


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    rules: list[dict[str, Any]] | None,
    event_base: str | None = None,
    full_pages: bool = False,
) -> RunContext:
    repo = init_git_repo(tmp_path / "repo")
    (repo / "CHANGELOG.md").write_text("# Changelog\n", encoding="utf-8")
    if rules is not None:
        write_policy(repo, rules=rules)
    base_sha = event_base or commit_all(repo, "base")
    github = _PullGitHub(
        ["CHANGELOG.md", "src/app.py"], head_sha=HEAD_SHA, base_sha=base_sha, full_pages=full_pages
    )
    tmpdir = tmp_path / "run"
    tmpdir.mkdir()
    ctx = make_tool_context(tmpdir, trust_tier="trusted", github=github)
    from mergecraft.mcp.tool_state import primary_repo_state

    primary_repo_state(ctx.tool_state).dir = str(repo)
    ctx.tool_state.pr_number = 7
    ctx.authority_trust = "trusted"

    record = _record()

    async def _evaluate(*_args: Any, **_kwargs: Any) -> ReapprovalOutcome:
        return ReapprovalOutcome(verdict=ReapprovalVerdict(record, record.reason()), stamp=_STAMP)

    async def _inputs(*_args: Any, **_kwargs: Any) -> TriageInputs:
        return TriageInputs(diff_text="", head_files={}, passed_checks=())

    monkeypatch.setattr(reapproval_mod, "evaluate_reapproval", _evaluate)
    monkeypatch.setattr(review_policy, "load_triage_inputs", _inputs)
    return RunContext(
        settings=_settings(),
        tool_state=ctx.tool_state,
        tool_context=ctx,
        gh_event={
            "pull_request": {"number": 7, "base": {"sha": base_sha}, "head": {"sha": HEAD_SHA}}
        },
        settings_snapshot_operator_owned=True,
    )


@pytest.fixture(autouse=True)
def _pull_request_event(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request_target")
    monkeypatch.delenv("GITHUB_BASE_REF", raising=False)
    monkeypatch.delenv("GITHUB_WORKFLOW_REF", raising=False)


def _assert_reapproved(run: RunContext, out: Any) -> None:
    assert isinstance(out, SkipAgentReview), out
    assert run.tool_state is not None
    assert run.tool_state.reapproval == _record()
    assert run.tool_state.triage is not None
    assert run.tool_state.triage.recognizer == REAPPROVAL_RECOGNIZER


def _assert_not_reapproved(run: RunContext, out: Any) -> None:
    assert out is None, out
    assert run.tool_state is not None
    assert run.tool_state.reapproval is None
    triage = run.tool_state.triage
    assert triage is not None
    assert triage.recognizer != REAPPROVAL_RECOGNIZER
    assert triage.tier == "full"
    # The stamp a later re-approval reads back is still recorded.
    assert run.tool_state.review_stamp == _STAMP


@pytest.mark.asyncio
async def test_no_policy_file_keeps_the_reapproval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(tmp_path, monkeypatch, rules=None)

    _assert_reapproved(run, await _triage_gate(run))


@pytest.mark.asyncio
async def test_a_rule_that_does_not_match_keeps_the_reapproval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(tmp_path, monkeypatch, rules=[rule("deps.lock", scope={"path": "**/*.lock"})])

    _assert_reapproved(run, await _triage_gate(run))


@pytest.mark.asyncio
@pytest.mark.xfail(reason="green after fix", strict=True)
async def test_a_policy_row_on_the_changed_paths_reviews(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(tmp_path, monkeypatch, rules=[rule(CHANGELOG_RULE, scope={"path": "CHANGELOG.md"})])

    _assert_not_reapproved(run, await _triage_gate(run))


@pytest.mark.asyncio
@pytest.mark.xfail(reason="green after fix", strict=True)
async def test_an_absent_base_commit_reviews(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(tmp_path, monkeypatch, rules=[], event_base=ABSENT_BASE_SHA)

    _assert_not_reapproved(run, await _triage_gate(run))


@pytest.mark.asyncio
@pytest.mark.xfail(reason="green after fix", strict=True)
async def test_a_truncated_listing_reviews(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run = _run(tmp_path, monkeypatch, rules=[], full_pages=True)

    _assert_not_reapproved(run, await _triage_gate(run))


@pytest.mark.asyncio
@pytest.mark.xfail(reason="green after fix", strict=True)
async def test_a_listing_without_a_pinned_base_reviews(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(tmp_path, monkeypatch, rules=[])
    assert isinstance(run.gh_event, dict)
    del run.gh_event["pull_request"]["base"]

    _assert_not_reapproved(run, await _triage_gate(run))


@pytest.mark.asyncio
@pytest.mark.xfail(reason="green after fix", strict=True)
async def test_a_policy_evaluation_error_reviews(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(tmp_path, monkeypatch, rules=[])

    def broken(*_args: Any, **_kwargs: Any) -> Any:
        msg = "policy evaluator failed"
        raise RuntimeError(msg)

    monkeypatch.setattr("mergecraft.policy.review._evaluate_change_set", broken)

    _assert_not_reapproved(run, await _triage_gate(run))


@pytest.mark.asyncio
@pytest.mark.xfail(reason="green after fix", strict=True)
async def test_a_declined_reapproval_leaves_no_policy_rows_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The normal review evaluates policy on its own diff; nothing is pre-seeded."""
    run = _run(tmp_path, monkeypatch, rules=[rule(CHANGELOG_RULE, scope={"path": "CHANGELOG.md"})])

    _assert_not_reapproved(run, await _triage_gate(run))
    assert run.tool_state is not None
    assert run.tool_state.policy_evaluation is None
