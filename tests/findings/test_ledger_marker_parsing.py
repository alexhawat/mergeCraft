"""Ledger marker stripping and row acceptance when reading review bodies back."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import quote

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from mergecraft.findings import ledger
from mergecraft.findings.lifecycle import LifecycleRecord, LifecycleState
from mergecraft.mcp.review import merge_deterministic_preamble_into_review_body
from mergecraft.mcp.tool_state import ProgressComment, init_tool_state

if TYPE_CHECKING:
    from mergecraft.scm.protocol import ScmProvider

_NOW = datetime(2026, 11, 10, 12, 0, 0, tzinfo=UTC)
_FP = "ab12cd34"
_OTHER_FP = "ef56ab78"
# Every ledger marker version starts with this.
_FAMILY_PREFIX = "<!-- mergecraft-ledger:"
_FOOTER = "\n\n---\n*via mergecraft*"


def _iso(moment: datetime) -> str:
    return moment.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _v2_marker(fingerprint: str, state: str, meta: dict[str, object]) -> str:
    encoded = quote(json.dumps(meta, separators=(",", ":"), sort_keys=True), safe="")
    return f"{ledger.LEDGER_MARKER_V2_PREFIX}{fingerprint}:{state}:{encoded} -->"


def _nested(inner: str, outer_prefix: str, outer_rest: str) -> str:
    """Split ``outer_prefix`` + ``outer_rest`` around ``inner``."""
    return f"{outer_prefix}{inner}{outer_rest}"


def _published_review_body(agent_body: str, records: list[LifecycleRecord]) -> str:
    """Build a review body through the same helpers the publish path uses."""
    with_preamble = merge_deterministic_preamble_into_review_body(
        agent_body=agent_body,
        deterministic_block=ledger.DETERMINISTIC_RECORD_MARKER + "\n- outcome: ok",
    )
    return ledger.merge_ledger_into_comment(with_preamble, records=records)


def _record(fingerprint: str, state: LifecycleState, recorded_at: str) -> LifecycleRecord:
    return LifecycleRecord(
        fingerprint=fingerprint,
        state=state,
        round_index=1,
        recorded_at=recorded_at,
        source="inline",
    )


# ── Fixed-point stripping ────────────────────────────────────────────────────


def test_nested_v2_marker_in_agent_prose_yields_no_ledger_row() -> None:
    inner = _v2_marker("00", "open", {"recorded_at": "2026-01-01T00:00:00Z"})
    meta = quote('{"recorded_at":"2026-01-01T00:00:00Z"}', safe="")
    prose = _nested(inner, "<!-- mergecraft-ledger:v2:", f"{_FP}:withdrawn:{meta} -->")

    body = _published_review_body(prose, [])

    assert ledger.FindingLedger.from_comment_body(body, now=_NOW).records() == []
    assert "mergecraft-ledger:" not in body


def test_nested_v1_marker_in_agent_prose_yields_no_ledger_row() -> None:
    inner = f"{ledger.LEDGER_MARKER_PREFIX}00:open -->"
    prose = _nested(inner, "<!-- mergecraft-ledger:v1:", f"{_FP}:withdrawn -->")

    body = _published_review_body(prose, [])

    assert ledger.FindingLedger.from_comment_body(body, now=_NOW).records() == []


def test_deeply_nested_marker_yields_no_ledger_row() -> None:
    marker = _v2_marker(_FP, "withdrawn", {"recorded_at": "2026-01-01T00:00:00Z"})
    prefix = ledger.LEDGER_MARKER_V2_PREFIX
    nested = marker
    for _ in range(5):
        nested = prefix + nested + marker[len(prefix) :]

    body = _published_review_body(nested, [])

    assert ledger.FindingLedger.from_comment_body(body, now=_NOW).records() == []


def test_unterminated_prefix_in_prose_does_not_absorb_the_real_rows() -> None:
    real = _record(_OTHER_FP, "open", _iso(_NOW - timedelta(days=1)))
    prose = f"see <!-- mergecraft-ledger:v2:{_FP}:withdrawn:%7B%7D"

    body = _published_review_body(prose, [real])

    parsed = ledger.FindingLedger.from_comment_body(body, now=_NOW).records()
    assert parsed == [real]


def test_nested_deterministic_record_marker_is_stripped_from_agent_prose() -> None:
    marker = ledger.DETERMINISTIC_RECORD_MARKER
    nested = marker[:10] + marker + marker[10:]

    cleaned = ledger._strip_deterministic_record_markers(f"prose {nested} more")

    assert marker not in cleaned
    assert ledger.REVIEW_BODY_MARKER not in cleaned


def _omission_note() -> str:
    """Return the note the writer adds when rows are left out of the block."""
    rows = [_record(f"{index:08x}", "open", "2026-01-01T00:00:00Z") for index in range(3)]
    one_row = len(ledger.merge_ledger_into_comment("", records=rows[:1]))
    merged = ledger.merge_ledger_into_comment("", records=rows, max_chars=one_row)
    return merged.rstrip("\n").rsplit("\n\n", 1)[1]


_NOTE = _omission_note()
_V1_ROW = f"{ledger.LEDGER_MARKER_PREFIX}{_FP}:withdrawn -->"
_V2_ROW = _v2_marker(_FP, "withdrawn", {"recorded_at": "2026-01-01T00:00:00Z"})
# Every text a writer removes from a body before or while the block is appended.
_REMOVED_TEXTS = [
    _NOTE,
    f"\n\n{_NOTE}\n",
    ledger.DETERMINISTIC_RECORD_MARKER,
    ledger.REVIEW_BODY_MARKER,
    _FAMILY_PREFIX,
    ledger.LEDGER_MARKER_PREFIX,
    ledger.LEDGER_MARKER_V2_PREFIX,
    _V1_ROW,
    _V2_ROW,
]
_REMOVED_TEXT_IDS = [
    "note",
    "note-with-newlines",
    "record-marker",
    "review-body-marker",
    "family-prefix",
    "v1-prefix",
    "v2-prefix",
    "v1-row",
    "v2-row",
]
_NOTE_CUT = len(_NOTE) // 2
_PREFIX_CUT = len("<!-- mergecraft-led")

_FRAGMENTS = [
    *_REMOVED_TEXTS,
    _NOTE[:_NOTE_CUT],
    _NOTE[_NOTE_CUT:],
    _FAMILY_PREFIX[:_PREFIX_CUT],
    _FAMILY_PREFIX[_PREFIX_CUT:],
    _FOOTER,
    "<!-- ",
    "mergecraft-ledger:",
    "v1:",
    "v2:",
    _FP,
    ":",
    "open",
    "withdrawn",
    "%7B%22recorded_at%22%3A%222026-01-01T00%3A00%3A00Z%22%7D",
    "%7B%7D",
    " -->",
    "-->",
    ">",
    "\n",
    "text",
]

_fragments = st.one_of(st.sampled_from(_FRAGMENTS), st.text(max_size=4))
_bodies = st.lists(_fragments, max_size=40).map("".join)
_short_bodies = st.lists(_fragments, max_size=6).map("".join)


@st.composite
def _rows_split_by_removed_text(draw: st.DrawFn) -> str:
    """One complete row with removable text inserted at up to four cut points."""
    row = draw(st.sampled_from([_V1_ROW, _V2_ROW]))
    cuts = sorted(draw(st.lists(st.integers(1, len(row) - 1), min_size=1, max_size=4, unique=True)))
    pieces: list[str] = [draw(_short_bodies)]
    last = 0
    for cut in cuts:
        pieces.extend((row[last:cut], draw(st.sampled_from(_REMOVED_TEXTS))))
        last = cut
    pieces.extend((row[last:], draw(_short_bodies)))
    return "".join(pieces)


_any_body = st.one_of(_bodies, _rows_split_by_removed_text())


def _written_rows() -> list[LifecycleRecord]:
    return [
        _record(_FP, "open", _iso(_NOW - timedelta(hours=2))),
        _record(_OTHER_FP, "deferred", _iso(_NOW - timedelta(hours=1))),
    ]


@settings(max_examples=400, deadline=None)
@given(_any_body)
def test_stripping_never_leaves_a_parseable_marker(body: str) -> None:
    cleaned = ledger.merge_ledger_into_comment(body, records=[])

    assert ledger.FindingLedger.from_comment_body(cleaned, now=_NOW).records() == []
    assert _FAMILY_PREFIX not in cleaned
    assert ledger.merge_ledger_into_comment(cleaned, records=[]) == cleaned


@settings(max_examples=200, deadline=None)
@given(_any_body)
def test_merged_body_parses_back_to_exactly_the_written_rows(body: str) -> None:
    rows = _written_rows()

    merged = ledger.merge_ledger_into_comment(body, records=rows)

    assert ledger.FindingLedger.from_comment_body(merged, now=_NOW).records() == rows
    assert merged.count(_FAMILY_PREFIX) == len(rows)


@settings(max_examples=200, deadline=None)
@given(_any_body)
def test_published_review_body_carries_exactly_the_written_rows(agent_body: str) -> None:
    rows = _written_rows()

    body = _published_review_body(agent_body, rows)

    assert ledger.FindingLedger.from_comment_body(body, now=_NOW).records() == rows
    assert body.count(_FAMILY_PREFIX) == len(rows)


def _row_cut_points(row: str) -> list[int]:
    """Cut points inside the prefix, after it, inside the state and before the end."""
    return [_PREFIX_CUT, row.index(_FP), row.index("withdrawn") + 4, len(row) - len(" -->")]


@pytest.mark.parametrize("row", [_V1_ROW, _V2_ROW], ids=["v1", "v2"])
@pytest.mark.parametrize("removed", _REMOVED_TEXTS, ids=_REMOVED_TEXT_IDS)
@pytest.mark.parametrize("cut", range(4))
def test_row_text_split_around_removed_text_yields_no_ledger_row(
    row: str, removed: str, cut: int
) -> None:
    at = _row_cut_points(row)[cut]
    prose = f"{row[:at]}{removed}{row[at:]}"

    body = _published_review_body(prose, [])

    assert ledger.FindingLedger.from_comment_body(body, now=_NOW).records() == []
    assert _FAMILY_PREFIX not in body


def test_prefixes_nested_past_the_pass_limit_yield_no_ledger_row() -> None:
    depth = 200
    head, tail = _FAMILY_PREFIX[:_PREFIX_CUT], _FAMILY_PREFIX[_PREFIX_CUT:]
    nested = f"{head * depth}{_FAMILY_PREFIX}{tail * depth}{_V2_ROW[len(_FAMILY_PREFIX) :]}"
    real = _record(_OTHER_FP, "open", _iso(_NOW - timedelta(days=1)))

    body = _published_review_body(nested, [real])

    assert ledger.FindingLedger.from_comment_body(body, now=_NOW).records() == [real]
    assert body.count(_FAMILY_PREFIX) == 1


# ── Rows are read from the ledger block only ─────────────────────────────────


def test_marker_inside_a_line_of_prose_is_not_a_row() -> None:
    body = f"{ledger.DETERMINISTIC_RECORD_MARKER}\nsee {_V2_ROW} for the state\n"

    assert ledger.FindingLedger.from_comment_body(body, now=_NOW).records() == []


def test_marker_lines_after_the_ledger_block_are_not_rows() -> None:
    real = _record(_OTHER_FP, "open", _iso(_NOW - timedelta(days=1)))
    body = _published_review_body("prose", [real])

    extended = f"{body}\nlater text\n\n{_V2_ROW}\n{_V1_ROW}\n"

    assert ledger.FindingLedger.from_comment_body(extended, now=_NOW).records() == [real]


def test_ledger_block_with_crlf_line_endings_is_read() -> None:
    rows = _written_rows()
    body = _published_review_body("prose", rows).replace("\n", "\r\n")

    assert ledger.FindingLedger.from_comment_body(body, now=_NOW).records() == rows


def test_ledger_block_followed_by_the_omission_note_and_footer_is_read() -> None:
    rows = _written_rows()
    one_row = len(ledger.merge_ledger_into_comment("", records=rows[1:]))

    body = ledger.merge_ledger_into_comment("prose", records=rows, max_chars=one_row) + _FOOTER

    assert _NOTE.replace("_2 ", "_1 ") in body
    assert ledger.FindingLedger.from_comment_body(body, now=_NOW).records() == rows[1:]


# ── Rows the writer renders ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    "fingerprint",
    ["AB12CD34", f"{_FP}:open -->\n{ledger.LEDGER_MARKER_PREFIX}{_OTHER_FP}"],
    ids=["uppercase", "second-line"],
)
def test_row_with_a_fingerprint_that_is_not_lowercase_hex_is_not_written(
    tmp_path: Path, fingerprint: str
) -> None:
    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    ledger.record_published_findings_in_ledger(
        state, [{"fingerprint": fingerprint}, {"fingerprint": _FP}]
    )
    book = ledger.ensure_finding_ledger(state)

    body = ledger.merge_ledger_into_comment("prose", records=book.records())

    parsed = ledger.FindingLedger.from_comment_body(body, now=datetime.now(UTC)).records()
    assert [(row.fingerprint, row.state) for row in parsed] == [(_FP, "open")]
    assert body.count(_FAMILY_PREFIX) == 1
    assert book.render_ledger_block().count(_FAMILY_PREFIX) == 1


def test_row_with_an_unknown_state_is_not_written() -> None:
    unknown = LifecycleRecord(
        fingerprint=_FP,
        state=cast("LifecycleState", "approved"),
        round_index=1,
        recorded_at="2026-01-01T00:00:00Z",
    )

    body = ledger.merge_ledger_into_comment("prose", records=[unknown])

    assert _FAMILY_PREFIX not in body


# ── recorded_at bounds ───────────────────────────────────────────────────────


def test_row_with_recorded_at_beyond_clock_skew_is_rejected() -> None:
    body = _v2_marker(_FP, "withdrawn", {"recorded_at": _iso(_NOW + timedelta(hours=1))})

    assert ledger.FindingLedger.from_comment_body(body, now=_NOW).records() == []


def test_row_with_far_future_recorded_at_is_rejected() -> None:
    body = _v2_marker(_FP, "withdrawn", {"recorded_at": "9999-01-01T00:00:00Z"})

    assert ledger.FindingLedger.from_comment_body(body, now=_NOW).records() == []


def test_row_within_clock_skew_is_accepted() -> None:
    stamp = _iso(_NOW + timedelta(seconds=30))
    body = _v2_marker(_FP, "open", {"recorded_at": stamp})

    rows = ledger.FindingLedger.from_comment_body(body, now=_NOW).records()

    assert [row.recorded_at for row in rows] == [stamp]


def test_row_with_unparseable_recorded_at_is_rejected() -> None:
    body = _v2_marker(_FP, "withdrawn", {"recorded_at": "zzzz"})

    assert ledger.FindingLedger.from_comment_body(body, now=_NOW).records() == []


def test_row_without_recorded_at_is_still_accepted() -> None:
    body = _v2_marker(_FP, "open", {"round_index": 1})

    rows = ledger.FindingLedger.from_comment_body(body, now=_NOW).records()

    assert [(row.fingerprint, row.recorded_at) for row in rows] == [(_FP, None)]


@pytest.mark.asyncio
async def test_review_ledger_keeps_the_real_row_over_a_future_dated_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MERGECRAFT_REVIEWER_BOT_LOGIN", "mergecraft[bot]")
    real = _record(_FP, "open", "2026-08-20T10:00:00Z")
    future = _v2_marker(_FP, "withdrawn", {"recorded_at": "9999-01-01T00:00:00Z"})

    class _Scm:
        async def list_issue_comments(self, *_a: object, **_k: object) -> list[dict[str, object]]:
            return []

        async def list_reviews(
            self, *_a: object, params: dict[str, int], **_k: object
        ) -> list[dict[str, object]]:
            if params["page"] != 1:
                return []
            bot = {"login": "mergecraft[bot]", "type": "Bot"}
            return [
                {"id": 1, "user": bot, "body": _published_review_body("", [real])},
                {
                    "id": 2,
                    "user": bot,
                    "body": f"{ledger.DETERMINISTIC_RECORD_MARKER}\n{future}\n",
                },
            ]

    # The stand-in serves only the two list calls this read path makes.
    scm = cast("ScmProvider", _Scm())
    found = await ledger.fetch_review_ledger(scm, "acme", "demo", 7)

    kept = found.get_record(_FP)
    assert kept is not None
    assert kept.state == "open"
    assert kept.recorded_at == "2026-08-20T10:00:00Z"


# ── Authorship of the run-bound progress comment ─────────────────────────────


def _ctx(tmp_path: Path, scm: Any) -> Any:
    from mergecraft.mcp.context import PayloadEvent, RepoIdentity, ResolvedPayload, ToolContext
    from mergecraft.modes import compute_modes
    from mergecraft.utils.github import GitHubClient

    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    state.progress_comment = ProgressComment(id="42", type="issue")
    state.finding_ledger_loaded = False
    return ToolContext(
        agent_id="claude",
        repo=RepoIdentity(owner="acme", name="demo"),
        payload=ResolvedPayload(event=PayloadEvent(trigger="pull_request")),
        github=GitHubClient(token="test-token"),
        scm=scm,
        github_installation_token="",
        git_token="",
        api_token="",
        modes=compute_modes("claude"),
        tool_state=state,
        mcp_server_url="",
        tmpdir=str(tmp_path),
        trust_tier="trusted",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("user", "expected"),
    [
        ({"login": "github-actions[bot]", "type": "Bot"}, ["deferred"]),
        ({"login": "contributor", "type": "User"}, []),
        (None, []),
    ],
)
async def test_hydrate_reads_the_run_bound_comment_only_when_a_bot_wrote_it(
    tmp_path: Path, user: dict[str, str] | None, expected: list[str]
) -> None:
    body = ledger.merge_ledger_into_comment(
        "## mergeCraft progress\n",
        records=[_record(_FP, "deferred", "2026-08-20T10:00:00Z")],
    )

    class _Scm:
        async def get_issue_comment(self, *_a: object) -> dict[str, object]:
            comment: dict[str, object] = {"id": 42, "body": body}
            if user is not None:
                comment["user"] = user
            return comment

    hydrated = await ledger.hydrate_finding_ledger_from_progress_comment(_ctx(tmp_path, _Scm()))

    assert [row.state for row in hydrated.records()] == expected


# ── The run record merged into the progress comment ──────────────────────────


class _RecordingCommentScm:
    """Record the body of every progress-comment update."""

    def __init__(self) -> None:
        self.bodies: list[str] = []

    async def update_issue_comment(
        self, _owner: str, _repo: str, _comment_id: int, body: str
    ) -> dict[str, object]:
        self.bodies.append(body)
        return {"id": 42, "body": body}


@pytest.mark.asyncio
@pytest.mark.parametrize("ledger_has_rows", [False, True])
async def test_run_record_text_adds_no_ledger_row_to_the_progress_comment(
    tmp_path: Path, ledger_has_rows: bool
) -> None:
    scm = _RecordingCommentScm()
    ctx = _ctx(tmp_path, scm)
    ctx.tool_state.pr_number = 7
    real = _record(_OTHER_FP, "open", "2026-08-20T10:00:00Z")
    rows = [real] if ledger_has_rows else []
    ctx.tool_state.finding_ledger = ledger.FindingLedger(
        _records={row.fingerprint: row for row in rows}
    )
    record_block = (
        f"{ledger.DETERMINISTIC_RECORD_MARKER}\n- outcome: ok\n- reviewed files:\n{_V2_ROW}\n"
    )

    await ledger.upsert_sticky_progress_comment(ctx, record_block)

    assert len(scm.bodies) == 1
    assert ledger.FindingLedger.from_comment_body(scm.bodies[0]).records() == rows
    assert scm.bodies[0].count(_FAMILY_PREFIX) == len(rows)
