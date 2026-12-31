"""Hermetic fakes for the review-publication and thread-retirement suites.

``RecordingReviewGitHub`` answers every call the publisher and the thread
retirement pass make without touching the network: reviews and issue comments
list empty, ``create_review`` records its payload and returns a numbered
receipt, and GraphQL serves a configured thread list and records resolve
mutations. ``publication_ctx`` binds a Review run to PR #7 at a fixed head with
a real unified diff for ``src/app.py``, so findings on that path anchor inline.

Every context built here passes ``trust_tier`` explicitly.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

import httpx

from mergecraft.agents.shared import AgentRunContext, ResolvedInstructions
from mergecraft.mcp.tool_state import primary_repo_state
from mergecraft.review_resolution import finding_fingerprints_in
from mergecraft.utils.github import GitHubClient
from tests.support.tool_context import bind_review_publication_scope, make_tool_context

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.mcp.context import ToolContext
    from mergecraft.mcp.shared import ToolResult

HEAD_SHA = "abc123"
PR_NUMBER = 7
_BIND_CONTEXT = object()
"""Sentinel: bind the accepted verdict to the context's own checkout SHA."""

# A full-PR diff whose single hunk covers lines 1-60 of ``src/app.py`` on the
# RIGHT side, so any finding on that file at those lines anchors inline.
APP_DIFF = (
    "diff --git a/src/app.py b/src/app.py\n"
    "--- a/src/app.py\n"
    "+++ b/src/app.py\n"
    "@@ -1,60 +1,60 @@\n" + "".join(f" line {n}\n" for n in range(1, 61))
)


def unified_diff(path: str, *, start: int, count: int) -> str:
    """Return a one-hunk unified diff that adds ``count`` lines at ``start`` of ``path``."""
    body = "".join(f"+added {n}\n" for n in range(start, start + count))
    return (
        f"diff --git a/{path} b/{path}\n"
        f"--- a/{path}\n"
        f"+++ b/{path}\n"
        f"@@ -{start},0 +{start},{count} @@\n{body}"
    )


class RecordingReviewGitHub(GitHubClient):
    """GitHub client that records review POSTs and resolve mutations, offline."""

    def __init__(
        self,
        *,
        threads: list[dict[str, Any]] | None = None,
        reviewer_login: str = "mergecraft-app[bot]",
        create_failures: int = 0,
    ) -> None:
        super().__init__(token="test-token")
        self.review_payloads: list[dict[str, Any]] = []
        self.review_bodies: dict[int, str] = {}
        self.review_updates: list[tuple[int, str]] = []
        self.resolved: list[str] = []
        self.graphql_calls: list[str] = []
        self.dismissals: list[tuple[str, dict[str, Any]]] = []
        self._threads = list(threads or [])
        self._reviewer_login = reviewer_login
        self._create_failures = create_failures

    async def create_review(
        self, owner: str, repo: str, pull_number: int, **payload: Any
    ) -> dict[str, Any]:
        del owner, repo, pull_number
        self.review_payloads.append(dict(payload))
        if self._create_failures:
            self._create_failures -= 1
            request = httpx.Request("POST", "https://api.github.com/repos/acme/demo/pulls/7")
            response = httpx.Response(500, request=request, json={"message": "Server Error"})
            raise httpx.HTTPStatusError("500", request=request, response=response)
        review_id = len(self.review_payloads)
        self.review_bodies[review_id] = str(payload.get("body") or "")
        return {
            "id": review_id,
            "node_id": f"n{review_id}",
            "html_url": f"https://github.com/acme/demo/pull/7#review-{review_id}",
            "state": payload.get("event") or "COMMENTED",
            "user": {"login": self._reviewer_login},
            "commit_id": payload.get("commit_id"),
        }

    async def update_review(
        self, owner: str, repo: str, pull_number: int, review_id: int, body: str, **_kwargs: Any
    ) -> dict[str, Any]:
        """Record the deterministic record's final upsert onto a posted review."""
        del owner, repo, pull_number
        self.review_updates.append((int(review_id), body))
        self.review_bodies[int(review_id)] = body
        return {"id": review_id, "body": body}

    async def get_review(
        self, owner: str, repo: str, pull_number: int, review_id: int, **_kwargs: Any
    ) -> dict[str, Any]:
        del owner, repo, pull_number
        return {"id": review_id, "body": self.review_bodies.get(int(review_id), "")}

    async def list_issue_comments(
        self, owner: str, repo: str, issue_number: int, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del owner, repo, issue_number, kwargs
        return []

    async def list_reviews(
        self, owner: str, repo: str, pull_number: int, **kwargs: Any
    ) -> list[dict[str, Any]]:
        del owner, repo, pull_number, kwargs
        return []

    async def get(self, path: str, **kwargs: Any) -> Any:
        del path, kwargs
        return {}

    async def put(self, path: str, **kwargs: Any) -> Any:
        """Record a review dismissal (``PUT .../reviews/<id>/dismissals``)."""
        self.dismissals.append((path, dict(kwargs)))
        return {"state": "DISMISSED"}

    async def graphql(self, query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
        self.graphql_calls.append(query)
        if "resolveReviewThread" in query:
            thread_id = str((variables or {})["threadId"])
            self.resolved.append(thread_id)
            return {"resolveReviewThread": {"thread": {"id": thread_id, "isResolved": True}}}
        return {
            "repository": {
                "pullRequest": {
                    "reviewThreads": {"totalCount": len(self._threads), "nodes": self._threads}
                }
            }
        }


def review_thread(
    *,
    thread_id: str,
    body: str,
    author: str,
    path: str = "src/app.py",
    line: int = 3,
    outdated: bool = False,
    resolved: bool = False,
) -> dict[str, Any]:
    """Return one GraphQL ``reviewThreads`` node in the shape GitHub sends."""
    return {
        "id": thread_id,
        "isResolved": resolved,
        "isOutdated": outdated,
        "comments": {
            "totalCount": 1,
            "nodes": [
                {
                    "databaseId": 11,
                    "body": body,
                    "author": {"login": author},
                    "path": path,
                    "line": None if outdated else line,
                    "originalLine": line,
                    "url": f"https://github.com/acme/demo/pull/7#discussion_r{thread_id}",
                    "createdAt": "2026-01-01T00:00:00Z",
                }
            ],
        },
    }


def publication_ctx(
    tmp_path: Path,
    *,
    github: GitHubClient,
    trust_tier: Literal["trusted", "untrusted"],
    mode: str = "Review",
    diff_text: str = APP_DIFF,
    pr_approve_enabled: bool = False,
) -> ToolContext:
    """Return a Review/IncrementalReview context bound to PR #7 at ``HEAD_SHA``."""
    ctx = make_tool_context(
        tmp_path,
        trust_tier=trust_tier,
        github=github,
        pr_approve_enabled=pr_approve_enabled,
    )
    bind_review_publication_scope(ctx, pr_number=PR_NUMBER, checkout_sha=HEAD_SHA)
    ctx.tool_state.selected_mode = mode
    ctx.tool_state.trust_tier = trust_tier
    ctx.tool_state.authority_trust = trust_tier
    primary = primary_repo_state(ctx.tool_state)
    assert primary.diff_path is not None
    (tmp_path / "diff.patch").write_text(diff_text, encoding="utf-8")
    ctx.tool_state.coverage.delivered_diffs[primary.diff_path] = diff_text
    # A real review reads the diff it was handed. Without that observation the
    # changed-line coverage gate reads ``not_observed`` and the run is
    # inconclusive by design, which would make every finalize test here assert
    # the empty-run behaviour instead of the one it is named for.
    from mergecraft.evidence.trajectory import record_tool_call

    record_tool_call(
        ctx.tool_state,
        tool="shell",
        arguments={"command": "cat src/app.py"},
        ok=True,
    )
    # The diff itself is read too: APP_DIFF has a hunk with no added line, and a
    # hunk that adds nothing is evidenced only by its section of the diff.
    record_tool_call(
        ctx.tool_state,
        tool="shell",
        arguments={"command": f"cat {primary.diff_path}"},
        ok=True,
        output=diff_text,
    )
    return ctx


def run_ctx_for(ctx: ToolContext) -> AgentRunContext:
    """Return the ``AgentRunContext`` ``finalize_agent_result`` reads."""
    return AgentRunContext(
        payload=ctx.payload,
        mcp_server_url=ctx.mcp_server_url,
        tmpdir=ctx.tmpdir,
        subagent_denied_tools=(),
        instructions=ResolvedInstructions(),
        tool_state=ctx.tool_state,
    )


def finding(body: str, *, line: int = 12, path: str = "src/app.py") -> dict[str, Any]:
    """Return one ``AgentFinding``-shaped row for ``submit_review_verdict``."""
    return {"path": path, "line": line, "severity": "Major", "body": body}


async def submit_verdict(
    ctx: ToolContext,
    verdict: Literal["approve", "request_changes"],
    findings: list[dict[str, Any]] | None = None,
    *,
    summary: str | None = None,
) -> ToolResult:
    """Record a terminal verdict through the real tool; a rejection is a fixture error."""
    from mergecraft.mcp.verdict import submit_review_verdict_tool

    payload = {
        "verdict": verdict,
        "summary": summary or f"Terminal verdict: {verdict}.",
        "findings": list(findings or []),
    }
    result: ToolResult = await submit_review_verdict_tool(ctx).execute(payload)
    assert result.is_error is False, (
        f"fixture error: submit_review_verdict rejected {verdict}: {result.content[0]['text']}"
    )
    return result


def record_accepted(
    ctx: ToolContext,
    verdict: Literal["approve", "request_changes"] = "approve",
    *,
    reviewed_sha: str | object | None = _BIND_CONTEXT,
    attempt_id: int | None = None,
    conflict: bool = False,
) -> Any:
    """Record an accepted terminal verdict on ``ctx`` exactly as the MCP tool does.

    A context with no selected mode is put in ``Review`` first, matching the
    modeless adoption ``submit_review_verdict`` performs. By default the verdict
    is bound to the context's checkout SHA — the commit the tool binds, ``None``
    when nothing is bound. Pass an explicit ``reviewed_sha`` to pin a different
    binding. ``reviewed_sha`` is written
    through ``setattr`` only when the field exists on ``TerminalSubmission``, so
    this helper also runs at revisions before the reviewed-commit binding
    shipped.

    Args:
        ctx: The run's tool context.
        verdict: The accepted verdict to record.
        reviewed_sha: The commit the verdict is bound to; the context's checkout
            SHA by default, ``None`` binds nothing.
        attempt_id: The model-chain attempt that recorded it; defaults to the
            run's current attempt.
        conflict: Whether to mark the submission as conflicting.

    Returns:
        The recorded ``TerminalSubmission``.
    """
    from mergecraft.mcp.tool_state import TerminalSubmission, primary_repo_state

    state = ctx.tool_state
    if state.selected_mode is None:
        state.selected_mode = "Review"
    if reviewed_sha is _BIND_CONTEXT:
        bound = primary_repo_state(state).checkout_sha
    else:
        if reviewed_sha is not None and not isinstance(reviewed_sha, str):
            raise TypeError("expected a commit SHA or None")
        bound = reviewed_sha
    submission = TerminalSubmission(
        id=f"accepted-{verdict}",
        verdict=verdict,
        summary=f"Accepted {verdict} for the reviewed commit.",
        findings=[],
        payload_hash=f"accepted-{verdict}-payload",
        submitted_at="2026-01-01T00:00:00Z",
        attempt_id=state.attempt_id if attempt_id is None else attempt_id,
    )
    if hasattr(submission, "reviewed_sha"):
        submission.reviewed_sha = bound
    state.terminal_submission = submission
    state.terminal_submission_conflict = conflict
    return submission


def submission_fingerprints(ctx: ToolContext) -> set[str]:
    """Fingerprints of the recorded terminal submission's findings."""
    submission = ctx.tool_state.terminal_submission
    assert submission is not None
    fingerprints: set[str] = set()
    for item in submission.findings:
        identity = getattr(item, "identity", None)
        if callable(identity):
            fingerprints.add(str(identity()))
        elif isinstance(item, dict) and item.get("fingerprint"):
            fingerprints.add(str(item["fingerprint"]))
    return fingerprints


def inline_fingerprints(payload: dict[str, Any]) -> set[str]:
    """Fingerprints stamped into a posted review's inline comments."""
    found: set[str] = set()
    for comment in payload.get("comments") or []:
        found |= finding_fingerprints_in(str(comment.get("body") or ""))
    return found


def review_outcome(ctx: ToolContext) -> Any:
    """Classify this run's outcome through the production publication classifier.

    Reads the run's real terminal-publication state (the receipt, the failed
    flag, the mismatch flag) and feeds it to ``main_outcome._classify_outcome``
    exactly as the Action does, so a test asserts the outcome a user would see.
    """
    from mergecraft.agents.shared import AgentResult
    from mergecraft.main_outcome import _classify_outcome
    from mergecraft.review.terminal_publication import resolve_terminal_publication

    result = AgentResult(success=True, output="ok", terminal_submission_received=True)
    resolution = resolve_terminal_publication(
        ctx.tool_state,
        result=result,
        verdict_protocol="enforce",
        mode="Review",
    )
    outcome, _reason = _classify_outcome(
        result=result,
        setup_reason="",
        setup_policy="fail",
        prep_reason=None,
        mode="Review",
        verdict_protocol="enforce",
        terminal_publication_failed=resolution.terminal_publication_failed,
        terminal_publication_receipt=resolution.terminal_publication_receipt,
        terminal_publication_mismatch=resolution.terminal_publication_mismatch,
        terminal_publication_unproven=resolution.terminal_publication_unproven,
    )
    return outcome


__all__ = [
    "APP_DIFF",
    "HEAD_SHA",
    "PR_NUMBER",
    "RecordingReviewGitHub",
    "finding",
    "inline_fingerprints",
    "publication_ctx",
    "record_accepted",
    "review_outcome",
    "review_thread",
    "run_ctx_for",
    "submission_fingerprints",
    "submit_verdict",
    "unified_diff",
]
