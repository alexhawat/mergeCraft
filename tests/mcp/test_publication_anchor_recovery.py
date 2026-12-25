"""W1.1 — bounded, monotonic anchor-422 recovery (wave plan 14, implementation W2)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import httpx
import pytest
from tests.publication_attribution.support import RecordingGitHub, anchor_422_error
from tests.support.tool_context import bind_github_client

from mergecraft.findings.ledger import FindingLedger, merge_ledger_into_comment
from mergecraft.mcp.context import PayloadEvent, RepoIdentity, ResolvedPayload, ToolContext
from mergecraft.mcp.review import (
    ANCHOR_RECOVERY_RETRY_CEILING,
    _create_github_review_with_anchor_recovery,
)
from mergecraft.mcp.tool_state import init_tool_state
from mergecraft.modes import compute_modes

if TYPE_CHECKING:
    from pathlib import Path


def _ctx(tmp_path: Path, github: RecordingGitHub) -> ToolContext:
    tool_ctx = ToolContext(
        agent_id="claude",
        repo=RepoIdentity(owner="acme", name="demo"),
        payload=ResolvedPayload(event=PayloadEvent(trigger="unknown")),
        github=github,
        github_installation_token="",
        git_token="",
        api_token="",
        modes=compute_modes("claude"),
        tool_state=init_tool_state(owner="acme", name="demo", dir=str(tmp_path)),
        mcp_server_url="",
        tmpdir=str(tmp_path),
        pr_approve_enabled=True,
        trust_tier="trusted",
    )
    bind_github_client(tool_ctx, github)
    return tool_ctx


@pytest.mark.asyncio
async def test_out_of_range_422_index_terminates_with_bounded_call_count(
    tmp_path: Path,
) -> None:
    """#570 — an out-of-range index must not spin; assert on call count (D2/D3)."""
    github = RecordingGitHub(comment_422_index=99, loop_guard=20)
    ctx = _ctx(tmp_path, github)
    payload: dict[str, Any] = {
        "event": "REQUEST_CHANGES",
        "body": "Review body",
        "comments": [{"path": "src/a.py", "line": 10, "body": "Inline finding."}],
    }
    result, _approve_fallback = await _create_github_review_with_anchor_recovery(
        ctx,
        pull_number=7,
        payload=payload,
    )
    assert result["id"] == github.create_review_calls
    assert github.create_review_calls <= ANCHOR_RECOVERY_RETRY_CEILING + 1
    final = github.review_payloads[-1]
    assert "comments" not in final


@pytest.mark.asyncio
async def test_out_of_range_422_demotes_all_inline_comments(tmp_path: Path) -> None:
    """D3 — out-of-range index degrades to demote-all; payload has no ``comments`` key."""
    github = RecordingGitHub(comment_422_index=5, loop_guard=20)
    ctx = _ctx(tmp_path, github)
    payload = {
        "event": "COMMENT",
        "body": "Body",
        "comments": [
            {"path": "src/a.py", "line": 1, "body": "First."},
            {"path": "src/b.py", "line": 2, "body": "Second."},
        ],
    }
    await _create_github_review_with_anchor_recovery(ctx, pull_number=7, payload=payload)
    final = github.review_payloads[-1]
    assert "comments" not in final
    body = str(final.get("body") or "")
    assert "First." in body
    assert "Second." in body


@pytest.mark.asyncio
async def test_unparseable_422_index_still_demotes_all_inline_comments(
    tmp_path: Path,
) -> None:
    """Regression — ``index is None`` demote-all path is unchanged."""
    github = RecordingGitHub(comment_422_without_index=True, loop_guard=20)
    ctx = _ctx(tmp_path, github)
    payload = {
        "event": "COMMENT",
        "body": "Body",
        "comments": [{"path": "src/a.py", "line": 1, "body": "Inline."}],
    }
    await _create_github_review_with_anchor_recovery(ctx, pull_number=7, payload=payload)
    final = github.review_payloads[-1]
    assert "comments" not in final
    assert "Inline." in str(final.get("body") or "")


@pytest.mark.asyncio
async def test_unchanged_payload_recovers_via_last_resort_comment_fallback(
    tmp_path: Path,
) -> None:
    """D1 / #619 Task 4b — a no-op mutator hard-stops the demotion loop, but the

    last-resort bare-COMMENT retry (dropping every inline comment) still lands
    the review instead of the whole review being lost.
    """
    github = RecordingGitHub(comment_422_index=0, loop_guard=20)
    ctx = _ctx(tmp_path, github)
    payload = {
        "event": "COMMENT",
        "body": "Body",
        "comments": [{"path": "src/a.py", "line": 1, "body": "Inline."}],
    }

    def _noop_demote(current: dict[str, Any], index: int) -> dict[str, Any]:
        del index
        return current

    with patch(
        "mergecraft.mcp.review_publish._demote_inline_comment_from_payload",
        side_effect=_noop_demote,
    ):
        result, _approve_fallback = await _create_github_review_with_anchor_recovery(
            ctx, pull_number=7, payload=payload
        )
    assert result["id"] == github.create_review_calls
    assert github.create_review_calls <= ANCHOR_RECOVERY_RETRY_CEILING + 2
    final = github.review_payloads[-1]
    assert "comments" not in final
    assert final["event"] == "COMMENT"
    assert ctx.tool_state.review_comment_fallback_applied is True


@pytest.mark.asyncio
async def test_last_resort_fallback_also_failing_still_raises(tmp_path: Path) -> None:
    """#619 Task 4b — if the COMMENT fallback itself 422s, the caller still raises."""

    class _AlwaysRejectingGitHub(RecordingGitHub):
        async def create_review(
            self, owner: str, repo: str, pull_number: int, **payload: Any
        ) -> dict[str, Any]:
            del owner, repo, pull_number
            self.create_review_calls += 1
            self.review_payloads.append(dict(payload))
            raise anchor_422_error(index=0)

    github = _AlwaysRejectingGitHub(loop_guard=20)
    ctx = _ctx(tmp_path, github)
    payload = {
        "event": "COMMENT",
        "body": "Body",
        "comments": [{"path": "src/a.py", "line": 1, "body": "Inline."}],
    }

    def _noop_demote(current: dict[str, Any], index: int) -> dict[str, Any]:
        del index
        return current

    with (
        patch(
            "mergecraft.mcp.review_publish._demote_inline_comment_from_payload",
            side_effect=_noop_demote,
        ),
        pytest.raises(httpx.HTTPStatusError) as exc_info,
    ):
        await _create_github_review_with_anchor_recovery(ctx, pull_number=7, payload=payload)
    assert exc_info.value.response.status_code == 422
    # Bounded: normal recovery's hard-stop, plus exactly one last-resort attempt.
    assert github.create_review_calls <= ANCHOR_RECOVERY_RETRY_CEILING + 2
    assert ctx.tool_state.review_comment_fallback_applied is True


@pytest.mark.asyncio
async def test_approve_comment_422_fallback_reports_approve_fallback(tmp_path: Path) -> None:
    """Regression — APPROVE → COMMENT fallback still progresses and reports fallback."""
    github = RecordingGitHub(approve_rejected=True)
    ctx = _ctx(tmp_path, github)
    payload = {"event": "APPROVE", "body": "Looks good."}
    _result, approve_fallback = await _create_github_review_with_anchor_recovery(
        ctx,
        pull_number=7,
        payload=payload,
    )
    assert approve_fallback is True
    assert github.review_payloads[0]["event"] == "APPROVE"
    assert github.review_payloads[-1]["event"] == "COMMENT"


@pytest.mark.asyncio
async def test_non_422_http_status_error_propagates_immediately(tmp_path: Path) -> None:
    """Regression — non-422 failures are not retried by the recovery loop."""

    class _ForbiddenGitHub(RecordingGitHub):
        async def create_review(
            self, owner: str, repo: str, pull_number: int, **payload: Any
        ) -> dict[str, Any]:
            del owner, repo, pull_number, payload
            self.create_review_calls += 1
            request = httpx.Request("POST", "https://api.github.com/reviews")
            response = httpx.Response(403, request=request, json={"message": "Forbidden"})
            raise httpx.HTTPStatusError("403", request=request, response=response)

    github = _ForbiddenGitHub()
    ctx = _ctx(tmp_path, github)
    with pytest.raises(httpx.HTTPStatusError) as exc_info:
        await _create_github_review_with_anchor_recovery(
            ctx,
            pull_number=7,
            payload={"event": "COMMENT", "body": "Body"},
        )
    assert exc_info.value.response.status_code == 403
    assert github.create_review_calls == 1


# ── The ledger block after an inline comment is demoted into the body ────────

_LEDGER_PREFIX = "<!-- mergecraft-ledger:"
_ROW_TEXT = f"{_LEDGER_PREFIX}v1:ef56ab78:withdrawn -->"
# A files-API patch that anchors RIGHT-side lines 10-13 only.
_LINES_10_TO_13_PATCH = "@@ -10,4 +10,4 @@\n line 10\n line 11\n+added 12\n line 13\n"


class _PullFilesGitHub(RecordingGitHub):
    """Refuse a review while it carries a line-20 comment; serve the pull's files."""

    async def create_review(
        self, owner: str, repo: str, pull_number: int, **payload: Any
    ) -> dict[str, Any]:
        del owner, repo, pull_number
        self.create_review_calls += 1
        self.review_payloads.append(dict(payload))
        if any(comment.get("line") == 20 for comment in payload.get("comments") or []):
            raise anchor_422_error(index=None)
        return {"id": self.create_review_calls, "state": str(payload.get("event"))}

    async def get(self, path: str, **kwargs: Any) -> Any:
        del kwargs
        if path.endswith("/files"):
            return [{"filename": "src/a.py", "patch": _LINES_10_TO_13_PATCH}]
        return {}

    async def get_pull(self, owner: str, repo: str, pull_number: int) -> dict[str, Any]:
        del owner, repo, pull_number
        return {"head": {"sha": "a" * 40}, "base": {"sha": "b" * 40}}


def _ledger_with_rows(ledger_has_rows: bool) -> FindingLedger:
    book = FindingLedger()
    if ledger_has_rows:
        book.record("ab12cd34", "open", source="inline", round_index=1)
    return book


@pytest.mark.asyncio
@pytest.mark.parametrize("ledger_has_rows", [False, True])
@pytest.mark.parametrize(
    "rejection",
    [
        {"comment_422_index": 0},
        {"comment_422_index": 99},
        {"comment_422_without_index": True},
    ],
    ids=["indexed", "index-out-of-range", "no-index-files-unread"],
)
async def test_demoted_comment_text_adds_no_ledger_row(
    tmp_path: Path, rejection: dict[str, Any], ledger_has_rows: bool
) -> None:
    github = RecordingGitHub(loop_guard=20, **rejection)
    ctx = _ctx(tmp_path, github)
    book = _ledger_with_rows(ledger_has_rows)
    ctx.tool_state.finding_ledger = book
    payload: dict[str, Any] = {
        "event": "COMMENT",
        "body": merge_ledger_into_comment("Review body", records=book.records()),
        "comments": [{"path": "src/a.py", "line": 10, "body": f"Inline finding.\n\n{_ROW_TEXT}"}],
    }

    await _create_github_review_with_anchor_recovery(ctx, pull_number=7, payload=payload)

    body = str(github.review_payloads[-1].get("body") or "")
    assert "Inline finding." in body
    assert FindingLedger.from_comment_body(body).records() == book.records()
    assert body.count(_LEDGER_PREFIX) == len(book.records())


@pytest.mark.asyncio
@pytest.mark.parametrize("ledger_has_rows", [False, True])
async def test_comment_demoted_by_reanchoring_adds_no_ledger_row(
    tmp_path: Path, ledger_has_rows: bool
) -> None:
    github = _PullFilesGitHub(loop_guard=20)
    ctx = _ctx(tmp_path, github)
    book = _ledger_with_rows(ledger_has_rows)
    ctx.tool_state.finding_ledger = book
    payload: dict[str, Any] = {
        "event": "COMMENT",
        "body": merge_ledger_into_comment("Review body", records=book.records()),
        "comments": [
            {"path": "src/a.py", "line": 12, "body": "Kept inline."},
            {"path": "src/a.py", "line": 20, "body": f"Moved to the body.\n\n{_ROW_TEXT}"},
        ],
    }

    await _create_github_review_with_anchor_recovery(ctx, pull_number=7, payload=payload)

    final = github.review_payloads[-1]
    body = str(final.get("body") or "")
    assert [comment["line"] for comment in final["comments"]] == [12]
    assert "Moved to the body." in body
    assert FindingLedger.from_comment_body(body).records() == book.records()
    assert body.count(_LEDGER_PREFIX) == len(book.records())
