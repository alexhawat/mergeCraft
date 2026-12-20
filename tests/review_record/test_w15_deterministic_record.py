"""Deterministic record in the formal review."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, cast

import pytest

from mergecraft.agents.gates import TRUSTED_PACKET_DECIDED_BY
from mergecraft.evidence.build import build_packet
from mergecraft.evidence.packet import Decision
from mergecraft.findings import ledger, ledger_io
from mergecraft.mcp import review as review_mod
from mergecraft.mcp.tool_state import ReviewRecord
from tests.review_record.conftest import make_scoped_finding, require_symbol

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.scm.protocol import ScmProvider

_PREAMBLE_MARKER = "<!-- mergecraft-deterministic-record:v1 -->"

# HS1: the run's own publisher identity. ``mergecraft.yml`` declares the reviewer
# App's bot in ``MERGECRAFT_REVIEWER_BOT_LOGIN``; the same env name is the
# run-scoped identity ``review/authorship.expected_publisher_logins`` resolves and
# the read-side login ``findings/ledger._allowed_publisher_logins`` trusts. The
# shared ``github-actions[bot]`` is deliberately never a run publisher.
_RUN_BOT_LOGIN = "mergecraft[bot]"


@contextmanager
def _capture_warnings() -> Iterator[list[str]]:
    """Attach a loguru sink at WARNING and detach it on exit."""
    from loguru import logger as loguru_logger

    captured: list[str] = []
    sink_id = loguru_logger.add(lambda message: captured.append(str(message)), level="WARNING")
    try:
        yield captured
    finally:
        loguru_logger.remove(sink_id)


def _renderer() -> Any:
    return require_symbol(ledger, "render_deterministic_review_block")


def _merge_preamble() -> Any:
    return require_symbol(review_mod, "merge_deterministic_preamble_into_review_body")


def _publish_deterministic_record() -> Any:
    import mergecraft.main as main

    return require_symbol(main, "publish_deterministic_record")


def _sample_packet(*, findings: list[Any], verdict: str | None, reason: str) -> Any:
    packet = build_packet(
        change_id="acme/demo#546",
        agent_id="claude",
        agent_version="0.0.1",
        model="claude-sonnet-4-5",
        files_changed=["src/example.py"],
        findings=findings,
        deterministic_checks=[],
        self_assessment={"would_approve": verdict == "success", "sha": "abc123"},
    )
    if verdict is not None:
        packet.decision = Decision(
            verdict=verdict,  # type: ignore[arg-type]
            reason=reason,
            decided_by=TRUSTED_PACKET_DECIDED_BY,
        )
    return packet


class _Scm:
    def __init__(self) -> None:
        self.reviews: dict[int, str] = {}
        self.comments: dict[int, str] = {}
        self.authors: dict[int, dict[str, str]] = {}
        self.review_authors: dict[int, dict[str, str]] = {}
        self.review_commits: dict[int, str] = {}
        self.deleted: list[int] = []
        self.created = 0
        self.comment_creates = 0
        self.comment_updates: list[int] = []

    async def list_issue_comments(self, *_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for key, value in self.comments.items():
            author = self.authors.get(key)
            if author is None:
                ours = value.startswith("## mergeCraft progress") or "<!-- mergecraft-" in value
                author = (
                    {"login": "github-actions[bot]", "type": "Bot"}
                    if ours
                    else {"login": "someone", "type": "User"}
                )
            rows.append({"id": key, "body": value, "user": author})
        return rows

    async def list_reviews(self, *_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for key, value in self.reviews.items():
            author = self.review_authors.get(key)
            if author is None:
                ours = value.lstrip().startswith(_PREAMBLE_MARKER)
                author = (
                    {"login": "github-actions[bot]", "type": "Bot"}
                    if ours
                    else {"login": "someone", "type": "User"}
                )
            row: dict[str, Any] = {"id": key, "body": value, "user": author}
            if key in self.review_commits:
                row["commit_id"] = self.review_commits[key]
            rows.append(row)
        return rows

    async def create_review(self, *_args: Any, **fields: Any) -> dict[str, Any]:
        assert fields["event"] == "COMMENT"
        self.created += 1
        self.reviews[self.created] = str(fields["body"])
        return {"id": self.created}

    async def get_review(self, _owner: str, _repo: str, _pr: int, review_id: int) -> dict[str, Any]:
        return {"id": review_id, "body": self.reviews[review_id]}

    async def update_review(
        self, _owner: str, _repo: str, _pr: int, review_id: int, body: str
    ) -> dict[str, Any]:
        self.reviews[review_id] = body
        return {"id": review_id, "body": body}

    async def delete_issue_comment(self, _owner: str, _repo: str, comment_id: int) -> None:
        self.deleted.append(comment_id)
        del self.comments[comment_id]

    async def create_issue_comment(
        self, _owner: str, _repo: str, _issue_number: int, body: str
    ) -> dict[str, Any]:
        self.comment_creates += 1
        new_id = 200 + self.comment_creates
        self.comments[new_id] = body
        return {"id": new_id, "body": body}

    async def update_issue_comment(
        self, _owner: str, _repo: str, comment_id: int, body: str
    ) -> dict[str, Any]:
        self.comment_updates.append(comment_id)
        self.comments[comment_id] = body
        return {"id": comment_id, "body": body}


def _context(tmp_path: Path, scm: _Scm) -> Any:
    from mergecraft.mcp.context import PayloadEvent, RepoIdentity, ResolvedPayload, ToolContext
    from mergecraft.mcp.tool_state import init_tool_state
    from mergecraft.modes import compute_modes

    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    state.pr_number = 546
    return ToolContext(
        agent_id="claude",
        repo=RepoIdentity(owner="acme", name="demo"),
        payload=ResolvedPayload(
            event=PayloadEvent(trigger="pull_request", issue_number=546, is_pr=True)
        ),
        scm=cast("ScmProvider", scm),
        modes=compute_modes("claude"),
        tool_state=state,
        tmpdir=str(tmp_path),
        trust_tier="trusted",
    )


@pytest.mark.parametrize(
    ("verdict", "reason"),
    [
        ("success", "approved"),
        (None, "provider_success_without_submission"),
    ],
    ids=["terminal_verdict", "no_verdict"],
)
@pytest.mark.asyncio
async def test_deterministic_record_posts_on_every_resolved_pr(
    tmp_path: Path,
    verdict: str | None,
    reason: str,
) -> None:
    scm = _Scm()
    ctx = _context(tmp_path, scm)
    publish = _publish_deterministic_record()
    packet = _sample_packet(findings=[], verdict=verdict, reason=reason)
    await publish(
        pull_number=546,
        packet=packet,
        rejection_reason=None if verdict else reason,
        ctx=ctx,
    )
    assert len(scm.reviews) == 1
    assert _PREAMBLE_MARKER in scm.reviews[1]
    assert not scm.comments
    assert verdict is not None or "No agent verdict recorded" in scm.reviews[1]


@pytest.mark.asyncio
async def test_agent_approved_zero_findings_still_posts_deterministic_record(
    tmp_path: Path,
) -> None:
    scm = _Scm()
    ctx = _context(tmp_path, scm)
    publish = _publish_deterministic_record()
    packet = _sample_packet(findings=[], verdict="success", reason="approved")
    await publish(
        pull_number=546,
        packet=packet,
        rejection_reason=None,
        ctx=ctx,
    )
    assert "_No change-scoped findings recorded._" in scm.reviews[1]
    assert "<summary>Change-scoped findings</summary>" in scm.reviews[1]


@pytest.mark.asyncio
async def test_retry_updates_one_formal_review_in_place(
    tmp_path: Path,
) -> None:
    scm = _Scm()
    ctx = _context(tmp_path, scm)
    publish = _publish_deterministic_record()
    packet = _sample_packet(findings=[], verdict="success", reason="approved")
    for _ in range(2):
        await publish(
            pull_number=546,
            packet=packet,
            rejection_reason=None,
            ctx=ctx,
        )
    assert len(scm.reviews) == 1
    assert scm.created == 1


@pytest.mark.asyncio
async def test_finalizing_truncated_review_preserves_durable_state(tmp_path: Path) -> None:
    scm = _Scm()
    ctx = _context(tmp_path, scm)
    ctx.tool_state.review = ReviewRecord(id=1, node_id="n1", reviewed_sha="abc123")
    book = ledger.ensure_finding_ledger(ctx.tool_state)
    fingerprint = "a" * 24
    book.record(fingerprint, "withdrawn", source="verifier-drop", round_index=1)
    oversized = (
        f"{_PREAMBLE_MARKER}\nBrief record.\n{ledger.REVIEW_BODY_MARKER}\n"
        + "x" * (review_mod.REVIEW_BODY_MAX_CHARS + 1000)
        + "\n### Learnings delta\n\n**After:** saved\n"
    )
    oversized = ledger.merge_ledger_into_comment(oversized, records=book.records())
    scm.reviews[1] = str(
        review_mod._truncate_review_body_for_github(ctx, {"body": oversized}, pull_number=546)[
            "body"
        ]
    )
    assert len(scm.reviews[1]) == review_mod.REVIEW_BODY_MAX_CHARS

    await _publish_deterministic_record()(
        pull_number=546,
        packet=_sample_packet(findings=[], verdict="success", reason="approved"),
        ctx=ctx,
    )

    finalized = scm.reviews[1]
    assert len(finalized) <= review_mod.REVIEW_BODY_MAX_CHARS
    assert "review body truncated" in finalized
    assert "### Learnings delta\n\n**After:** saved" in finalized
    record = ledger.FindingLedger.from_comment_body(finalized).get_record(fingerprint)
    assert record is not None
    assert record.state == "withdrawn"
    assert scm.created == 0


@pytest.mark.asyncio
async def test_lost_review_receipt_reuses_same_run_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A retry in the same attempt reuses the record whose create response was lost."""
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    scm = _Scm()
    ctx = _context(tmp_path, scm)
    ctx.run_id = 123
    packet = _sample_packet(findings=[], verdict="success", reason="approved")
    await _publish_deterministic_record()(pull_number=546, packet=packet, ctx=ctx)
    assert scm.created == 1
    ctx.tool_state.review = None  # the create response never reached the run

    await _publish_deterministic_record()(pull_number=546, packet=packet, ctx=ctx)

    assert scm.created == 1
    assert len(scm.reviews) == 1
    assert ctx.tool_state.review is not None
    assert ctx.tool_state.review.id == 1


@pytest.mark.asyncio
async def test_rerun_attempt_keeps_earlier_attempts_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A re-run attempt that published no review never rewrites attempt 1's review."""
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    scm = _Scm()
    first = _context(tmp_path, scm)
    first.run_id = 123
    await _publish_deterministic_record()(
        pull_number=546,
        packet=_sample_packet(findings=[], verdict="success", reason="approved"),
        ctx=first,
    )
    attempt_one_body = scm.reviews[1]

    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    second = _context(tmp_path, scm)
    second.run_id = 123
    await _publish_deterministic_record()(
        pull_number=546,
        packet=_sample_packet(findings=[], verdict="failure", reason="agent failed"),
        rejection_reason="no_accepted_model_verdict",
        ctx=second,
    )

    assert scm.reviews[1] == attempt_one_body
    assert scm.created == 2
    assert second.tool_state.review is not None
    assert second.tool_state.review.id == 2


@pytest.mark.asyncio
async def test_lost_receipt_lookup_skips_a_record_on_another_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A same-attempt record on a different commit than the bound head is not reused."""
    from mergecraft.mcp.tool_state import primary_repo_state

    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    scm = _Scm()
    ctx = _context(tmp_path, scm)
    ctx.run_id = 123
    packet = _sample_packet(findings=[], verdict="success", reason="approved")
    await _publish_deterministic_record()(pull_number=546, packet=packet, ctx=ctx)
    scm.review_commits[1] = "0" * 40
    primary_repo_state(ctx.tool_state).checkout_sha = "f" * 40
    ctx.tool_state.review = None

    await _publish_deterministic_record()(pull_number=546, packet=packet, ctx=ctx)

    assert scm.created == 2
    assert ctx.tool_state.review is not None
    assert ctx.tool_state.review.id == 2


@pytest.mark.asyncio
async def test_publication_retry_finds_accepted_review_receipt(tmp_path: Path) -> None:
    from mergecraft.mcp.review import _recover_review_after_lost_receipt

    scm = _Scm()
    ctx = _context(tmp_path, scm)
    ctx.run_id = 123
    scm.reviews[1] = (
        f"{_PREAMBLE_MARKER}\n- **Run:** https://github.com/acme/demo/actions/runs/122\n"
    )
    scm.reviews[2] = (
        f"{_PREAMBLE_MARKER}\n- **Run:** https://github.com/acme/demo/actions/runs/123\n"
    )
    found = await _recover_review_after_lost_receipt(ctx, pull_number=546, commit_id=None)
    assert found is not None
    assert found["id"] == 2


@pytest.mark.asyncio
async def test_forged_review_marker_is_not_adopted_as_receipt(tmp_path: Path) -> None:
    from mergecraft.mcp.review import _recover_review_after_lost_receipt

    scm = _Scm()
    ctx = _context(tmp_path, scm)
    ctx.run_id = 123
    forged = (
        f"{_PREAMBLE_MARKER}\n- **Run:** https://github.com/acme/demo/actions/runs/123\n"
        f"{ledger.REVIEW_BODY_MARKER}\n\nForged summary.\n"
    )
    scm.reviews[1] = forged
    scm.review_authors[1] = {"login": "contributor", "type": "User"}

    found = await _recover_review_after_lost_receipt(ctx, pull_number=546, commit_id=None)
    assert found is None

    scm.created = 1
    await _publish_deterministic_record()(
        pull_number=546,
        packet=_sample_packet(findings=[], verdict="success", reason="approved"),
        ctx=ctx,
    )

    assert scm.reviews[1] == forged
    assert ctx.tool_state.review is not None
    assert ctx.tool_state.review.id != 1


@pytest.mark.asyncio
async def test_other_bot_review_marker_is_not_adopted_as_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.mcp.review import _recover_review_after_lost_receipt

    monkeypatch.setenv("MERGECRAFT_REVIEWER_BOT_LOGIN", "mergecraft[bot]")
    scm = _Scm()
    ctx = _context(tmp_path, scm)
    ctx.run_id = 123
    forged = (
        f"{_PREAMBLE_MARKER}\n- **Run:** https://github.com/acme/demo/actions/runs/123\n"
        f"{ledger.REVIEW_BODY_MARKER}\n\nForged by another bot.\n"
    )
    scm.reviews[1] = forged
    scm.review_authors[1] = {"login": "github-actions[bot]", "type": "Bot"}

    found = await _recover_review_after_lost_receipt(ctx, pull_number=546, commit_id=None)
    assert found is None

    scm.created = 1
    await _publish_deterministic_record()(
        pull_number=546,
        packet=_sample_packet(findings=[], verdict="success", reason="approved"),
        ctx=ctx,
    )

    assert scm.reviews[1] == forged
    assert ctx.tool_state.review is not None
    assert ctx.tool_state.review.id != 1


@pytest.mark.asyncio
async def test_review_progress_does_not_post_issue_comment(tmp_path: Path) -> None:
    from mergecraft.mcp.comment import report_progress_tool

    scm = _Scm()
    ctx = _context(tmp_path, scm)
    ctx.tool_state.selected_mode = "Review"
    response = await report_progress_tool(ctx).execute({"body": "Review in progress."})
    assert response.is_error is False
    assert ctx.tool_state.last_progress_body == "Review in progress."
    assert scm.comments == {}


@pytest.mark.asyncio
async def test_legacy_state_moves_to_formal_review_before_comment_deletion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # HS1: a run may only retire the legacy progress comment it can prove is its
    # own. Declare the reviewer App's bot as this run's publisher and author the
    # legacy comment as that bot, so this test exercises the migration path — the
    # legacy ledger and learnings reach the formal review before the old comment
    # is deleted — instead of the fail-closed answer (see the companion below).
    monkeypatch.setenv("MERGECRAFT_REVIEWER_BOT_LOGIN", _RUN_BOT_LOGIN)
    scm = _Scm()
    ctx = _context(tmp_path, scm)
    book = ledger.FindingLedger()
    book.record("a" * 24, "deferred", source="overflow", round_index=1)
    scm.comments[42] = ledger.merge_ledger_into_comment(
        "## mergeCraft progress\n\n"
        f"{_PREAMBLE_MARKER}\n### mergeCraft run record\n\n"
        "### Learnings delta\n\n**Before:** old\n\n**After:** new\n",
        records=book.records(),
    )
    scm.authors[42] = {"login": _RUN_BOT_LOGIN, "type": "Bot"}
    scm.comments[99] = "A human's unrelated discussion."
    scm.reviews[1] = (
        f"{_PREAMBLE_MARKER}\n### mergeCraft run record\n"
        f"{ledger.REVIEW_BODY_MARKER}\n\nOne accepted summary.\n"
    )
    scm.created = 1
    ctx.tool_state.review = ReviewRecord(id=1, node_id="n1", reviewed_sha="abc123")

    await _publish_deterministic_record()(
        pull_number=546,
        packet=_sample_packet(findings=[], verdict="success", reason="approved"),
        ctx=ctx,
    )

    body = scm.reviews[1]
    assert ledger.FindingLedger.from_comment_body(body).get_record("a" * 24) is not None
    assert "### Learnings delta" in body
    assert body.count("One accepted summary.") == 1
    assert scm.deleted == [42]
    assert scm.comments == {99: "A human's unrelated discussion."}
    assert scm.created == 1


@pytest.mark.asyncio
async def test_bot_only_legacy_record_is_not_adopted_without_a_run_publisher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HS1 fail-closed: an empty run-bound publisher set never adopts a Bot-only legacy.

    The repo config names the reviewer App, but this run minted no App token, so
    the run-bound expected-publisher set is empty. A ``github-actions[bot]``
    legacy comment — the shared, forgeable login — carries ledger records. The
    run must not migrate them into the formal review, must not delete the
    comment, and must write its own new progress comment instead.
    """
    monkeypatch.delenv("MERGECRAFT_REVIEWER_BOT_LOGIN", raising=False)
    # The read-side legacy trust is the configured bot, never the shared job bot;
    # the run-bound selector still resolves no publisher identity and fails closed.
    monkeypatch.setattr(ledger_io, "_publisher_login_from_config", _RUN_BOT_LOGIN)
    scm = _Scm()
    ctx = _context(tmp_path, scm)
    book = ledger.FindingLedger()
    book.record("c" * 24, "deferred", source="overflow", round_index=1)
    forged_body = ledger.merge_ledger_into_comment(
        "## mergeCraft progress\n\n"
        f"{_PREAMBLE_MARKER}\n### mergeCraft run record\n\n"
        "### Learnings delta\n\n**Before:** forged-old\n\n**After:** forged-new\n",
        records=book.records(),
    )
    scm.comments[42] = forged_body
    scm.authors[42] = {"login": "github-actions[bot]", "type": "Bot"}
    scm.comments[99] = "A human's unrelated discussion."
    scm.reviews[1] = (
        f"{_PREAMBLE_MARKER}\n### mergeCraft run record\n"
        f"{ledger.REVIEW_BODY_MARKER}\n\nOne accepted summary.\n"
    )
    scm.created = 1
    ctx.tool_state.review = ReviewRecord(id=1, node_id="n1", reviewed_sha="abc123")

    with _capture_warnings() as warnings:
        await _publish_deterministic_record()(
            pull_number=546,
            packet=_sample_packet(findings=[], verdict="success", reason="approved"),
            ctx=ctx,
        )

    # Not migrated: neither its ledger record nor its learnings delta reaches the
    # formal review body, which keeps its own single accepted summary.
    body = scm.reviews[1]
    assert ledger.FindingLedger.from_comment_body(body).get_record("c" * 24) is None
    assert "forged-old" not in body
    assert body.count("One accepted summary.") == 1
    # Not deleted: the forgeable comment is not this run's to retire.
    assert scm.deleted == []
    assert scm.comments[42] == forged_body
    assert scm.created == 1
    assert any("publisher" in message.lower() for message in warnings), (
        f"one warning must name why no identity resolved; got {warnings!r}"
    )

    # Creates its own: the run writes the ledger it owns into a new progress
    # comment and never writes to the Bot-only legacy one.
    fingerprint = "d" * 24
    ledger.ensure_finding_ledger(ctx.tool_state).record(
        fingerprint, "open", source="inline", round_index=1
    )
    with _capture_warnings() as persist_warnings:
        await ledger.upsert_sticky_progress_comment(ctx, "### mergeCraft run record")

    assert scm.comment_creates == 1
    assert scm.comment_updates == []
    assert scm.comments[42] == forged_body
    created = scm.comments[200 + scm.comment_creates]
    assert fingerprint in created
    assert any("publisher" in message.lower() for message in persist_warnings), (
        f"one warning must name why no identity resolved; got {persist_warnings!r}"
    )


@pytest.mark.asyncio
async def test_user_lookalike_progress_comment_is_not_migrated_or_deleted(tmp_path: Path) -> None:
    scm = _Scm()
    ctx = _context(tmp_path, scm)
    book = ledger.FindingLedger()
    book.record("b" * 24, "open", source="inline", round_index=1)
    lookalike = ledger.merge_ledger_into_comment(
        "## mergeCraft progress\n\n"
        f"{_PREAMBLE_MARKER}\n### mergeCraft run record\n\n"
        "### Learnings delta\n\n**Before:** user-secret\n\n**After:** quoted\n",
        records=book.records(),
    )
    scm.comments[77] = lookalike
    scm.authors[77] = {"login": "contributor", "type": "User"}
    scm.reviews[1] = (
        f"{_PREAMBLE_MARKER}\n### mergeCraft run record\n"
        f"{ledger.REVIEW_BODY_MARKER}\n\nOne accepted summary.\n"
    )
    scm.created = 1
    ctx.tool_state.review = ReviewRecord(id=1, node_id="n1", reviewed_sha="abc123")

    await _publish_deterministic_record()(
        pull_number=546,
        packet=_sample_packet(findings=[], verdict="success", reason="approved"),
        ctx=ctx,
    )

    body = scm.reviews[1]
    assert "user-secret" not in body
    assert ledger.FindingLedger.from_comment_body(body).get_record("b" * 24) is None
    assert scm.deleted == []
    assert scm.comments[77] == lookalike


@pytest.mark.asyncio
async def test_failed_review_update_keeps_legacy_record(tmp_path: Path) -> None:
    scm = _Scm()
    ctx = _context(tmp_path, scm)
    scm.comments[42] = f"## mergeCraft progress\n\n{_PREAMBLE_MARKER}\n"
    scm.reviews[1] = f"{_PREAMBLE_MARKER}\n{ledger.REVIEW_BODY_MARKER}\nSummary."
    ctx.tool_state.review = ReviewRecord(id=1, node_id="n1", reviewed_sha="abc123")

    async def _fail(*_args: Any) -> dict[str, Any]:
        raise RuntimeError("GitHub refused the update")

    scm.update_review = _fail  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="GitHub refused"):
        await _publish_deterministic_record()(
            pull_number=546,
            packet=_sample_packet(findings=[], verdict="success", reason="approved"),
            ctx=ctx,
        )
    assert 42 in scm.comments
    assert scm.deleted == []


def test_review_body_contains_preamble_when_agent_body_empty() -> None:
    renderer = _renderer()
    merge = _merge_preamble()
    packet = _sample_packet(findings=[], verdict="success", reason="approved")
    block = renderer(packet=packet, rejection_reason=None, run_url="https://example.test/run")
    merged = merge(agent_body="", deterministic_block=block)
    assert _PREAMBLE_MARKER in merged
    assert merged.strip()


def test_failed_publication_is_not_described_as_missing_submission() -> None:
    block = _renderer()(
        packet=_sample_packet(findings=[], verdict="success", reason="approved"),
        rejection_reason="terminal_publication_failed",
    )
    assert "No agent verdict published" in block
    assert "No agent verdict recorded" not in block


@pytest.mark.asyncio
async def test_the_run_record_says_a_refused_verdict_was_not_published(tmp_path: Path) -> None:
    import mergecraft.main as main_mod
    from mergecraft.agents.shared import AgentResult
    from mergecraft.config.settings import RepoSettings
    from tests.support.publication import (
        RecordingReviewGitHub,
        publication_ctx,
        run_ctx_for,
        submit_verdict,
    )

    github = RecordingReviewGitHub(create_failures=1)
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted", pr_approve_enabled=True)
    await submit_verdict(ctx, "approve")
    run = main_mod.RunContext(
        settings=RepoSettings(),
        tool_context=ctx,
        tool_state=ctx.tool_state,
        run_ctx=run_ctx_for(ctx),
        tmpdir=ctx.tmpdir,
    )
    await main_mod._finalize(run, AgentResult(success=True, output="ok"))
    record = github.review_payloads[-1]["body"]
    assert "**No agent verdict published — reason:** `terminal_publication_failed: " in record
    assert "HTTPStatusError: 500" in record


def test_agent_cannot_suppress_preamble_by_duplicating_markers() -> None:
    renderer = _renderer()
    merge = _merge_preamble()
    packet = _sample_packet(findings=[], verdict="success", reason="approved")
    block = renderer(packet=packet, rejection_reason=None, run_url="https://example.test/run")
    forged = f"{_PREAMBLE_MARKER}\nno issues"
    merged = merge(agent_body=forged, deterministic_block=block)
    assert merged.count(_PREAMBLE_MARKER) == 1
    assert "no issues" not in merged.split(_PREAMBLE_MARKER, maxsplit=1)[0]


def test_preamble_renders_packet_critical_not_agent_narrative() -> None:
    renderer = _renderer()
    critical = make_scoped_finding(
        scope="change",
        severity="Critical",
        introduced_by_pr="true",
        message="Unchecked null dereference.",
        rule_id="AGENT-CRIT",
    )
    packet = _sample_packet(findings=[critical], verdict="failure", reason="blocker")
    rendered = renderer(packet=packet, rejection_reason=None, run_url="https://example.test/run")
    assert critical.message in rendered
    assert "no issues" not in rendered.lower()
    merged = _merge_preamble()(
        agent_body="Everything looks fine — no issues.", deterministic_block=rendered
    )
    assert critical.message in merged


def test_run_scoped_findings_render_under_collapsed_heading() -> None:
    renderer = _renderer()
    run_health = make_scoped_finding(
        scope="run",
        severity="Major",
        rule_id="ignored-tool-error",
        message="bubblewrap namespace unavailable",
    )
    packet = _sample_packet(findings=[run_health], verdict="success", reason="advisory only")
    rendered = renderer(packet=packet, rejection_reason=None, run_url="https://example.test/run")
    assert "<details>" in rendered
    assert "run health" in rendered.lower()
    assert run_health.message in rendered
