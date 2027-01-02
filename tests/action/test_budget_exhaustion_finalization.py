"""A stopped Action reviewer can hand back a verdict without continuing its tool loop."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Literal

import pytest
from tests.support.publication import (
    RecordingReviewGitHub,
    publication_ctx,
    run_ctx_for,
    unified_diff,
)
from typer.testing import CliRunner

import mergecraft.main as main
from mergecraft.action import review_dispatch
from mergecraft.agents.shared import AgentResult
from mergecraft.cli.app import app
from mergecraft.config.settings import RepoInfo, RepoSettings, RunContextData
from mergecraft.evidence.coverage import gate_read_breakdown
from mergecraft.evidence.trajectory import record_tool_call
from mergecraft.review.pipeline import dispatch
from mergecraft.run_outcome import RunOutcome
from mergecraft.utils.run_bounds import BudgetTracker, resolve_run_bounds

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.agents.shared import AgentRunContext
    from mergecraft.types import AgentId

_DIFF = "".join(unified_diff(f"src/{i}.py", start=1, count=2) for i in range(5))
_CLEAN = json.dumps({"verdict": "approve", "summary": "No issues seen.", "findings": []})
_ROW = {"path": "src/0.py", "line": 1, "severity": "Minor", "body": "Missing retry limit."}


class _GitHub(RecordingReviewGitHub):
    def __init__(self) -> None:
        super().__init__()
        self.approvals: list[str] = []

    async def post(self, path: str, **kwargs: Any) -> dict[str, Any]:
        body = kwargs["json"]
        if path.endswith("/check-runs") and body["name"] == "mergecraft-approval":
            self.approvals.append(body["conclusion"])
        return {"id": 1}


def _read_lines(ctx: AgentRunContext, lines: int) -> None:
    for index in range((lines + 1) // 2):
        end = min(lines - 2 * index, 2)
        start = index * 6 + 1
        stop = start + 3 + end
        record_tool_call(
            ctx.tool_state,
            tool="shell",
            arguments={"command": f"sed -n '{start},{stop}p' {ctx.tmpdir}/diff.patch"},
            ok=True,
            output="".join(line + "\n" for line in _DIFF.split("\n")[start - 1 : stop]),
        )


class _Reviewer:
    name: AgentId = "claude"

    def __init__(self, lines: int, reply: str | Exception) -> None:
        self.lines = lines
        self.reply = reply
        self.runs = 0
        self.requests: list[tuple[list[str], int]] = []

    async def install(self, token: str | None = None) -> str:
        return "fake"

    async def run(self, ctx: AgentRunContext) -> AgentResult:
        self.runs += 1
        _read_lines(ctx, self.lines)
        assert ctx.budget_tracker is not None
        ctx.budget_tracker.record_cost(1.25)
        pytest.fail("the reviewer should have stopped at the cost ceiling")

    async def finalize_budget_locally(self, *, tools: list[str], max_output_tokens: int) -> str:
        self.requests.append((tools, max_output_tokens))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


class _Review:
    def __init__(
        self,
        tmp_path: Path,
        reviewer: _Reviewer,
        trust: Literal["trusted", "untrusted"] = "trusted",
    ) -> None:
        self.github = _GitHub()
        tools = publication_ctx(
            tmp_path, github=self.github, trust_tier=trust, diff_text=_DIFF, pr_approve_enabled=True
        )
        tools.payload.status_checks = True
        self.state = tools.tool_state
        self.calls_after_dispatch = 0
        # Discard publication_ctx's automatic full-diff read. Only the scripted reads count.
        self.state.tool_calls.clear()
        self.tracker = BudgetTracker(replace(resolve_run_bounds(env={}), cost_budget_usd=1.0))
        tools.budget_tracker = self.tracker
        agent_ctx = run_ctx_for(tools)
        agent_ctx.budget_tracker = self.tracker
        settings = RepoSettings()
        self.ctx = main.RunContext(
            trust_tier=trust,
            authority_trust=trust,
            settings=settings,
            tool_context=tools,
            tool_state=self.state,
            run_ctx=agent_ctx,
            tmpdir=tools.tmpdir,
            budget_tracker=self.tracker,
            agent=reviewer,
            agent_id="claude",
            payload={"event": {"trigger": "pull_request"}},
        )
        self.ctx.run_context = RunContextData(
            repo=RepoInfo(owner="acme", name="demo"), repoSettings=settings
        )

    async def finish(self) -> None:
        result = await main._dispatch_agent_with_deadline(self.ctx)
        self.calls_after_dispatch = len(self.state.tool_calls)
        await main._run_server_roster_reviewers_if_needed(self.ctx)
        outcome = await main._finalize(self.ctx, result)
        assert outcome.outcome is RunOutcome.inconclusive
        assert "cost budget exhausted" in (outcome.error or "")
        assert self.tracker.cost_used == 1.25
        assert self.tracker.tool_calls == 0
        assert self.github.approvals in (["neutral"], ["failure"])
        assert all(row["event"] != "APPROVE" for row in self.github.review_payloads)


async def test_cost_exhaustion_after_partial_read_runs_single_toolless_finalization(
    tmp_path: Path,
) -> None:
    reviewer = _Reviewer(4, _CLEAN)
    run = _Review(tmp_path, reviewer)
    await run.finish()
    assert len(reviewer.requests) == 1
    tools, cap = reviewer.requests[0]
    assert tools == []
    assert 0 < cap <= 4096
    assert run.calls_after_dispatch == 2
    assert run.state.terminal_submission is not None


@pytest.mark.parametrize("lines", [4, 9])
async def test_incomplete_coverage_after_finalization_never_approves(
    tmp_path: Path, lines: int
) -> None:
    run = _Review(tmp_path, _Reviewer(lines, _CLEAN))
    await run.finish()
    coverage = gate_read_breakdown(run.state)
    assert coverage is not None
    assert coverage.coverage_percent == lines * 10
    assert run.state.terminal_submission is not None
    assert [row["event"] for row in run.github.review_payloads] == ["COMMENT"]


async def test_complete_read_before_budget_hit_can_conclude_normally_with_honest_budget_note(
    tmp_path: Path,
) -> None:
    reply = json.dumps({"verdict": "request_changes", "summary": "One issue.", "findings": [_ROW]})
    run = _Review(tmp_path, _Reviewer(10, reply))
    await run.finish()
    assert run.state.terminal_submission is not None
    assert "Missing retry limit." in str(run.github.review_payloads)


@pytest.mark.parametrize(
    "reply", [TimeoutError(), "{", _CLEAN[:-1] + ', "read": true}', " " * 16385 + _CLEAN]
)
async def test_finalization_timeout_or_invalid_json_keeps_budget_exhaustion_outcome(
    tmp_path: Path, reply: str | Exception
) -> None:
    reviewer = _Reviewer(4, reply)
    run = _Review(tmp_path, reviewer)
    await run.finish()
    assert len(reviewer.requests) == 1
    assert run.state.terminal_submission is None
    (record,) = run.github.review_payloads
    assert record["event"] == "COMMENT"
    assert "cost budget exhausted" in record["body"]
    assert "No issues seen." not in record["body"]


async def test_budget_finalization_never_loops_into_fallback_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reviewer = _Reviewer(4, _CLEAN)
    run = _Review(tmp_path, reviewer)
    run.ctx.use_model_chain = True

    async def chain(*, run_once: Any, **kwargs: Any) -> tuple[str, AgentResult]:
        for slug in ("a", "b", "c"):
            result = await run_once(slug)
            if result.success:
                return slug, result
        pytest.fail("all three paid attempts ran")

    monkeypatch.setattr(dispatch, "run_with_model_chain", chain)
    monkeypatch.setattr(review_dispatch, "resolve_runtime_agent", lambda **kwargs: reviewer)
    monkeypatch.setattr(review_dispatch, "resolve_model", lambda slug, **kwargs: slug)
    await run.finish()
    assert reviewer.runs == 1
    assert len(reviewer.requests) == 1


@pytest.mark.parametrize("case", ["untrusted", "unread", "split", "invalidated"])
async def test_refused_run_has_no_extra_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    reviewer = _Reviewer(0 if case == "unread" else 4, _CLEAN)
    run = _Review(tmp_path, reviewer, "untrusted" if case == "untrusted" else "trusted")
    if case == "split":
        monkeypatch.setenv("MERGECRAFT_SPLIT_PART_RANGES", "1-5")
    if case == "invalidated":
        run.state.checkout_scope_invalidated = True
    await run.finish()
    assert not reviewer.requests
    assert run.state.terminal_submission is None


def test_dry_run_never_runs_budget_finalization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    diff = tmp_path / "input.diff"
    diff.write_text(_DIFF, encoding="utf-8")
    reviewer = _Reviewer(4, _CLEAN)
    monkeypatch.setattr(review_dispatch, "resolve_runtime_agent", lambda **kwargs: reviewer)
    monkeypatch.setattr("mergecraft.offline_review.run_offline_agent_review", reviewer.run)
    result = CliRunner().invoke(app, ["review", "--diff", str(diff), "--dry-run"])
    assert result.exit_code == 0, result.output
    assert reviewer.runs == 0
    assert not reviewer.requests


async def _stopped_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lines: int) -> _Review:
    from mergecraft.agents.claude import claude
    from mergecraft.mcp.verification import verify_agent_findings_tool

    run = _Review(tmp_path, _Reviewer(lines, _CLEAN))
    run.ctx.agent = claude
    tools = run.ctx.tool_context
    assert tools is not None
    run.state.static_checks_ran = True
    second = {**_ROW, "path": "src/4.py", "line": 2, "body": "Last changed line."}
    saved = await verify_agent_findings_tool(tools).execute({"findings": [_ROW, _ROW, second]})
    assert not saved.is_error
    assert len(run.state.agent_findings) == 2

    calls: list[str] = []

    def stop_cli(*, ctx: AgentRunContext, **kwargs: Any) -> AgentResult:
        calls.append("claude")
        _read_lines(ctx, lines)
        run.tracker.record_cost(1.25)
        pytest.fail("the budget charge did not stop the CLI")

    monkeypatch.setattr("mergecraft.agents.claude._install", _Reviewer(lines, _CLEAN).install)
    monkeypatch.setattr("mergecraft.agents.claude._run_claude_once", stop_cli)
    await run.finish()

    assert calls == ["claude"]
    return run


async def test_no_read_receipts_prevent_draft_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = await _stopped_claude(tmp_path, monkeypatch, 0)
    assert run.state.terminal_submission is None


@pytest.mark.parametrize("lines", [4, 9, 10])
async def test_claude_recovers_only_recorded_drafts_on_read_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lines: int
) -> None:
    run = await _stopped_claude(tmp_path, monkeypatch, lines)
    submission = run.state.terminal_submission
    assert submission is not None
    assert [row.body for row in submission.findings] == (
        ["Missing retry limit.", "Last changed line."] if lines == 10 else ["Missing retry limit."]
    )
    assert "Missing retry limit." in str(run.github.review_payloads)


@pytest.mark.parametrize(
    ("lines", "reply", "attempted", "submitted"),
    [(0, _CLEAN, "false", "false"), (4, "{", "true", "false"), (10, _CLEAN, "true", "true")],
)
async def test_budget_flags_reach_run_record_and_step_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lines: int,
    reply: str,
    attempted: str,
    submitted: str,
) -> None:
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    run = _Review(tmp_path, _Reviewer(lines, reply))
    await run.finish()
    for body in (summary.read_text(encoding="utf-8"), run.github.review_bodies[1]):
        assert f"budget_finalization_attempted={attempted}" in body
        assert f"budget_finalization_submitted={submitted}" in body


async def test_unread_citation_cannot_enter_the_record(tmp_path: Path) -> None:
    reply = json.dumps(
        {"verdict": "request_changes", "summary": "New", "findings": [{**_ROW, "path": "src/4.py"}]}
    )
    run = _Review(tmp_path, _Reviewer(4, reply))
    await run.finish()
    assert run.state.terminal_submission is None
    assert not run.state.agent_findings


async def test_stale_output_cannot_undo_verifier_decisions(tmp_path: Path) -> None:
    from mergecraft.mcp.verification import record_finding_verdict_tool, verify_agent_findings_tool

    original = {**_ROW, "severity": "Major"}
    dropped = {**original, "body": "The caller lacks a guard."}
    stale = [{**original, "fingerprint": "new-draft"}, {**dropped, "fingerprint": "old-draft"}]
    reply = json.dumps({"verdict": "request_changes", "summary": "Draft", "findings": stale})
    run = _Review(tmp_path, _Reviewer(4, reply))
    tools = run.ctx.tool_context
    assert tools is not None
    run.state.static_checks_ran = True
    drafted = await verify_agent_findings_tool(tools).execute({"findings": [original, dropped]})
    assert not drafted.is_error
    assert len(run.state.agent_findings) == 2
    errors: list[bool] = []
    for row in run.state.agent_findings:
        decision = "downgrade" if row["message"] == original["body"] else "drop"
        judged = await record_finding_verdict_tool(tools).execute(
            {
                "fingerprint": row["fingerprint"],
                "verdict": decision,
                "new_severity": "Minor",
                "reason": "The caller already checks this at src/0.py:2.",
            }
        )
        errors.append(judged.is_error)
    assert errors == [False, False]
    await run.finish()
    submission = run.state.terminal_submission
    assert submission is not None
    assert [(row.body, row.severity) for row in submission.findings] == [
        (original["body"], "Minor")
    ]
