"""What a failed attempt's secondary reviewers produced belongs to that attempt.

The reproduction this file carries: attempt one dispatches a secondary reviewer,
which records a finding, and then fails. The fallback attempt reports nothing of
its own, yet the published review carries attempt one's secondary finding, and a
required reviewer that ran only in the failed attempt counts as having run.

The contract: the secondary-reviewer runs, their errors and the dispatched lens
ids are reset when a chain attempt starts. A failed attempt's finding is not
published and satisfies no required-reviewer rule. What the failed attempt spent
is still counted.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from tests.support.publication import (
    RecordingReviewGitHub,
    finding,
    publication_ctx,
    submit_verdict,
)

from mergecraft.agents.resolution.chain import prepare_chain_attempt
from mergecraft.mcp.tool_state import (
    init_tool_state,
    record_reviewer_dispatch_error,
    record_reviewer_dispatch_run,
)

if TYPE_CHECKING:
    from pathlib import Path

FAILED_ATTEMPT_MARKER = "SECONDARY-FINDING-FROM-FAILED-ATTEMPT"


@pytest.mark.xfail(reason="green after W3", strict=True)
async def test_failed_attempt_secondary_finding_is_not_published(tmp_path: Path) -> None:
    from mergecraft.mcp.review import publish_pull_request_review

    github = RecordingReviewGitHub()
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted")
    state = ctx.tool_state
    prepare_chain_attempt(state, 0)
    state.selected_mode = "Review"
    record_reviewer_dispatch_run(
        state,
        agent_id="reviewer2",
        findings=[
            {
                "fingerprint": "ab" * 12,
                "path": "src/app.py",
                "line": 30,
                "severity": "Critical",
                "body": FAILED_ATTEMPT_MARKER,
            }
        ],
        model_slug="vendor/model-a",
    )

    prepare_chain_attempt(state, 1)
    state.selected_mode = "Review"
    await submit_verdict(ctx, "request_changes", [finding("attempt two's own finding", line=12)])
    await publish_pull_request_review(ctx)

    submission = state.terminal_submission
    assert submission is not None
    assert all(FAILED_ATTEMPT_MARKER not in str(item) for item in submission.findings)
    payload = github.review_payloads[-1]
    assert FAILED_ATTEMPT_MARKER not in payload["body"]
    assert all(FAILED_ATTEMPT_MARKER not in c["body"] for c in payload.get("comments") or [])


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_required_reviewer_that_ran_only_in_a_failed_attempt_has_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.cli.support_agent_roster import two_reviewer_config, write_config

    from mergecraft.agents.registry import load_registry
    from mergecraft.config.settings import load_repo_settings
    from mergecraft.review.roster_execution import roster_dispatch_gaps

    write_config(tmp_path, two_reviewer_config())
    monkeypatch.chdir(tmp_path)
    registry = load_registry(settings=load_repo_settings(root=tmp_path), repo_root=tmp_path)
    state = init_tool_state(owner="local", name="demo", dir=str(tmp_path))
    prepare_chain_attempt(state, 0)
    record_reviewer_dispatch_run(state, agent_id="reviewer2", findings=[], model_slug="m")
    assert "reviewer2" not in roster_dispatch_gaps(registry, state)

    prepare_chain_attempt(state, 1)

    assert "reviewer2" in roster_dispatch_gaps(registry, state)


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_failed_attempt_dispatch_error_and_lens_ids_do_not_carry_over(tmp_path: Path) -> None:
    state = init_tool_state(owner="local", name="demo", dir=str(tmp_path))
    prepare_chain_attempt(state, 0)
    record_reviewer_dispatch_error(state, agent_id="reviewer3", reason="provider refused")
    state.dispatched_lens_ids = ("security",)

    prepare_chain_attempt(state, 1)

    assert state.reviewer_dispatch_runs == []
    assert state.reviewer_dispatch_errors == {}
    assert state.dispatched_lens_ids == ()


def test_failed_attempt_secondary_spend_is_still_counted(tmp_path: Path) -> None:
    """Characterisation: usage charged during the failed attempt survives the reset."""
    from mergecraft.agents.shared import AgentUsage
    from mergecraft.review.usage_charging import charge_reviewer_usage

    state = init_tool_state(owner="local", name="demo", dir=str(tmp_path))
    prepare_chain_attempt(state, 0)
    priced = charge_reviewer_usage(
        tool_state=state,
        budget_tracker=None,
        usage=AgentUsage(agent="opencode", input_tokens=1200, output_tokens=300, cost_usd=0.25),
        model="vendor/model-a",
    )
    record_reviewer_dispatch_run(state, agent_id="reviewer2", findings=[], model_slug="m")

    prepare_chain_attempt(state, 1)

    assert state.usage_entries == [priced]
    assert sum(entry.cost_usd or 0.0 for entry in state.usage_entries) == pytest.approx(0.25)
