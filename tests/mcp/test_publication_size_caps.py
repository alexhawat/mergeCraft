"""Check-run summaries and inline comment bodies respect GitHub's size caps.

GitHub caps a check-run summary at 65,535 characters and a comment body at
65,536; an over-cap body is a 422, so an unbounded summary loses the whole
check run. Both now end with a visible truncation line that points at the full
evidence.

Contracts:

* 1,500 analyzer findings through ``report_status_checks``: every posted
  summary is <= 65,000 characters and the over-cap one ends with a
  ``… truncated:`` line naming how many lines were dropped;
* a 70,000-character finding body reaches the review as an inline body
  <= 65,000 characters ending with ``… truncated (N characters)``;
* short summaries and the review-body cap are unchanged.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from tests.review_record.conftest import make_test_finding
from tests.support.publication import (
    HEAD_SHA,
    PR_NUMBER,
    RecordingReviewGitHub,
    finding,
    publication_ctx,
    submit_verdict,
)

from mergecraft.agents.gates import TRUSTED_PACKET_DECIDED_BY
from mergecraft.evidence.build import build_packet
from mergecraft.evidence.packet import Decision
from mergecraft.mcp.context import PayloadEvent, RepoIdentity, ResolvedPayload, ToolContext
from mergecraft.mcp.review_publish import REVIEW_BODY_MAX_CHARS, publish_pull_request_review
from mergecraft.mcp.tool_state import ApprovalRecord, init_tool_state
from mergecraft.modes import compute_modes
from mergecraft.utils.status_checks import report_status_checks

if TYPE_CHECKING:
    from pathlib import Path

INLINE_COMMENT_MAX_CHARS = 65_000
CHECK_SUMMARY_MAX_CHARS = 65_000
_RUN_ID = 4242


class _CheckRunGitHub(RecordingReviewGitHub):
    """Record check-run POSTs as well as review POSTs."""

    def __init__(self) -> None:
        super().__init__()
        self.check_runs: list[dict[str, Any]] = []

    async def get_pull(self, owner: str, repo: str, pull_number: int) -> dict[str, Any]:
        del owner, repo, pull_number
        return {"head": {"sha": HEAD_SHA}}

    async def post(self, path: str, **kwargs: Any) -> Any:
        if path.endswith("/check-runs"):
            body = kwargs.get("json")
            if isinstance(body, dict):
                self.check_runs.append(body)
        return {}


def _status_ctx(tmp_path: Path, github: _CheckRunGitHub) -> ToolContext:
    tool_state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    tool_state.approval = ApprovalRecord(would_approve=False, sha=HEAD_SHA)
    return ToolContext(
        agent_id="claude",
        repo=RepoIdentity(owner="acme", name="demo"),
        payload=ResolvedPayload(
            event=PayloadEvent(trigger="pull_request", issue_number=PR_NUMBER, is_pr=True),
            status_checks=True,
            shell="restricted",
        ),
        github=github,
        github_installation_token="",
        git_token="",
        api_token="",
        modes=compute_modes("claude"),
        tool_state=tool_state,
        mcp_server_url="",
        tmpdir=str(tmp_path),
        run_id=str(_RUN_ID),
        trust_tier="trusted",
    )


def _long_packet(count: int) -> Any:
    findings = [
        make_test_finding(
            rule_id=f"python.lang.security.audit.subprocess-shell-true.rule-{index}",
            message=f"finding number {index} in src/example.py with a long message",
            start_line=index + 1,
            end_line=index + 1,
        )
        for index in range(count)
    ]
    packet = build_packet(
        change_id="acme/demo#7",
        agent_id="claude",
        agent_version="0.0.1",
        model="claude-sonnet-4-5",
        files_changed=["src/example.py"],
        findings=findings,
        deterministic_checks=[],
        self_assessment={"would_approve": False, "sha": HEAD_SHA},
    )
    packet.decision = Decision(
        verdict="failure",
        reason="review did not complete",
        decided_by=TRUSTED_PACKET_DECIDED_BY,
    )
    return packet


def _last_line(summary: str) -> str:
    return summary.rstrip().splitlines()[-1]


@pytest.mark.asyncio
async def test_check_summary_is_capped_with_a_truncation_line(tmp_path: Path) -> None:
    """1,500 findings: every posted summary fits, and the long one says what was dropped."""
    github = _CheckRunGitHub()
    ctx = _status_ctx(tmp_path, github)

    await report_status_checks(ctx, run_succeeded=False, packet=_long_packet(1_500))

    summaries = [str(run["output"]["summary"]) for run in github.check_runs]
    assert summaries, "fixture: the status checks must have been posted"
    assert all(len(summary) <= CHECK_SUMMARY_MAX_CHARS for summary in summaries)
    assert max(len(summary) for summary in summaries) > 0
    truncated = [summary for summary in summaries if _last_line(summary).startswith("… truncated:")]
    assert truncated, "the over-cap summary must end with a truncation line"
    assert "the full list is in the evidence packet" in _last_line(truncated[0])
    # A capped summary still carries some of what it was summarising; dropping
    # every line leaves only the marker and loses the check's own content.
    kept_lines = truncated[0].splitlines()[:-1]
    assert kept_lines, "the truncated summary kept no content line"


@pytest.mark.asyncio
async def test_inline_body_is_capped_with_a_truncation_line(tmp_path: Path) -> None:
    """A 70,000-character finding body is posted at <= 65,000 with a truncation line."""
    github = RecordingReviewGitHub()
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted")
    await submit_verdict(ctx, "request_changes", [finding("x" * 70_000)])

    await publish_pull_request_review(ctx)

    comments = list(github.review_payloads[0].get("comments") or [])
    assert len(comments) == 1
    body = str(comments[0]["body"])
    assert len(body) <= INLINE_COMMENT_MAX_CHARS
    assert "… truncated (" in body
    assert "the full finding is in the evidence packet" in body
    # Truncation must not cut the finding marker: receipt binding and thread
    # resolution both read it from the published inline body.
    from mergecraft.review_resolution import finding_fingerprints_in

    fingerprints = finding_fingerprints_in(body)
    assert fingerprints, "the truncated inline body lost its finding marker"
    receipt = ctx.tool_state.review
    assert receipt is not None
    assert set(receipt.inline_fingerprints or ()) == fingerprints


@pytest.mark.asyncio
async def test_short_summary_unchanged(tmp_path: Path) -> None:
    """Characterisation: a short summary carries no truncation line."""
    github = _CheckRunGitHub()
    ctx = _status_ctx(tmp_path, github)

    await report_status_checks(ctx, run_succeeded=False, packet=_long_packet(2))

    summaries = [str(run["output"]["summary"]) for run in github.check_runs]
    assert summaries
    assert all("… truncated:" not in summary for summary in summaries)


@pytest.mark.asyncio
async def test_review_body_cap_unchanged(tmp_path: Path) -> None:
    """Characterisation: the existing review-body cap still applies."""
    github = RecordingReviewGitHub()
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted")
    await submit_verdict(
        ctx,
        "request_changes",
        [{"path": "src/app.py", "severity": "Major", "body": "file-level finding"}],
        summary="y" * 70_000,
    )

    response = await publish_pull_request_review(ctx)

    body = str(github.review_payloads[0].get("body") or "")
    assert response["bodyTruncated"] is True
    assert len(body) <= REVIEW_BODY_MAX_CHARS
    assert "review body truncated" in body
