"""Cross-round finding ledger (RC4, RC5, D4-D6) - W3.1 RED suite."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, get_args

import pytest

if TYPE_CHECKING:
    from _pytest.monkeypatch import MonkeyPatch

from mergecraft.findings import ledger_io
from mergecraft.review_taxonomy import finding_fingerprint

_PATH = "src/app.py"
_PUBLISHED_BODY = "Missing timeout on the retry loop."
_DEFERRED_BODY = "Unchecked null dereference in handler."
_DROPPED_BODY = "False positive race claim."
_UNPUBLISHED_BODY = "Over-budget critical blocker."

_PUBLISHED_FP = finding_fingerprint(path=_PATH, body=_PUBLISHED_BODY)
_DEFERRED_FP = finding_fingerprint(path="src/deferred.py", body=_DEFERRED_BODY)
_DROPPED_FP = finding_fingerprint(path="src/dropped.py", body=_DROPPED_BODY)
_UNPUBLISHED_FP = finding_fingerprint(path="src/unpub.py", body=_UNPUBLISHED_BODY)

_LEDGER_MARKER_RE = re.compile(
    r"<!-- mergecraft-ledger:v[12]:([0-9a-f]+):([a-z-]+)(?::([^>]*?))? -->"
)


def _ledger_mod() -> Any:
    from mergecraft.findings import ledger

    return ledger


def _lifecycle_mod() -> Any:
    from mergecraft.findings import lifecycle

    return lifecycle


def _progress_comment_with_ledger(*, ledger_block: str) -> str:
    return f"## mergeCraft progress\n\nReview in progress.\n\n{ledger_block}\n"


def test_published_deferred_and_dropped_findings_all_enter_the_ledger() -> None:
    ledger = _ledger_mod()
    lifecycle = _lifecycle_mod()

    book = ledger.FindingLedger()
    book.record(
        _PUBLISHED_FP,
        "open",
        source="inline",
        round_index=1,
    )
    book.record(
        _DEFERRED_FP,
        "deferred",
        source="overflow",
        round_index=1,
    )
    book.record(
        _DROPPED_FP,
        "withdrawn",
        source="verifier-drop",
        round_index=1,
        reason="Judge refuted the cited code.",
    )

    states = {record.fingerprint: record.state for record in book.records()}
    assert states[_PUBLISHED_FP] == "open"
    assert states[_DEFERRED_FP] == "deferred"
    assert states[_DROPPED_FP] == "withdrawn"
    assert len(states) == 3
    checked_records = list(book.records())
    assert checked_records
    assert all(isinstance(record, lifecycle.LifecycleRecord) for record in checked_records)


def test_ledger_key_is_the_review_taxonomy_fingerprint() -> None:
    ledger = _ledger_mod()

    book = ledger.FindingLedger()
    taxonomy_fp = finding_fingerprint(path=_PATH, body=_PUBLISHED_BODY)
    book.record(taxonomy_fp, "open", source="inline", round_index=1)

    block = book.render_ledger_block()
    assert f"<!-- mergecraft-ledger:v2:{taxonomy_fp}:open:" in block
    assert taxonomy_fp == _PUBLISHED_FP
    assert ledger.LEDGER_MARKER_PREFIX == "<!-- mergecraft-ledger:v1:"


def test_remerge_v2_marked_body_yields_single_marker_per_fingerprint() -> None:
    ledger = _ledger_mod()

    book = ledger.FindingLedger()
    book.record(_DEFERRED_FP, "deferred", source="overflow", round_index=1)

    progress_body = "## mergeCraft progress\n\nReview published."
    first_merge = ledger.merge_ledger_into_comment(
        progress_body,
        records=book.records(),
    )
    assert first_merge.count(_DEFERRED_FP) == 1
    assert "Review published." in first_merge

    remerged = ledger.merge_ledger_into_comment(first_merge, records=book.records())
    assert remerged.count(_DEFERRED_FP) == 1
    assert remerged.count("<!-- mergecraft-ledger:v2:") == 1
    assert "Review published." in remerged


def test_ledger_round_trips_through_the_sticky_comment_html_block() -> None:
    ledger = _ledger_mod()

    book = ledger.FindingLedger()
    book.record(_DEFERRED_FP, "deferred", source="overflow", round_index=1)
    book.record(_UNPUBLISHED_FP, "unpublished", source="verification-budget", round_index=1)

    comment_body = ledger.merge_ledger_into_comment(
        _progress_comment_with_ledger(ledger_block=book.render_ledger_block()),
        records=book.records(),
    )
    assert _LEDGER_MARKER_RE.search(comment_body)

    restored = ledger.FindingLedger.from_comment_body(comment_body)
    restored_states = {record.fingerprint: record.state for record in restored.records()}
    assert restored_states[_DEFERRED_FP] == "deferred"
    assert restored_states[_UNPUBLISHED_FP] == "unpublished"


def test_ledger_survives_a_second_action_run_with_no_local_state() -> None:
    ledger = _ledger_mod()

    first_run = ledger.FindingLedger()
    first_run.record(_PUBLISHED_FP, "open", source="inline", round_index=1)
    first_run.record(_DEFERRED_FP, "deferred", source="overflow", round_index=1)

    persisted_body = ledger.merge_ledger_into_comment(
        "## mergeCraft progress\n\nRound 1 complete.\n",
        records=first_run.records(),
    )

    second_run = ledger.FindingLedger.from_comment_body(persisted_body)
    second_run.record(_DROPPED_FP, "withdrawn", source="verifier-drop", round_index=2)

    states = {record.fingerprint: record.state for record in second_run.records()}
    assert states[_PUBLISHED_FP] == "open"
    assert states[_DEFERRED_FP] == "deferred"
    assert states[_DROPPED_FP] == "withdrawn"
    assert len(second_run.records()) == 3


def test_ledger_records_over_budget_verifications_from_w2(tmp_path: Path) -> None:
    import mergecraft.agents.verifier as verifier
    from mergecraft.config.settings import load_repo_settings

    ledger = _ledger_mod()

    settings = load_repo_settings(root=tmp_path, load_learnings_files=False)
    review = settings.review
    budget = review.verification_budget if review.verification_budget != 0 else 0

    findings = [
        verifier.AgentFinding(
            path=f"src/critical{index:02d}.py",
            body=f"critical blocker {index}",
            severity="Critical",
        )
        for index in range(25)
    ]
    plan = verifier.plan_agent_verifications(findings, budget=budget)
    overflow_id = findings[24].identity()

    book = ledger.FindingLedger()
    ledger.record_over_budget_verifications(book, skipped_over_budget=plan.skipped_over_budget)

    states = {record.fingerprint: record.state for record in book.records()}
    assert overflow_id in states
    assert states[overflow_id] == "unpublished"


def test_ledger_never_files_a_github_issue(monkeypatch: MonkeyPatch) -> None:
    from mergecraft.findings.sweep import plan_carryover

    ledger = _ledger_mod()
    created: list[dict[str, Any]] = []

    from mergecraft.utils.github import GitHubClient

    class _RecordingClient(GitHubClient):
        async def graphql(
            self, query: str, variables: dict[str, Any] | None = None
        ) -> dict[str, Any]:
            return {
                "repository": {
                    "pullRequest": {
                        "reviewThreads": {"totalCount": 0, "nodes": []},
                    }
                }
            }

        async def list_issues(self, owner: str, repo: str, **kwargs: Any) -> list[dict[str, Any]]:
            return []

        async def create_issue(self, owner: str, repo: str, **kwargs: Any) -> dict[str, Any]:
            created.append(kwargs)
            return {"number": 1, "html_url": "https://github.com/o/r/issues/1"}

    book = ledger.FindingLedger()
    book.record(_DEFERRED_FP, "deferred", source="overflow", round_index=1)

    plan = asyncio.run(
        plan_carryover(
            _RecordingClient(token="test-token"),
            owner="o",
            repo="r",
            pull_number=7,
            publishers=frozenset({"reviewer[bot]"}),
            ledger_records=book.records(),
        )
    )

    assert plan.to_file == []
    assert created == []


def test_deferred_state_is_added_to_lifecycle_state_literal() -> None:
    lifecycle = _lifecycle_mod()

    states = set(get_args(lifecycle.LifecycleState))
    assert "deferred" in states
    assert "unpublished" in states

    enum_names = {
        name for name in dir(lifecycle) if name.endswith("State") and name != "LifecycleState"
    }
    assert enum_names == set()


def test_promotion_records_a_reason_and_timestamp() -> None:
    ledger = _ledger_mod()
    lifecycle = _lifecycle_mod()

    book = ledger.FindingLedger()
    book.record(_DEFERRED_FP, "deferred", source="overflow", round_index=1)

    promoted = book.promote(
        _DEFERRED_FP,
        reason="Incremental diff touched src/deferred.py.",
        recorded_at="2026-08-22T12:00:00Z",
    )

    assert isinstance(promoted, lifecycle.LifecycleRecord)
    assert promoted.fingerprint == _DEFERRED_FP
    assert promoted.state == "open"
    assert promoted.reason == "Incremental diff touched src/deferred.py."
    assert promoted.recorded_at == "2026-08-22T12:00:00Z"

    current = next(record for record in book.records() if record.fingerprint == _DEFERRED_FP)
    assert current.state == "open"
    assert current.reason == "Incremental diff touched src/deferred.py."
    assert current.recorded_at == "2026-08-22T12:00:00Z"


@pytest.mark.asyncio
async def test_hydrate_merges_pre_checkout_ledger_records(tmp_path: Path) -> None:
    """Pre-checkout ``ensure_finding_ledger`` records survive progress-comment hydrate."""
    from mergecraft.mcp.context import (
        PayloadEvent,
        RepoIdentity,
        ResolvedPayload,
        ToolContext,
    )
    from mergecraft.mcp.tool_state import ProgressComment, init_tool_state
    from mergecraft.modes import compute_modes
    from mergecraft.review_taxonomy import finding_fingerprint
    from mergecraft.utils.github import GitHubClient

    ledger = _ledger_mod()
    memory_fp = finding_fingerprint(path="src/memory.py", body="Pre-checkout inline record.")
    persisted_fp = _DEFERRED_FP

    persisted_book = ledger.FindingLedger()
    persisted_book.record(persisted_fp, "deferred", source="overflow", round_index=1)
    progress_body = ledger.merge_ledger_into_comment(
        "## mergeCraft progress\n\nRound 1 complete.\n",
        records=persisted_book.records(),
    )

    class _CommentClient(GitHubClient):
        async def get_issue_comment(
            self, owner: str, repo: str, comment_id: int, **kwargs: Any
        ) -> dict[str, Any]:
            assert comment_id == 42
            return {
                "body": progress_body,
                "user": {"login": "github-actions[bot]", "type": "Bot"},
            }

    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    pre_checkout = ledger.ensure_finding_ledger(state)
    pre_checkout.record(memory_fp, "open", source="inline", round_index=1)
    state.progress_comment = ProgressComment(id="42", type="issue")
    state.finding_ledger_loaded = False

    ctx = ToolContext(
        agent_id="claude",
        repo=RepoIdentity(owner="acme", name="demo"),
        payload=ResolvedPayload(event=PayloadEvent(trigger="pull_request")),
        github=_CommentClient(token="test-token"),
        github_installation_token="",
        git_token="",
        api_token="",
        modes=compute_modes("claude"),
        tool_state=state,
        mcp_server_url="",
        tmpdir=str(tmp_path),
        trust_tier="trusted",
    )

    hydrated = await ledger.hydrate_finding_ledger_from_progress_comment(ctx)

    states = {record.fingerprint: record.state for record in hydrated.records()}
    assert states[memory_fp] == "open"
    assert states[persisted_fp] == "deferred"
    assert len(states) == 2
    assert state.finding_ledger_loaded is True


@pytest.mark.asyncio
async def test_hydrate_collision_prefers_newer_recorded_at(tmp_path: Path) -> None:
    """When hydrate and in-memory share a fingerprint, keep the newer ``recorded_at``."""
    from mergecraft.mcp.context import (
        PayloadEvent,
        RepoIdentity,
        ResolvedPayload,
        ToolContext,
    )
    from mergecraft.mcp.tool_state import ProgressComment, init_tool_state
    from mergecraft.modes import compute_modes
    from mergecraft.review_taxonomy import finding_fingerprint
    from mergecraft.utils.github import GitHubClient

    ledger = _ledger_mod()
    collision_fp = finding_fingerprint(path="src/collision.py", body="Shared fingerprint row.")

    persisted_book = ledger.FindingLedger()
    persisted_book.record(
        collision_fp,
        "deferred",
        source="overflow",
        round_index=1,
        recorded_at="2026-08-20T10:00:00Z",
    )
    progress_body = ledger.merge_ledger_into_comment(
        "## mergeCraft progress\n\nRound 1 complete.\n",
        records=persisted_book.records(),
    )

    class _CommentClient(GitHubClient):
        async def get_issue_comment(
            self, owner: str, repo: str, comment_id: int, **kwargs: Any
        ) -> dict[str, Any]:
            assert comment_id == 42
            return {
                "body": progress_body,
                "user": {"login": "github-actions[bot]", "type": "Bot"},
            }

    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    pre_checkout = ledger.ensure_finding_ledger(state)
    pre_checkout.record(
        collision_fp,
        "open",
        source="inline",
        round_index=2,
        recorded_at="2026-08-22T12:00:00Z",
    )
    state.progress_comment = ProgressComment(id="42", type="issue")
    state.finding_ledger_loaded = False

    ctx = ToolContext(
        agent_id="claude",
        repo=RepoIdentity(owner="acme", name="demo"),
        payload=ResolvedPayload(event=PayloadEvent(trigger="pull_request")),
        github=_CommentClient(token="test-token"),
        github_installation_token="",
        git_token="",
        api_token="",
        modes=compute_modes("claude"),
        tool_state=state,
        mcp_server_url="",
        tmpdir=str(tmp_path),
        trust_tier="trusted",
    )

    hydrated = await ledger.hydrate_finding_ledger_from_progress_comment(ctx)

    record = next(row for row in hydrated.records() if row.fingerprint == collision_fp)
    assert record.state == "open"
    assert record.recorded_at == "2026-08-22T12:00:00Z"
    assert record.round_index == 2


@pytest.mark.asyncio
async def test_fetch_sticky_progress_comment_body_prefers_ledger_on_later_page() -> None:
    """Hydration scans all pages and prefers ledger markers over stale progress."""
    ledger = _ledger_mod()

    persisted_book = ledger.FindingLedger()
    persisted_book.record(_DEFERRED_FP, "deferred", source="overflow", round_index=1)
    ledger_body = ledger.merge_ledger_into_comment(
        "## mergeCraft progress\n\nRound 2 complete.\n",
        records=persisted_book.records(),
    )
    stale_progress_body = "## mergeCraft progress\n\nRound 1 complete.\n"

    class _Scm:
        async def list_issue_comments(
            self,
            owner: str,
            repo: str,
            issue_number: int,
            *,
            params: dict[str, object] | None = None,
        ) -> list[dict[str, object]]:
            page = (params or {}).get("page", 1)
            assert isinstance(page, int)
            if page == 1:
                filler = [
                    {
                        "id": index,
                        "body": f"noise {index}",
                        "user": {"login": "github-actions[bot]", "type": "Bot"},
                    }
                    for index in range(98)
                ]
                return [
                    *filler,
                    {
                        "id": 99,
                        "body": stale_progress_body,
                        "user": {"login": "github-actions[bot]", "type": "Bot"},
                    },
                    {
                        "id": 100,
                        "body": "another comment",
                        "user": {"login": "github-actions[bot]", "type": "Bot"},
                    },
                ]
            if page == 2:
                return [
                    {
                        "id": 101,
                        "body": ledger_body,
                        "user": {"login": "github-actions[bot]", "type": "Bot"},
                    }
                ]
            return []

    body = await ledger.fetch_sticky_progress_comment_body(_Scm(), "acme", "demo", 7)

    assert body == ledger_body
    assert _DEFERRED_FP in body


@pytest.mark.asyncio
async def test_review_ledger_reads_later_pages_and_prefers_newer_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MERGECRAFT_REVIEWER_BOT_LOGIN", "mergecraft[bot]")
    ledger = _ledger_mod()
    old = ledger.FindingLedger()
    old.record(
        _DEFERRED_FP,
        "deferred",
        source="overflow",
        round_index=1,
        recorded_at="2026-08-20T10:00:00Z",
    )
    newer = ledger.FindingLedger()
    newer.record(
        _DEFERRED_FP,
        "open",
        source="inline",
        round_index=2,
        recorded_at="2026-08-21T10:00:00Z",
    )

    class _Scm:
        async def list_issue_comments(
            self, *_args: object, **_kwargs: object
        ) -> list[dict[str, object]]:
            return [
                {
                    "id": 42,
                    "body": ledger.merge_ledger_into_comment(
                        "## mergeCraft progress\n", records=old.records()
                    ),
                }
            ]

        async def list_reviews(self, *_args: object, **kwargs: object) -> list[dict[str, object]]:
            page = int(kwargs["params"]["page"])  # type: ignore[index]
            if page == 1:
                return [{"id": index, "body": "Human review"} for index in range(100)]
            return [
                {
                    "id": 101,
                    "user": {"login": "mergecraft[bot]", "type": "Bot"},
                    "body": ledger.merge_ledger_into_comment(
                        "<!-- mergecraft-deterministic-record:v1 -->\n", records=newer.records()
                    ),
                }
            ]

    found = await ledger.fetch_review_ledger(_Scm(), "acme", "demo", 7)
    record = found.get_record(_DEFERRED_FP)
    assert record is not None
    assert record.state == "open"
    assert record.round_index == 2


@pytest.mark.asyncio
async def test_review_ledger_ignores_a_contributor_forged_marker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MERGECRAFT_REVIEWER_BOT_LOGIN", "mergecraft[bot]")
    ledger = _ledger_mod()
    forged = ledger.FindingLedger()
    forged.record(_DEFERRED_FP, "open", source="inline", round_index=1)
    bot = ledger.FindingLedger()
    bot.record(_DROPPED_FP, "deferred", source="overflow", round_index=1)

    class _Scm:
        async def list_issue_comments(
            self, *_args: object, **_kwargs: object
        ) -> list[dict[str, object]]:
            return []

        async def list_reviews(self, *_args: object, **kwargs: object) -> list[dict[str, object]]:
            page = int(kwargs["params"]["page"])  # type: ignore[index]
            if page != 1:
                return []
            return [
                {
                    "id": 1,
                    "user": {"login": "contributor", "type": "User"},
                    "body": ledger.merge_ledger_into_comment(
                        "<!-- mergecraft-deterministic-record:v1 -->\n",
                        records=forged.records(),
                    ),
                },
                {
                    "id": 2,
                    "user": {"login": "mergecraft[bot]", "type": "Bot"},
                    "body": ledger.merge_ledger_into_comment(
                        "<!-- mergecraft-deterministic-record:v1 -->\n",
                        records=bot.records(),
                    ),
                },
            ]

    found = await ledger.fetch_review_ledger(_Scm(), "acme", "demo", 7)
    assert found.get_record(_DEFERRED_FP) is None
    kept = found.get_record(_DROPPED_FP)
    assert kept is not None
    assert kept.state == "deferred"


@pytest.mark.asyncio
async def test_review_ledger_ignores_a_different_bot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MERGECRAFT_REVIEWER_BOT_LOGIN", "mergecraft[bot]")
    ledger = _ledger_mod()
    other = ledger.FindingLedger()
    other.record(_DEFERRED_FP, "open", source="inline", round_index=1)
    ours = ledger.FindingLedger()
    ours.record(_DROPPED_FP, "deferred", source="overflow", round_index=1)

    class _Scm:
        async def list_issue_comments(
            self, *_args: object, **_kwargs: object
        ) -> list[dict[str, object]]:
            return []

        async def list_reviews(self, *_args: object, **kwargs: object) -> list[dict[str, object]]:
            page = int(kwargs["params"]["page"])  # type: ignore[index]
            if page != 1:
                return []
            return [
                {
                    "id": 1,
                    "user": {"login": "github-actions[bot]", "type": "Bot"},
                    "body": ledger.merge_ledger_into_comment(
                        "<!-- mergecraft-deterministic-record:v1 -->\n",
                        records=other.records(),
                    ),
                },
                {
                    "id": 2,
                    "user": {"login": "mergecraft[bot]", "type": "Bot"},
                    "body": ledger.merge_ledger_into_comment(
                        "<!-- mergecraft-deterministic-record:v1 -->\n",
                        records=ours.records(),
                    ),
                },
            ]

    found = await ledger.fetch_review_ledger(_Scm(), "acme", "demo", 7)
    assert found.get_record(_DEFERRED_FP) is None
    kept = found.get_record(_DROPPED_FP)
    assert kept is not None
    assert kept.state == "deferred"


@pytest.mark.asyncio
async def test_review_ledger_reads_app_reviews_from_repo_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CLI and carryover have no Action env; repo config names the publisher."""
    monkeypatch.delenv("MERGECRAFT_REVIEWER_BOT_LOGIN", raising=False)
    ledger = _ledger_mod()
    monkeypatch.setattr(ledger_io, "_publisher_login_from_config", None)
    monkeypatch.setattr(ledger_io, "_publisher_login_from_repo_config", lambda: "mergecraft[bot]")
    other = ledger.FindingLedger()
    other.record(_DEFERRED_FP, "open", source="inline", round_index=1)
    ours = ledger.FindingLedger()
    ours.record(_DROPPED_FP, "deferred", source="overflow", round_index=1)

    class _Scm:
        async def list_issue_comments(
            self, *_args: object, **_kwargs: object
        ) -> list[dict[str, object]]:
            return []

        async def list_reviews(self, *_args: object, **kwargs: object) -> list[dict[str, object]]:
            page = int(kwargs["params"]["page"])  # type: ignore[index]
            if page != 1:
                return []
            return [
                {
                    "id": 1,
                    "user": {"login": "github-actions[bot]", "type": "Bot"},
                    "body": ledger.merge_ledger_into_comment(
                        "<!-- mergecraft-deterministic-record:v1 -->\n",
                        records=other.records(),
                    ),
                },
                {
                    "id": 2,
                    "user": {"login": "mergecraft[bot]", "type": "Bot"},
                    "body": ledger.merge_ledger_into_comment(
                        "<!-- mergecraft-deterministic-record:v1 -->\n",
                        records=ours.records(),
                    ),
                },
            ]

    found = await ledger.fetch_review_ledger(_Scm(), "acme", "demo", 7)
    assert found.get_record(_DEFERRED_FP) is None
    kept = found.get_record(_DROPPED_FP)
    assert kept is not None
    assert kept.state == "deferred"


@pytest.mark.asyncio
async def test_review_ledger_derives_app_login_from_approval_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Read-side ledger uses the mergecraft-approval check's app slug."""
    monkeypatch.delenv("MERGECRAFT_REVIEWER_BOT_LOGIN", raising=False)
    ledger = _ledger_mod()
    monkeypatch.setattr(ledger_io, "_publisher_login_from_config", "")
    other = ledger.FindingLedger()
    other.record(_DEFERRED_FP, "open", source="inline", round_index=1)
    ours = ledger.FindingLedger()
    ours.record(_DROPPED_FP, "deferred", source="overflow", round_index=1)

    class _Scm:
        async def list_issue_comments(
            self, *_args: object, **_kwargs: object
        ) -> list[dict[str, object]]:
            return []

        async def get_pull(self, *_args: object, **_kwargs: object) -> dict[str, object]:
            return {"head": {"sha": "abc123"}}

        async def list_check_runs_for_ref(
            self, *_args: object, **_kwargs: object
        ) -> dict[str, object]:
            return {
                "check_runs": [
                    {"name": "mergecraft-approval", "app": {"slug": "mergecraft"}},
                    {"name": "other", "app": {"slug": "stranger"}},
                ]
            }

        async def list_reviews(self, *_args: object, **kwargs: object) -> list[dict[str, object]]:
            page = int(kwargs["params"]["page"])  # type: ignore[index]
            if page != 1:
                return []
            return [
                {
                    "id": 1,
                    "user": {"login": "github-actions[bot]", "type": "Bot"},
                    "body": ledger.merge_ledger_into_comment(
                        "<!-- mergecraft-deterministic-record:v1 -->\n",
                        records=other.records(),
                    ),
                },
                {
                    "id": 2,
                    "user": {"login": "mergecraft[bot]", "type": "Bot"},
                    "body": ledger.merge_ledger_into_comment(
                        "<!-- mergecraft-deterministic-record:v1 -->\n",
                        records=ours.records(),
                    ),
                },
            ]

    found = await ledger.fetch_review_ledger(_Scm(), "acme", "demo", 7)
    assert found.get_record(_DEFERRED_FP) is None
    kept = found.get_record(_DROPPED_FP)
    assert kept is not None
    assert kept.state == "deferred"


@pytest.mark.asyncio
async def test_publisher_derivation_uses_the_real_check_run_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``check_name=`` is not a GitHubClient.get parameter; the real client must not raise."""
    from mergecraft.scm.github import GitHubScmAdapter
    from mergecraft.utils.github import GitHubClient

    monkeypatch.delenv("MERGECRAFT_REVIEWER_BOT_LOGIN", raising=False)
    ledger = _ledger_mod()
    monkeypatch.setattr(ledger_io, "_publisher_login_from_config", "")
    ours = ledger.FindingLedger()
    ours.record(_DROPPED_FP, "deferred", source="overflow", round_index=1)
    body = ledger.merge_ledger_into_comment(
        "<!-- mergecraft-deterministic-record:v1 -->\n",
        records=ours.records(),
    )
    client = GitHubClient(token="test")

    async def _get(
        path: str,
        *,
        params: dict[str, object] | None = None,
        json: object = None,
        headers: dict[str, str] | None = None,
    ) -> object:
        del params, json, headers
        if path.endswith("/pulls/7"):
            return {"head": {"sha": "abc123"}}
        if path.endswith("/check-runs"):
            return {
                "total_count": 1,
                "check_runs": [{"name": "mergecraft-approval", "app": {"slug": "mergecraft"}}],
            }
        if path.endswith("/reviews"):
            return [{"id": 2, "user": {"login": "mergecraft[bot]", "type": "Bot"}, "body": body}]
        return []

    client.get = _get  # type: ignore[method-assign]
    try:
        found = await ledger.fetch_review_ledger(GitHubScmAdapter(client), "acme", "demo", 7)
    finally:
        await client.aclose()
    kept = found.get_record(_DROPPED_FP)
    assert kept is not None
    assert kept.state == "deferred"


def test_carryover_workflow_exports_the_publisher_login() -> None:
    text = Path(".github/workflows/findings-carryover.yml").read_text(encoding="utf-8")
    assert "MERGECRAFT_REVIEWER_BOT_LOGIN" in text
    assert "steps.app_token.outputs.app-slug" in text


def test_repo_config_stores_reviewer_bot_login(tmp_path: Path) -> None:
    from mergecraft.config.settings import load_repo_settings

    config = tmp_path / "config.yaml"
    config.write_text("reviewerBotLogin: mergecraft[bot]\n", encoding="utf-8")
    settings = load_repo_settings(config, root=tmp_path, load_learnings_files=False)
    assert settings.reviewer_bot_login == "mergecraft[bot]"


def test_record_deferred_from_analyzer_run_skips_withdrawn() -> None:
    """Deferred overflow rows are not stamped when the fingerprint was withdrawn."""
    from mergecraft.mcp.tool_state import AnalyzerRunState, init_tool_state

    ledger = _ledger_mod()
    state = init_tool_state(owner="acme", name="demo", dir="/tmp/demo")
    state.withdrawn_fingerprints.add(_DROPPED_FP)

    run_state = AnalyzerRunState(
        deferred_findings=[
            {"fingerprint": _DEFERRED_FP, "path": "src/deferred.py"},
            {"fingerprint": _DROPPED_FP, "path": "src/dropped.py"},
        ],
    )

    ledger.record_deferred_from_analyzer_run(state, run_state)

    book = ledger.ensure_finding_ledger(state)
    states = {record.fingerprint: record.state for record in book.records()}
    assert states == {_DEFERRED_FP: "deferred"}


# --------------------------------------------------------------------------- #
# AN4.4a — an out-of-root SARIF row must key the ledger stably. The path is
# kept verbatim (AN4.2), so the same document yields the same fingerprint on
# every run; a basename-collapse would key a different, unrelated file.
# --------------------------------------------------------------------------- #

_OUTSIDE_REPO_ROOT_LABEL = "outside repository root"
_ACTIONLINT_MANIFEST = Path("tests/analyzers/fixtures/manifests/valid-actionlint.yaml")


def _sarif_document(uri: str) -> str:
    """One-result SARIF document locating a finding at ``uri``."""
    return json.dumps(
        {
            "version": "2.1.0",
            "runs": [
                {
                    "tool": {"driver": {"name": "actionlint"}},
                    "results": [
                        {
                            "ruleId": "syntax-check",
                            "level": "warning",
                            "message": {"text": "out-of-root ledger fixture"},
                            "locations": [
                                {
                                    "physicalLocation": {
                                        "artifactLocation": {"uri": uri},
                                        "region": {"startLine": 3},
                                    }
                                }
                            ],
                        }
                    ],
                }
            ],
        }
    )


@pytest.mark.parametrize(
    ("uri", "expected_path"),
    [
        (
            "/home/runner/work/mergeCraft/mergeCraft/README",
            "/home/runner/work/mergeCraft/mergeCraft/README",
        ),
        ("file:///etc/README", "file:///etc/README"),
    ],
)
def test_out_of_root_sarif_row_keys_the_ledger_stably(
    uri: str, expected_path: str, tmp_path: Path
) -> None:
    """AN4.4a: two parses of one out-of-root SARIF yield the same ledger key.

    The path is kept verbatim (AN4.2), so the review-taxonomy fingerprint —
    the ledger key — is deterministic. A basename-collapse would instead key
    the real, unrelated ``README`` at the repo root.
    """
    import mergecraft.analyzers.manifest as manifest
    import mergecraft.analyzers.parsers.sarif as sarif

    m = manifest.load_manifest_file(_ACTIONLINT_MANIFEST)

    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    # A real file whose basename matches the out-of-root URI: a resolver that
    # collapsed to a basename would key this row instead.
    (repo_root / "README").write_text("a real file at the repo root\n", encoding="utf-8")

    raw = _sarif_document(uri)
    first = sarif.parse_sarif(raw, manifest=m, repo_root=repo_root)
    second = sarif.parse_sarif(raw, manifest=m, repo_root=repo_root)

    assert len(first) == 1
    assert len(second) == 1
    # Verbatim path — never shortened to the root's real "README".
    assert first[0].path == expected_path
    assert first[0].path != "README"
    # AN4.2 label travels with the row in both runs.
    assert any(_OUTSIDE_REPO_ROOT_LABEL in line for line in first[0].evidence)
    assert any(_OUTSIDE_REPO_ROOT_LABEL in line for line in second[0].evidence)
    # Deterministic ledger key, anchored to the verbatim path.
    assert first[0].fingerprint == second[0].fingerprint
    assert first[0].fingerprint == finding_fingerprint(path=expected_path, body=first[0].message)
    assert second[0].fingerprint == finding_fingerprint(path=second[0].path, body=second[0].message)
