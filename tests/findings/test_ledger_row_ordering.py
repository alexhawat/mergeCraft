"""Which ``recorded_at`` forms a ledger row may carry, and how rows are ordered by it."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast
from urllib.parse import quote

import pytest

from mergecraft.findings import ledger
from mergecraft.findings.lifecycle import LifecycleRecord, LifecycleState
from mergecraft.mcp.review import merge_deterministic_preamble_into_review_body

if TYPE_CHECKING:
    from collections.abc import Callable

    from mergecraft.scm.protocol import ScmProvider

_NOW = datetime(2026, 11, 10, 12, 0, 0, tzinfo=UTC)
_FP = "ab12cd34"
_OTHER_FP = "ef56ab78"
_WRITTEN = "2026-01-21T00:00:00Z"
_PUBLISHER = "mergecraft[bot]"

# Stamps that are not in the form the writer emits.
_OTHER_SPELLINGS = [
    "20260101T000000",
    "2026-W01-1",
    "2026-1-1T00:00:00Z",
    "2026-01-21T00:00:00z",
]


def _v2_marker(fingerprint: str, state: str, meta: dict[str, object]) -> str:
    encoded = quote(json.dumps(meta, separators=(",", ":"), sort_keys=True), safe="")
    return f"{ledger.LEDGER_MARKER_V2_PREFIX}{fingerprint}:{state}:{encoded} -->"


def _record(
    state: LifecycleState, recorded_at: str | None, *, fingerprint: str = _FP
) -> LifecycleRecord:
    return LifecycleRecord(
        fingerprint=fingerprint,
        state=state,
        round_index=1,
        recorded_at=recorded_at,
        source="inline",
    )


def _published_review_body(agent_body: str, records: list[LifecycleRecord]) -> str:
    """Build a review body through the same helpers the publish path uses."""
    with_preamble = merge_deterministic_preamble_into_review_body(
        agent_body=agent_body,
        deterministic_block=ledger.DETERMINISTIC_RECORD_MARKER + "\n- outcome: ok",
    )
    return ledger.merge_ledger_into_comment(with_preamble, records=records)


def _folded(rows: list[LifecycleRecord]) -> LifecycleRecord | None:
    book = ledger.FindingLedger()
    book.upsert_if_newer(rows[0])
    book.upsert_if_newer(rows[1])
    return book.get_record(_FP)


# ── The stamp form a row may carry ───────────────────────────────────────────


@pytest.mark.parametrize(
    "recorded_at",
    [
        "",
        "20260101T000000",
        "20260101T000000Z",
        "2026-W01-1",
        "2026-01-01",
        "2026-1-1T00:00:00Z",
        "2026-01-01T00:00:00",
        "2026-01-01T00:00:00z",
        "2026-01-01t00:00:00Z",
        "2026-01-01 00:00:00Z",
        "2026-01-01T00:00:00+00:00",
        "2026-01-01T00:00:00-23:59",
        "2026-01-01T00:00:00.000Z",
        " 2026-01-01T00:00:00Z",
        "2026-01-01T00:00:00Z\n",
        "2026-02-30T00:00:00Z",
        "2026-01-01T24:00:00Z",
        "\uff12\uff10\uff12\uff16-01-01T00:00:00Z",
        20260101,
        0,
        True,
        ["2026-01-01T00:00:00Z"],
    ],
)
def test_row_with_recorded_at_in_another_form_is_rejected(recorded_at: object) -> None:
    body = _v2_marker(_FP, "withdrawn", {"recorded_at": recorded_at})

    assert ledger.FindingLedger.from_comment_body(body, now=_NOW).records() == []


def test_row_with_null_recorded_at_reads_as_unstamped() -> None:
    body = _v2_marker(_FP, "open", {"recorded_at": None, "round_index": 1})

    rows = ledger.FindingLedger.from_comment_body(body, now=_NOW).records()

    assert [(row.fingerprint, row.recorded_at) for row in rows] == [(_FP, None)]


def test_written_row_round_trips_with_its_stamp() -> None:
    book = ledger.FindingLedger()
    written = book.record(_FP, "open", source="inline", round_index=1)

    parsed = ledger.FindingLedger.from_comment_body(book.render_ledger_block()).records()

    assert parsed == [written]
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", str(written.recorded_at))


# ── Ordering by the recorded instant ─────────────────────────────────────────


@pytest.mark.parametrize("spelling", _OTHER_SPELLINGS)
@pytest.mark.parametrize("written_first", [False, True])
def test_row_in_the_written_form_stands_over_another_spelling(
    spelling: str, written_first: bool
) -> None:
    written = _record("open", _WRITTEN)
    other = _record("withdrawn", spelling)

    kept = _folded([written, other] if written_first else [other, written])

    assert kept == written


@pytest.mark.parametrize("newer_first", [False, True])
def test_newer_row_stands_in_either_insertion_order(newer_first: bool) -> None:
    older = _record("open", "2025-12-31T23:59:59Z")
    newer = _record("withdrawn", "2026-01-01T00:00:00Z")

    kept = _folded([newer, older] if newer_first else [older, newer])

    assert kept == newer


def test_later_row_stands_when_two_rows_share_a_stamp() -> None:
    first = _record("open", _WRITTEN)
    second = _record("withdrawn", _WRITTEN)

    assert _folded([first, second]) == second
    assert _folded([second, first]) == first


@pytest.mark.parametrize("stamped_first", [False, True])
def test_stamped_row_stands_over_an_unstamped_one(stamped_first: bool) -> None:
    stamped = _record("open", _WRITTEN)
    unstamped = _record("withdrawn", None)

    kept = _folded([stamped, unstamped] if stamped_first else [unstamped, stamped])

    assert kept == stamped


def test_ledger_budget_keeps_the_row_with_the_newest_instant() -> None:
    newest = _record("open", _WRITTEN)
    other = _record("withdrawn", "20260101T000000", fingerprint=_OTHER_FP)
    one_row = len(ledger.merge_ledger_into_comment("", records=[newest]))

    body = ledger.merge_ledger_into_comment("", records=[newest, other], max_chars=one_row)

    assert ledger.FindingLedger.from_comment_body(body, now=_NOW).records() == [newest]


# ── The stamp a caller supplies ──────────────────────────────────────────────


@pytest.mark.parametrize(
    ("supplied", "stored"),
    [
        ("2026-01-21T00:00:00Z", "2026-01-21T00:00:00Z"),
        ("2026-01-21T00:00:00+00:00", "2026-01-21T00:00:00Z"),
        ("2026-01-21T01:30:00+01:30", "2026-01-21T00:00:00Z"),
        ("2026-01-21T00:00:00.750000+00:00", "2026-01-21T00:00:00Z"),
        ("2026-01-21T00:00:00", "2026-01-21T00:00:00Z"),
    ],
)
def test_supplied_stamp_is_stored_in_the_written_form(supplied: str, stored: str) -> None:
    book = ledger.FindingLedger()

    written = book.record(_FP, "open", source="inline", round_index=1, recorded_at=supplied)

    assert written.recorded_at == stored
    assert ledger.FindingLedger.from_comment_body(
        book.render_ledger_block(), now=_NOW
    ).records() == [written]


def test_supplied_stamp_that_is_not_an_instant_is_refused() -> None:
    book = ledger.FindingLedger()

    with pytest.raises(ValueError, match="recorded_at"):
        book.record(_FP, "open", source="inline", round_index=1, recorded_at="yesterday")

    assert book.records() == []


def test_promotion_stores_its_stamp_in_the_written_form() -> None:
    book = ledger.FindingLedger()
    book.record(_FP, "deferred", source="overflow", round_index=1, recorded_at=_WRITTEN)

    promoted = book.promote(_FP, reason="touched", recorded_at="2026-01-22T00:00:00+00:00")

    assert promoted.recorded_at == "2026-01-22T00:00:00Z"


# ── Folding review history ───────────────────────────────────────────────────


class _ReviewHistory:
    """Serve review bodies, oldest first, as one publisher's reviews."""

    def __init__(self, bodies: list[str]) -> None:
        self._bodies = bodies

    async def list_issue_comments(self, *_a: object, **_k: object) -> list[dict[str, object]]:
        return []

    async def list_reviews(
        self, *_a: object, params: dict[str, int], **_k: object
    ) -> list[dict[str, object]]:
        if params["page"] != 1:
            return []
        bot = {"login": _PUBLISHER, "type": "Bot"}
        return [
            {"id": index, "user": bot, "body": body}
            for index, body in enumerate(self._bodies, start=1)
        ]


async def _fetch(bodies: list[str]) -> LifecycleRecord | None:
    # The stand-in serves only the two list calls this read path makes.
    scm = cast("ScmProvider", _ReviewHistory(bodies))
    found = await ledger.fetch_review_ledger(scm, "acme", "demo", 7)
    return found.get_record(_FP)


def _earlier_body_with_row_text_around_the_note() -> str:
    """A review whose prose holds a row's text on either side of the omission note."""
    rows = [_record("open", _WRITTEN, fingerprint=f"{index:08x}") for index in range(3)]
    one_row = len(ledger.merge_ledger_into_comment("", records=rows[:1]))
    noted = ledger.merge_ledger_into_comment("", records=rows, max_chars=one_row)
    note = noted.rstrip("\n").rsplit("\n\n", 1)[1]
    row = _v2_marker(_FP, "withdrawn", {"recorded_at": "2026-09-01T00:00:00Z"})
    cut = len("<!-- mergecraft-led")
    return _published_review_body(f"{row[:cut]}{note}{row[cut:]}", [])


def _earlier_body_with_a_row_in_another_spelling() -> str:
    row = _v2_marker(_FP, "withdrawn", {"recorded_at": "20260901T000000"})
    return f"{ledger.DETERMINISTIC_RECORD_MARKER}\n- outcome: ok\n{row}\n"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "earlier_body",
    [_earlier_body_with_row_text_around_the_note, _earlier_body_with_a_row_in_another_spelling],
    ids=["row-text-around-the-note", "row-in-another-spelling"],
)
async def test_review_ledger_keeps_the_row_a_later_review_wrote(
    monkeypatch: pytest.MonkeyPatch, earlier_body: Callable[[], str]
) -> None:
    monkeypatch.setenv("MERGECRAFT_REVIEWER_BOT_LOGIN", _PUBLISHER)
    written = _record("open", "2026-08-20T10:00:00Z")

    kept = await _fetch([earlier_body(), _published_review_body("", [written])])

    assert kept == written


@pytest.mark.asyncio
async def test_review_ledger_reads_no_row_from_the_earlier_bodies_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MERGECRAFT_REVIEWER_BOT_LOGIN", _PUBLISHER)

    kept = await _fetch(
        [
            _earlier_body_with_row_text_around_the_note(),
            _earlier_body_with_a_row_in_another_spelling(),
        ]
    )

    assert kept is None
