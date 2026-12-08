"""A finding's line is validated at submission and never crashes publication.

``line: 0`` used to be accepted by the submission schema, coerced to 1 for the
agent findings, and then raised inside the publisher, so no review was posted.
Contracts:

* submission refuses a present line field that is not an integer >= 1, naming
  the finding's index and telling the agent to omit ``line``;
* a bool is not an integer; an integral float is accepted as that integer;
* a row that still reaches the publisher with an invalid line is published
  file-level: one POST, no exception, the finding in the body, no inline
  anchor for it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from tests.support.publication import (
    RecordingReviewGitHub,
    finding,
    publication_ctx,
    submit_verdict,
)

from mergecraft.mcp.review_publish import publish_pull_request_review
from mergecraft.mcp.tool_state import primary_repo_state
from mergecraft.mcp.verdict import submit_review_verdict_tool

if TYPE_CHECKING:
    from pathlib import Path


_DRAFT_ROW: dict[str, Any] = {
    "tool": "agent",
    "rule_id": "agent:recall",
    "category": "Functional Correctness",
    "severity": "Major",
    "confidence": "likely",
    "message": "draft line zero",
    "path": "src/app.py",
    "line": 0,
    "start_line": 0,
    "end_line": 0,
    "fingerprint": "draft0000000000",
    "source": "agent",
    "introduced_by_pr": "unknown",
}


def _submission_payload(line: Any) -> dict[str, Any]:
    return {
        "verdict": "request_changes",
        "summary": "Terminal verdict: request_changes.",
        "findings": [
            {"path": "src/app.py", "line": line, "severity": "Critical", "body": "bad line"}
        ],
    }


@pytest.mark.xfail(reason="green after W4", strict=True)
@pytest.mark.parametrize("line", [0, -3, 12.7, "12", True], ids=repr)
@pytest.mark.asyncio
async def test_invalid_line_is_refused_at_submission(tmp_path: Path, line: Any) -> None:
    """Each invalid spelling is a tool error naming findings[0] and how to omit it."""
    ctx = publication_ctx(
        tmp_path,
        github=RecordingReviewGitHub(),
        trust_tier="trusted",
    )

    result = await submit_review_verdict_tool(ctx).execute(_submission_payload(line))

    text = result.content[0]["text"]
    assert result.is_error is True, text
    assert "findings[0]" in text, text
    assert "omit" in text.lower(), text


@pytest.mark.asyncio
async def test_integral_float_line_is_accepted_as_int(tmp_path: Path) -> None:
    """Characterisation: a float with an integral value is accepted as that integer."""
    ctx = publication_ctx(
        tmp_path,
        github=RecordingReviewGitHub(),
        trust_tier="trusted",
    )

    result = await submit_review_verdict_tool(ctx).execute(_submission_payload(12.0))

    assert result.is_error is False, result.content[0]["text"]
    assert ctx.tool_state.agent_findings[0]["start_line"] == 12


@pytest.mark.xfail(reason="green after W4", strict=True)
@pytest.mark.asyncio
async def test_invalid_line_in_draft_state_publishes_file_level(tmp_path: Path) -> None:
    """A draft row with line 0 never crashes: one POST, finding in the body, no anchor."""
    github = RecordingReviewGitHub()
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted")
    ctx.tool_state.agent_findings.append(dict(_DRAFT_ROW))
    await submit_verdict(ctx, "request_changes", [finding("valid finding", line=12)])

    try:
        response = await publish_pull_request_review(ctx)
    except Exception as exc:  # honesty: allow reporting the unexpected exception as a failure
        pytest.fail(f"publishing a draft row with line 0 raised {type(exc).__name__}: {exc}")

    assert response["success"] is True
    assert len(github.review_payloads) == 1
    posted = github.review_payloads[0]
    assert [comment.get("line") for comment in posted.get("comments") or []] == [12]
    body = str(posted.get("body") or "")
    assert "draft line zero" in body


@pytest.mark.asyncio
async def test_valid_line_publishes_inline(tmp_path: Path) -> None:
    """Characterisation: a line inside the diff anchors inline."""
    github = RecordingReviewGitHub()
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted")
    await submit_verdict(ctx, "request_changes", [finding("valid finding", line=12)])

    await publish_pull_request_review(ctx)

    posted = github.review_payloads[0]
    assert [comment.get("line") for comment in posted.get("comments") or []] == [12]
    assert primary_repo_state(ctx.tool_state).checkout_sha is not None


@pytest.mark.xfail(reason="green after W4", strict=True)
@pytest.mark.asyncio
async def test_omitted_line_is_file_level(tmp_path: Path) -> None:
    """Characterisation: a finding without a line is published in the body only."""
    github = RecordingReviewGitHub()
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted")
    await submit_verdict(
        ctx,
        "request_changes",
        [{"path": "src/app.py", "severity": "Major", "body": "file-level finding"}],
    )

    await publish_pull_request_review(ctx)

    posted = github.review_payloads[0]
    assert "comments" not in posted
    assert "file-level finding" in str(posted.get("body") or "")
