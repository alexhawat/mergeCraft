"""One source of the approval ``success`` conclusion.

``mergecraft.agents.gates.decide_approval`` is the only function that returns an
approval ``success``. The gate, the re-approval carry-over and the merge-group
job all post its verdict unchanged; when it refuses, each path posts ``neutral``.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from tests.support.publication import (
    HEAD_SHA,
    RecordingReviewGitHub,
    submit_verdict,
)

from mergecraft.agents import gates
from mergecraft.classify.reapproval import REAPPROVAL_RECOGNIZER, ReapprovalRecord
from mergecraft.classify.triage import TriageDecision
from mergecraft.evidence.packet import Decision
from mergecraft.evidence.run_packet import build_run_packet
from mergecraft.mcp.context import PayloadEvent, RepoIdentity, ResolvedPayload, ToolContext
from mergecraft.mcp.tool_state import init_tool_state, primary_repo_state
from mergecraft.modes import compute_modes
from mergecraft.utils.status_checks import APPROVAL_CHECK, report_status_checks

if TYPE_CHECKING:
    from pathlib import Path


class _CheckRecordingGitHub(RecordingReviewGitHub):
    """Records check-run post bodies alongside review posts."""

    def __init__(self) -> None:
        super().__init__()
        self.check_runs: list[dict[str, Any]] = []

    async def post(self, path: str, **kwargs: Any) -> Any:
        body = kwargs.get("json")
        if path.endswith("/check-runs") and isinstance(body, dict):
            self.check_runs.append(dict(body))
        return {}

    async def get_pull(self, owner: str, repo: str, pull_number: int) -> dict[str, Any]:
        del owner, repo, pull_number
        return {"head": {"sha": HEAD_SHA}}


def _check_ctx(tmp_path: Path, github: _CheckRecordingGitHub) -> ToolContext:
    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    primary = primary_repo_state(state)
    primary.checkout_sha = HEAD_SHA
    primary.issue_number = 7
    state.pr_number = 7
    state.selected_mode = "Review"
    return ToolContext(
        agent_id="claude",
        repo=RepoIdentity(owner="acme", name="demo"),
        payload=ResolvedPayload(
            event=PayloadEvent(trigger="pull_request", issue_number=7, is_pr=True),
            status_checks=True,
            shell="restricted",
        ),
        github=github,
        github_installation_token="",
        git_token="",
        api_token="",
        modes=compute_modes("claude"),
        tool_state=state,
        mcp_server_url="",
        tmpdir=str(tmp_path),
        trust_tier="trusted",
        authority_trust="trusted",
        resolved_model="claude-sonnet-4-5",
    )


def _approval_checks(github: _CheckRecordingGitHub) -> list[dict[str, Any]]:
    return [body for body in github.check_runs if body.get("name") == APPROVAL_CHECK]


def _refusing_decision(*_args: Any, **_kwargs: Any) -> Decision:
    return Decision(verdict="neutral", reason="patched refusal", decided_by="test")


def _record() -> ReapprovalRecord:
    return ReapprovalRecord(
        prior_url="https://github.com/acme/demo/actions/runs/1",
        prior_check_id=11,
        prior_head_sha="a" * 40,
        head_sha=HEAD_SHA,
        prior_merge_base="1" * 40,
        merge_base="2" * 40,
        qualifying_paths=("CHANGELOG.md",),
        preserved_paths=("src/app.py",),
        inherited_paths=("src/other.py",),
    )


def _approved_ctx(tmp_path: Path, github: _CheckRecordingGitHub) -> ToolContext:
    from mergecraft.evidence.trajectory import record_tool_call

    ctx = _check_ctx(tmp_path, github)
    primary = primary_repo_state(ctx.tool_state)
    diff_path = tmp_path / "diff.patch"
    diff_path.write_text(
        "diff --git a/src/app.py b/src/app.py\n--- a/src/app.py\n+++ b/src/app.py\n"
        "@@ -1,2 +1,3 @@\n keep\n+added\n keep\n",
        encoding="utf-8",
    )
    primary.diff_path = str(diff_path)
    text = diff_path.read_text(encoding="utf-8")
    ctx.tool_state.coverage.delivered_diffs[str(diff_path)] = text
    record_tool_call(ctx.tool_state, tool="shell", arguments={"command": "cat src/app.py"}, ok=True)
    record_tool_call(
        ctx.tool_state,
        tool="shell",
        arguments={"command": f"cat {diff_path}"},
        ok=True,
        output=text,
    )
    ctx.tool_state.analyzer_run = None
    return ctx


def _carry_over_ctx(tmp_path: Path, github: _CheckRecordingGitHub) -> ToolContext:
    ctx = _check_ctx(tmp_path, github)
    ctx.tool_state.reapproval = _record()
    ctx.tool_state.triage = TriageDecision(
        tier="skip", recognizer=REAPPROVAL_RECOGNIZER, reason="x"
    )
    return ctx


@pytest.mark.asyncio
async def test_gate_path_posts_neutral_when_decide_approval_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = _CheckRecordingGitHub()
    ctx = _approved_ctx(tmp_path, github)
    await submit_verdict(ctx, "approve")
    monkeypatch.setattr(gates, "decide_approval", _refusing_decision)

    packet = build_run_packet(ctx, change_id="acme/demo#7", run_succeeded=True)
    await report_status_checks(ctx, run_succeeded=True, packet=packet)

    assert packet.decision is not None
    assert packet.decision.verdict == "neutral"
    checks = _approval_checks(github)
    assert checks
    assert checks[-1]["conclusion"] == "neutral"


@pytest.mark.asyncio
async def test_carry_over_posts_neutral_when_decide_approval_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = _CheckRecordingGitHub()
    ctx = _carry_over_ctx(tmp_path, github)
    monkeypatch.setattr(gates, "decide_approval", _refusing_decision)

    packet = build_run_packet(ctx, change_id="acme/demo#7", run_succeeded=True)
    await report_status_checks(ctx, run_succeeded=True, packet=packet)

    assert packet.decision is not None
    assert packet.decision.verdict == "neutral"
    checks = _approval_checks(github)
    assert checks
    assert checks[-1]["conclusion"] == "neutral"


@pytest.mark.asyncio
async def test_gate_path_posts_success_for_a_real_approve(tmp_path: Path) -> None:
    github = _CheckRecordingGitHub()
    ctx = _approved_ctx(tmp_path, github)
    await submit_verdict(ctx, "approve")

    packet = build_run_packet(ctx, change_id="acme/demo#7", run_succeeded=True)
    await report_status_checks(ctx, run_succeeded=True, packet=packet)

    assert packet.decision is not None
    assert packet.decision.verdict == "success"
    checks = _approval_checks(github)
    assert checks[-1]["conclusion"] == "success"


@pytest.mark.asyncio
async def test_carry_over_posts_success_when_conditions_hold(tmp_path: Path) -> None:
    github = _CheckRecordingGitHub()
    ctx = _carry_over_ctx(tmp_path, github)

    packet = build_run_packet(ctx, change_id="acme/demo#7", run_succeeded=True)
    await report_status_checks(ctx, run_succeeded=True, packet=packet)

    assert packet.decision is not None
    assert packet.decision.verdict == "success"
    checks = _approval_checks(github)
    assert checks[-1]["conclusion"] == "success"


class _MergeGroupScm:
    def __init__(self) -> None:
        self.checks: list[dict[str, Any]] = []

    async def post(self, path: str, **kwargs: Any) -> Any:
        body = kwargs.get("json")
        assert path == "/repos/acme/demo/check-runs"
        assert isinstance(body, dict)
        self.checks.append(dict(body))
        return {}

    async def aclose(self) -> None:
        return None


async def _run_merge_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[list[dict[str, Any]], Any]:
    import mergecraft.main as main_mod
    import mergecraft.merge_queue as merge_queue_mod

    scm = _MergeGroupScm()
    group = SimpleNamespace(
        owner="acme",
        repo="demo",
        layer=SimpleNamespace(head="b" * 40),
    )

    monkeypatch.setenv("INPUT_STATUS_CHECKS", "enabled")
    monkeypatch.setenv("GITHUB_RUN_ID", "42")
    monkeypatch.setattr(main_mod, "read_github_event", dict)
    monkeypatch.setattr(merge_queue_mod, "bind_merge_group", lambda *_a, **_k: group)

    async def _prove(*_args: Any, **_kwargs: Any) -> list[str]:
        return ["PR #7: aaaaaaa (approval check 11)"]

    monkeypatch.setattr(merge_queue_mod, "prove_merge_group", _prove)
    monkeypatch.setattr(main_mod, "get_job_token", lambda: "ghs_fake")
    monkeypatch.setattr(main_mod, "GitHubClient", lambda token: SimpleNamespace(token=token))
    monkeypatch.setattr(main_mod, "create_github_scm", lambda *_a, **_k: scm)
    result = await main_mod._run_merge_group()
    return scm.checks, result


async def _post_merge_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[list[dict[str, Any]], Any]:
    return await _run_merge_group(tmp_path, monkeypatch)


@pytest.mark.asyncio
async def test_merge_group_posts_neutral_when_decide_approval_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gates, "decide_approval", lambda *_a, **_k: "neutral")

    checks, _result = await _post_merge_group(tmp_path, monkeypatch)

    completed = [c for c in checks if c.get("status") == "completed"]
    assert completed
    assert completed[-1]["name"] == APPROVAL_CHECK
    assert completed[-1]["conclusion"] == "neutral"


@pytest.mark.asyncio
async def test_merge_group_posts_success_when_proof_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checks, result = await _post_merge_group(tmp_path, monkeypatch)

    completed = [c for c in checks if c.get("status") == "completed"]
    assert completed[-1]["name"] == APPROVAL_CHECK
    assert completed[-1]["conclusion"] == "success"
    assert result.success
