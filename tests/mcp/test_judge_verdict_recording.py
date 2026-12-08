"""``record_finding_verdict`` keeps an advisory copy on ``ToolState.judge_verdicts``.

The verdict used to leave the process through the learnings file and the log
line only — nothing a reader of the published review could see. The state
list is what ``render_deterministic_review_block`` renders the advisory
"LLM judge verdicts" section from; these tests pin the seam that fills it and
the operator pin (``MERGECRAFT_JUDGE_MODEL`` / ``review.judgeModel``) that
makes the recorded judge identity honest per rung.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from mergecraft.mcp.context import (
    PayloadEvent,
    RepoIdentity,
    ResolvedPayload,
    ToolContext,
)
from mergecraft.mcp.tool_state import AnalyzerRunState, init_tool_state
from mergecraft.mcp.verification import record_finding_verdict_tool
from mergecraft.modes import compute_modes
from mergecraft.review_taxonomy import finding_fingerprint
from mergecraft.utils.github import GitHubClient

if TYPE_CHECKING:
    from pathlib import Path


def _ctx(tmp_path: Path, *, agent_id: Any = "claude") -> ToolContext:
    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    state.analyzer_run = AnalyzerRunState(ran=True)
    return ToolContext(
        agent_id=agent_id,
        repo=RepoIdentity(owner="acme", name="demo"),
        payload=ResolvedPayload(
            event=PayloadEvent(trigger="pull_request"),
            shell="restricted",
        ),
        github=GitHubClient(token=""),
        github_installation_token="",
        git_token="",
        api_token="",
        modes=compute_modes(agent_id),
        tool_state=state,
        mcp_server_url="",
        tmpdir=str(tmp_path),
    )


def _seed_finding(ctx: ToolContext, body: str) -> str:
    fingerprint = finding_fingerprint(path="src/app.py", body=body)
    ctx.tool_state.agent_findings = [
        {
            "path": "src/app.py",
            "line": 12,
            "severity": "Critical",
            "body": body,
            "fingerprint": fingerprint,
        }
    ]
    return fingerprint


async def _verdict(ctx: ToolContext, **params: Any) -> dict[str, Any]:
    result = await record_finding_verdict_tool(ctx).execute(params)
    return json.loads(result.content[0]["text"])


@pytest.mark.asyncio
async def test_verdict_is_recorded_on_tool_state_for_advisory_rendering(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MERGECRAFT_JUDGE_MODEL", raising=False)
    ctx = _ctx(tmp_path)
    fingerprint = _seed_finding(ctx, "this token is logged in plaintext")

    payload = await _verdict(ctx, fingerprint=fingerprint, verdict="confirm", reason="Confirmed.")

    assert payload["recorded"] is True
    rows = ctx.tool_state.judge_verdicts
    assert len(rows) == 1
    row = rows[0]
    assert row["fingerprint"] == fingerprint
    assert row["verdict"] == "confirm"
    assert row["publishable"] is True
    assert row["recorded_withdrawn"] is False
    assert row["escalated_to_human"] is False
    assert row["deterministic_checks"], "the D14 ordering evidence rides along"
    pin = row["pin"]
    assert pin["provider"] == "claude"
    assert pin["model"] == "claude-sonnet-5"
    assert pin["model_pinned"] is True
    assert pin["judge_version"]
    assert pin["rubric_version"]


@pytest.mark.asyncio
async def test_env_judge_model_wins_over_the_harness_map(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The per-rung pin: the recorded judge is the model that actually judged."""
    monkeypatch.setenv("MERGECRAFT_JUDGE_MODEL", "opencode-go/deepseek-v4.1-flash")
    ctx = _ctx(tmp_path, agent_id="opencode")
    fingerprint = _seed_finding(ctx, "this token is logged in plaintext")

    payload = await _verdict(ctx, fingerprint=fingerprint, verdict="confirm", reason="Confirmed.")

    assert payload["judgeModel"] == "opencode-go/deepseek-v4.1-flash"
    assert payload["judgeModelPinned"] is True
    assert payload["judgeProvider"] == "opencode"
    assert ctx.tool_state.judge_verdicts[0]["pin"]["model"] == "opencode-go/deepseek-v4.1-flash"


@pytest.mark.asyncio
@pytest.mark.parametrize("override", [None, "unknown/misspelled-model"])
async def test_unpinned_harness_records_the_runs_own_model(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    override: str | None,
) -> None:
    """No map entry and no operator pin: honest ``model_pinned=False``."""
    if override is None:
        monkeypatch.delenv("MERGECRAFT_JUDGE_MODEL", raising=False)
    else:
        monkeypatch.setenv("MERGECRAFT_JUDGE_MODEL", override)
    ctx = _ctx(tmp_path, agent_id="opencode")
    ctx.resolved_model = "nous/tencent/hy3"
    fingerprint = _seed_finding(ctx, "this token is logged in plaintext")

    payload = await _verdict(ctx, fingerprint=fingerprint, verdict="confirm", reason="Confirmed.")

    assert payload["judgeModel"] == "nous/tencent/hy3"
    assert payload["judgeModelPinned"] is False
    pin = ctx.tool_state.judge_verdicts[0]["pin"]
    assert pin["model"] == ctx.resolved_model
    assert pin["model_pinned"] is False
