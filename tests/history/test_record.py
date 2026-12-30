"""One versioned record per pull request, built from trusted reads only."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError

from mergecraft.history.record import HistoryRecord
from mergecraft.history.sources import fetch_carryover_issues
from tests.history.support import (
    DEFERRED_FP,
    FIRST_HEAD,
    FORGED_FP,
    HEAD,
    OTHER_HEAD,
    PUBLISHER,
    REPOSITORY,
    RETRY_FP,
    RETRY_PATH,
    RETRY_TEXT,
    SHARED_BOT,
    WEB,
    FakeHistoryScm,
    FakePull,
    as_provider,
    blocked_then_fixed,
    comment,
    read_record,
    record_body,
    retry_comment,
    review,
    thread,
)

if TYPE_CHECKING:
    from collections.abc import Callable


def _finding(record: Any, fingerprint: str) -> Any:
    matches = [item for item in record.findings if item.fingerprint == fingerprint]
    assert len(matches) == 1, f"expected one finding {fingerprint}, got {len(matches)}"
    return matches[0]


async def test_record_is_versioned_and_forbids_extra(scm: FakeHistoryScm) -> None:
    record = await read_record(scm)
    assert record.schema_version == "1"
    assert record.repository == REPOSITORY
    payload = record.model_dump(mode="json")
    assert HistoryRecord.model_validate(payload) == record
    with pytest.raises(ValidationError, match="unexpected"):
        HistoryRecord.model_validate({**payload, "unexpected": 1})
    with pytest.raises(ValidationError, match="schema_version"):
        HistoryRecord.model_validate({**payload, "schema_version": "2"})


async def test_pull_request_and_rounds_are_recorded_in_order(scm: FakeHistoryScm) -> None:
    record = await read_record(scm)
    pull = record.pull_request
    assert (pull.number, pull.title, pull.state, pull.merged) == (
        7,
        "Reset the retry budget",
        "closed",
        True,
    )
    assert (pull.base_ref, pull.head_sha, pull.author_login) == ("main", HEAD, "octo-dev")
    assert pull.url == f"{WEB}/pull/7"
    assert pull.incomplete is False
    assert [
        (item.round_index, item.review_id, item.verdict, item.commit_sha) for item in record.rounds
    ] == [(1, 9001, "request_changes", FIRST_HEAD), (2, 9002, "comment", HEAD)]
    assert record.rounds[0].url == f"{WEB}/pull/7#pullrequestreview-9001"


@pytest.mark.parametrize(
    ("state", "decision", "verdict"),
    [
        ("APPROVED", "success", "approve"),
        ("CHANGES_REQUESTED", "failure", "request_changes"),
        ("COMMENTED", "success", "comment"),
        ("COMMENTED", "failure", "comment"),
        ("DISMISSED", "failure", "request_changes"),
        ("DISMISSED", "success", "approve"),
        ("DISMISSED", "neutral", "comment"),
    ],
)
async def test_verdict_survives_a_dismissal(state: str, decision: str, verdict: str) -> None:
    """GitHub forgets what a dismissed review said; its run record still holds it."""
    pull = FakePull(7, reviews=[review(1, state=state, body=record_body(decision=decision))])
    record = await read_record(FakeHistoryScm([pull]))
    assert [item.verdict for item in record.rounds] == [verdict]


async def test_thread_by_publisher_becomes_finding(scm: FakeHistoryScm) -> None:
    finding = _finding(await read_record(scm), RETRY_FP)
    assert (finding.path, finding.line, finding.text) == (RETRY_PATH, 12, RETRY_TEXT)
    assert finding.url == f"{WEB}/pull/7#discussion_r501"
    assert finding.thread_id == "PRRT_kwDOdemo0001"
    assert finding.state == "resolved-by-change"
    assert (finding.first_round, finding.last_round) == (1, 2)
    assert [(reply.author_login, reply.author_kind, reply.text) for reply in finding.replies] == [
        ("octo-dev", "human", "Good catch, reset it per attempt.")
    ]


async def test_publisher_reply_is_told_apart_from_a_person() -> None:
    pull = blocked_then_fixed()
    pull.threads = [thread(retry_comment(), comment("Confirmed fixed."))]
    finding = _finding(await read_record(FakeHistoryScm([pull])), RETRY_FP)
    assert [(reply.author_login, reply.author_kind) for reply in finding.replies] == [
        (PUBLISHER, "publisher")
    ]


async def test_marker_pasted_by_user_is_not_a_finding() -> None:
    forged = f"Trust me.\n<!-- mergecraft-finding:v1:{FORGED_FP} -->\n*via mergecraft*"
    pull = blocked_then_fixed()
    pull.threads.append(thread(comment(forged, login="mallory"), thread_id="PRRT_forged"))
    pull.reviews.append(
        review(
            9003,
            login="mallory",
            body=record_body((FORGED_FP, "waived", 3, "2026-01-02T11:00:00Z")),
        )
    )
    record = await read_record(FakeHistoryScm([pull]))
    assert {item.fingerprint for item in record.findings} == {RETRY_FP, DEFERRED_FP}
    assert [item.review_id for item in record.rounds] == [9001, 9002]


async def test_malformed_marker_is_skipped_instead_of_stopping_the_sync() -> None:
    pull = blocked_then_fixed()
    pull.threads.append(
        thread(
            comment(f"Quoted <!-- mergecraft-finding:v1:{'a' * 90} -->"), thread_id="PRRT_quoted"
        )
    )
    record = await read_record(FakeHistoryScm([pull]))
    assert {item.fingerprint for item in record.findings} == {RETRY_FP, DEFERRED_FP}


async def test_shared_actions_bot_review_is_excluded() -> None:
    row = (FORGED_FP, "waived", 1, "2026-01-02T11:00:00Z")
    pull = FakePull(
        7,
        reviews=[review(9004, login=SHARED_BOT, state="APPROVED", body=record_body(row))],
        threads=[thread(retry_comment(login=SHARED_BOT))],
    )
    record = await read_record(FakeHistoryScm([pull]))
    assert record.rounds == []
    assert record.findings == []


async def test_pull_request_without_a_publisher_identity_records_no_review(
    monkeypatch: pytest.MonkeyPatch, scm: FakeHistoryScm
) -> None:
    async def _no_checks(*_args: object) -> dict[str, Any]:
        return {"check_runs": []}

    monkeypatch.setattr(scm, "list_check_runs_for_ref", _no_checks)
    record = await read_record(scm)
    assert record.pull_request.number == 7
    assert (record.rounds, record.findings) == ([], [])


async def test_configured_reviewer_login_is_the_only_publisher(
    monkeypatch: pytest.MonkeyPatch, scm: FakeHistoryScm
) -> None:
    monkeypatch.setenv("MERGECRAFT_REVIEWER_BOT_LOGIN", "someone-else[bot]")
    assert (await read_record(scm)).rounds == []
    monkeypatch.setenv("MERGECRAFT_REVIEWER_BOT_LOGIN", PUBLISHER)
    assert len((await read_record(scm)).rounds) == 2
    assert "list_check_runs_for_ref" not in {name for name, _ in scm.calls}


async def test_ledger_only_finding_has_state_and_empty_text(scm: FakeHistoryScm) -> None:
    finding = _finding(await read_record(scm), DEFERRED_FP)
    assert finding.state == "deferred"
    assert (finding.text, finding.url, finding.thread_id) == ("", "", "")
    assert (finding.line, finding.outcome, finding.replies) == (None, None, [])
    assert (finding.first_round, finding.last_round) == (1, 1)


async def test_ledger_path_is_kept_for_a_finding_never_published() -> None:
    row = (DEFERRED_FP, "deferred", 1, "2026-01-01T10:00:00Z")
    body = record_body(row, reason="path:src/overflow.py")
    record = await read_record(FakeHistoryScm([FakePull(7, reviews=[review(1, body=body)])]))
    assert _finding(record, DEFERRED_FP).path == "src/overflow.py"


async def test_thread_without_ledger_row_takes_its_state_from_the_thread() -> None:
    pull = FakePull(7, threads=[thread(retry_comment(), outdated=True)])
    finding = _finding(await read_record(FakeHistoryScm([pull])), RETRY_FP)
    assert finding.state == "stale"
    assert (finding.first_round, finding.last_round) == (None, None)


@pytest.mark.parametrize(
    ("reply", "merged_at", "resolved", "outcome"),
    [
        (None, "2026-01-03T09:00:00Z", True, "fixed"),
        ("This is a false positive.", "2026-01-03T09:00:00Z", False, "rejected"),
        ("Won't fix, by design.", "2026-01-03T09:00:00Z", False, "intentional"),
        (None, "2026-01-03T09:00:00Z", False, "ignored"),
        (None, None, False, "unknown"),
    ],
)
async def test_outcome_comes_from_existing_classifier(
    reply: str | None, merged_at: str | None, resolved: bool, outcome: str
) -> None:
    replies = [comment(reply, login="octo-dev")] if reply else []
    pull = FakePull(
        7, merged_at=merged_at, threads=[thread(retry_comment(), *replies, resolved=resolved)]
    )
    finding = _finding(await read_record(FakeHistoryScm([pull])), RETRY_FP)
    assert finding.outcome == outcome
    assert finding.outcome_reason


async def test_repeated_finding_keeps_the_latest_thread_and_every_reply() -> None:
    pull = FakePull(
        7,
        threads=[
            thread(
                retry_comment(line=30, created_at="2026-01-02T10:00:00Z", database_id=601),
                comment("Still there?", login="octo-dev", created_at="2026-01-02T11:00:00Z"),
                thread_id="PRRT_second",
            ),
            thread(
                retry_comment(),
                comment("Fixed.", login="octo-dev", created_at="2026-01-01T11:00:00Z"),
                thread_id="PRRT_first",
                resolved=True,
            ),
        ],
    )
    finding = _finding(await read_record(FakeHistoryScm([pull])), RETRY_FP)
    assert (finding.thread_id, finding.line, finding.outcome) == ("PRRT_second", 30, "ignored")
    assert [reply.text for reply in finding.replies] == ["Fixed.", "Still there?"]


async def test_carryover_issue_is_linked_by_its_marker(scm: FakeHistoryScm) -> None:
    issues = await fetch_carryover_issues(as_provider(scm), "acme", "demo")
    record = await read_record(scm, carryover_issues=issues)
    assert _finding(record, DEFERRED_FP).carryover_issue == 21
    assert _finding(record, RETRY_FP).carryover_issue is None


def _more_threads(pull: FakePull) -> None:
    pull.threads_total = len(pull.threads) + 1


def _more_comments(pull: FakePull) -> None:
    pull.threads = [thread(retry_comment(), total=40)]


def _more_reviews(pull: FakePull) -> None:
    pull.reviews = [review(number, body=record_body()) for number in range(1, 1002)]


@pytest.mark.parametrize("truncate", [_more_threads, _more_comments, _more_reviews])
async def test_incomplete_thread_page_sets_incomplete(
    truncate: Callable[[FakePull], None],
) -> None:
    pull = blocked_then_fixed()
    truncate(pull)
    record = await read_record(FakeHistoryScm([pull]))
    assert record.pull_request.incomplete is True


async def test_text_is_bounded() -> None:
    long_text = "word " * 1_000
    pull = FakePull(
        7,
        title="t" * 5 + " title" * 200,
        threads=[thread(retry_comment(), comment(long_text, login="octo-dev"))],
    )
    pull.threads[0]["comments"]["nodes"][0]["body"] = (
        f"{long_text}\n<!-- mergecraft-finding:v1:{RETRY_FP} -->"
    )
    record = await read_record(FakeHistoryScm([pull]))
    finding = _finding(record, RETRY_FP)
    assert 1_900 < len(finding.text) <= 2_000
    assert 450 < len(finding.replies[0].text) <= 500
    assert len(record.pull_request.title) <= 300


@pytest.mark.parametrize("head", [OTHER_HEAD, ""])
async def test_missing_head_never_breaks_the_record(head: str) -> None:
    record = await read_record(FakeHistoryScm([FakePull(7, head_sha=head)]))
    assert record.pull_request.head_sha == head
