"""Searching the index: filters first, text second, bounded and cited."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import date
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError

from mergecraft.history import query
from tests.history.query_support import (
    CACHE_FP,
    LOOP_FP,
    REPOSITORY,
    RETRY_FP,
    RETRY_PATH,
    SYNC_COMMAND,
    TIMEOUT_FP,
    WEB,
    build_index,
    demo_records,
    finding,
    keys,
    record,
    reply,
    review_round,
)

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def demo(index_path: Path) -> Path:
    """Return the demo index."""
    return build_index(index_path, demo_records())


def _search(index: Path, **fields: Any) -> Any:
    return query.search_history(index, query.HistoryQuery(**fields))


@pytest.mark.parametrize("path", ["src/mcp", "src/mcp/", "./src/mcp", RETRY_PATH])
def test_path_filter_excludes_other_paths(demo: Path, path: str) -> None:
    # src/mcp_other.py shares the prefix but is not under the directory.
    under = keys(_search(demo, path=path))
    assert sorted(under) == sorted([(9, RETRY_FP), (9, TIMEOUT_FP), (7, RETRY_FP)])
    matching = keys(_search(demo, path=path, text="retry"))
    assert sorted(matching) == sorted([(9, RETRY_FP), (7, RETRY_FP)])


@pytest.mark.parametrize("path", ["%", "src/%", "src/mc_", "*", "/", "../src"])
def test_path_filter_has_no_wildcards(demo: Path, path: str) -> None:
    assert keys(_search(demo, path=path)) == []


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ({"state": "disputed"}, [(8, CACHE_FP)]),
        ({"outcome": "stale"}, [(9, LOOP_FP)]),
        ({"category": "stability & availability"}, [(7, RETRY_FP)]),
        ({"severity": "minor"}, [(8, CACHE_FP)]),
        ({"severity": "Major", "outcome": "fixed", "pull_number": 7}, [(7, RETRY_FP)]),
        ({"severity": "Major", "outcome": "rejected"}, []),
        ({"pull_number": 8}, [(8, CACHE_FP)]),
        ({"outcome": "rejected", "text": "retry"}, []),
    ],
)
def test_state_outcome_category_severity_filters(
    demo: Path, filters: dict[str, Any], expected: list[tuple[int, str]]
) -> None:
    assert keys(_search(demo, **filters)) == expected


@pytest.mark.parametrize(
    "filters",
    [
        {"state": "nonsense"},
        {"outcome": "nonsense"},
        {"category": "nonsense"},
        {"severity": "nonsense"},
        {"since": "yesterday"},
        {"since": date(2026, 2, 1), "until": date(2026, 1, 1)},
        {"unknown_filter": "x"},
    ],
)
def test_unknown_filter_value_is_refused(filters: dict[str, Any]) -> None:
    assert query.HistoryQuery().limit == 10
    with pytest.raises(ValidationError):
        query.HistoryQuery(**filters)


@pytest.mark.parametrize(
    ("since", "until", "pulls"),
    [
        ("2026-01-03", "2026-01-03", {7}),
        ("2026-01-04", None, {8, 9}),
        (None, "2026-01-20", {7, 8}),
        ("2026-02-11", None, set()),
    ],
)
def test_date_range_filter(
    demo: Path, since: str | None, until: str | None, pulls: set[int]
) -> None:
    found = {number for number, _ in keys(_search(demo, since=since, until=until))}
    assert found == pulls


def test_text_ranks_matching_finding_first(index_path: Path) -> None:
    index = build_index(
        index_path,
        [
            record(1, finding("src/a.py", "Reset the retry budget.", pull=1, comment=1)),
            record(
                2,
                finding(
                    "src/b.py",
                    "A long note about naming, layout, comments and many other things that "
                    "mentions a retry and, much later, some budget in passing.",
                    pull=2,
                    comment=2,
                ),
                day="2026-02-01",
            ),
            record(3, finding("src/c.py", "Unrelated naming.", pull=3, comment=3)),
        ],
    )
    result = _search(index, text="retry budget")
    assert [number for number, _ in keys(result)] == [1, 2]
    assert result.records[0].score > result.records[1].score > 0


def test_every_word_must_match_unless_asked(demo: Path) -> None:
    assert keys(_search(demo, text="tenant budget")) == []
    found = {number for number, _ in keys(_search(demo, text="tenant budget", any_word=True))}
    assert found == {7, 8, 9}


def test_reply_and_title_text_are_searched(demo: Path) -> None:
    assert keys(_search(demo, text="prefix")) == [(8, CACHE_FP)]
    titled = _search(demo, text="counter")
    assert keys(titled) == [(7, None)]
    assert titled.records[0].kind == "pull_request"
    assert titled.records[0].untrusted_text == "Reset the retry counter"
    # A filter about findings leaves titles out.
    assert keys(_search(demo, text="counter", outcome="fixed")) == []


def test_no_text_orders_by_newest(demo: Path) -> None:
    result = _search(demo)
    assert [number for number, _ in keys(result)] == [9, 9, 9, 8, 7]
    assert {item.kind for item in result.records} == {"finding"}


@pytest.mark.parametrize(
    "text",
    [
        "tenant OR retry",
        "tenant NOT cache",
        "tenant NEAR retry",
        "NEAR(tenant retry)",
        "text:tenant",
        "{text path}:tenant",
        "ten*",
        "^cache",
        '"tenant',
        'tenant"',
        '""',
        "*",
        "tenant AND",
        "(tenant",
        "tenant - cache",
        "tenant\x00",
        "\udcff tenant",
        "'",
    ],
)
def test_fts_operators_in_query_are_literal(demo: Path, text: str) -> None:
    found = keys(_search(demo, text=text))
    allowed = keys(_search(demo, text="tenant"))
    assert len(allowed) == 2, "premise: the word matches one finding and one title"
    assert set(found) <= set(allowed)


@pytest.mark.parametrize(
    "text",
    ["tenant OR retry", "tenant NOT cache", "text:tenant", "ten*", "NEAR(tenant retry)", "*", "'"],
)
def test_operator_words_are_searched_as_words(demo: Path, text: str) -> None:
    assert keys(_search(demo, text="tenant")), "premise: the word itself matches"
    assert keys(_search(demo, text=text)) == []


def test_text_without_a_word_matches_nothing(demo: Path) -> None:
    assert keys(_search(demo, text="   ")) == keys(_search(demo))
    assert keys(_search(demo, text="?!")) == []
    assert keys(_search(demo, text="?!", any_word=True)) == []


@pytest.mark.parametrize(
    "text", ["'; DROP TABLE finding; --", "x' OR '1'='1", "tenant' UNION SELECT * FROM meta --"]
)
def test_sql_in_query_is_literal(demo: Path, text: str) -> None:
    before = keys(_search(demo))
    assert keys(_search(demo, text=text)) == []
    assert keys(_search(demo, path=text)) == []
    assert len(before) == 5
    assert keys(_search(demo)) == before


def test_connection_is_read_only(demo: Path) -> None:
    before = keys(_search(demo))
    with (
        query.history_connection(demo) as connection,
        pytest.raises(sqlite3.OperationalError, match="readonly"),
    ):
        connection.execute("DELETE FROM finding")
    assert keys(_search(demo)) == before
    assert sorted(item.name for item in demo.parent.iterdir()) == [demo.name]


def test_missing_index_is_typed_error(tmp_path: Path) -> None:
    missing = tmp_path / "none" / "index.sqlite3"
    with pytest.raises(query.HistoryQueryError) as caught:
        _search(missing)
    assert caught.value.code == "index_missing"
    assert SYNC_COMMAND in str(caught.value)
    assert not missing.parent.exists()


def _corrupt(path: Path) -> None:
    path.write_bytes(b"not a database, but long enough to be read as one" * 40)


def _other_version(path: Path) -> None:
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("UPDATE meta SET value = '0' WHERE key = 'schema_version'")


def _no_table(path: Path) -> None:
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("DROP TABLE history_fts")


def _undecodable(path: Path) -> None:
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("UPDATE finding SET text = CAST(X'5345435245542DFF' AS TEXT)")


@pytest.mark.parametrize("damage", [_corrupt, _other_version, _no_table, _undecodable])
def test_invalid_index_is_the_same_typed_error(demo: Path, damage: Any) -> None:
    damage(demo)
    with pytest.raises(query.HistoryQueryError) as caught:
        _search(demo, text="secret retry", any_word=True)
    assert caught.value.code == "index_missing"
    assert SYNC_COMMAND in str(caught.value)
    assert "SECRET" not in str(caught.value)


def test_incomplete_record_is_flagged(index_path: Path) -> None:
    index = build_index(
        index_path,
        [
            record(1, finding("a.py", "One.", pull=1, comment=1), incomplete=True),
            record(2, finding("b.py", "Two.", pull=2, comment=2)),
        ],
    )
    result = _search(index)
    assert {item.citation.pr_number: item.incomplete for item in result.records} == {
        1: True,
        2: False,
    }
    assert (
        query.pull_request_history(
            index, query.PullRequestQuery(pull_number=1)
        ).pull_request.incomplete
        is True
    )


def test_every_record_is_cited(demo: Path) -> None:
    result = _search(demo, pull_number=8)
    assert result.repository == REPOSITORY
    citation = result.records[0].citation
    assert citation.model_dump() == {
        "pr_number": 8,
        "pr_url": f"{WEB}/pull/8",
        "url": f"{WEB}/pull/8#discussion_r801",
        "fingerprint": CACHE_FP,
    }


def test_finding_without_a_comment_cites_its_review(index_path: Path) -> None:
    records = demo_records()
    unpublished = finding("", "", pull=7, comment=1, url="", state="deferred", outcome=None)
    records[0].findings.append(unpublished)
    result = _search(build_index(index_path, records), state="deferred")
    assert result.records[0].citation.url == f"{WEB}/pull/7#pullrequestreview-7001"


def _many(index_path: Path, count: int, text: str) -> Path:
    findings = [
        finding(f"src/f{number:03}.py", f"{number} {text}", pull=1, comment=number)
        for number in range(count)
    ]
    return build_index(index_path, [record(1, *findings)])


def test_default_limit_and_maximum(index_path: Path) -> None:
    index = _many(index_path, 60, "short")
    first = _search(index)
    assert (len(first.records), first.truncated, first.more_records) == (10, True, True)
    most = _search(index, limit=50)
    assert (len(most.records), most.more_records) == (50, True)
    exact = _search(build_index(index_path, demo_records()), limit=5)
    assert (len(exact.records), exact.truncated, exact.more_records) == (5, False, False)
    for limit in (0, 51, -1):
        with pytest.raises(ValidationError):
            query.HistoryQuery(limit=limit)


def test_text_cut_at_bound_and_marked_truncated(index_path: Path) -> None:
    index = build_index(
        index_path,
        [
            record(
                1,
                finding("a.py", "a b " * 400, pull=1, comment=1, replies=[reply("c d " * 110)]),
                finding("b.py", "e f " * 125, pull=1, comment=2),
                finding("c.py", "g h " * 126, pull=1, comment=3),
            )
        ],
    )
    result = _search(index)
    by_path = {item.path: item for item in result.records}
    both = by_path["a.py"]
    assert len(both.untrusted_text) + len(both.reply.untrusted_text) == 500
    assert len(both.reply.untrusted_text) >= 100
    assert both.truncated is True
    assert (len(by_path["b.py"].untrusted_text), by_path["b.py"].truncated) == (499, False)
    assert (len(by_path["c.py"].untrusted_text), by_path["c.py"].truncated) == (500, True)
    assert (result.truncated, result.more_records) == (True, False)


def test_response_size_cap(index_path: Path) -> None:
    # Escaped as JSON, one of these characters takes twelve.
    index = _many(index_path, 50, "\U0001f600 " * 250)
    result = _search(index, limit=50)
    size = len(json.dumps(result.payload(), indent=2))
    assert 0 < len(result.records) < 50
    assert size <= 32_000
    assert (result.truncated, result.more_records) == (True, True)
    whole = query.pull_request_history(index, query.PullRequestQuery(pull_number=1))
    assert len(json.dumps(whole.payload(), indent=2)) <= 32_000
    assert whole.more_records is True


def test_unknown_pull_request_is_typed_error(demo: Path) -> None:
    with pytest.raises(query.HistoryQueryError) as caught:
        query.pull_request_history(demo, query.PullRequestQuery(pull_number=404))
    assert caught.value.code == "unknown_pull_request"
    assert "404" in str(caught.value)


def test_long_history_keeps_its_newest_rounds(index_path: Path) -> None:
    rounds = [review_round(1, number, "comment", day="2026-01-01") for number in range(1, 9)]
    many = [
        item.model_copy(update={"review_id": n, "round_index": n + 1})
        for n, item in enumerate(rounds * 10)
    ]
    index = build_index(
        index_path, [record(1, finding("a.py", "Text.", pull=1, comment=1), rounds=many)]
    )
    history = query.pull_request_history(index, query.PullRequestQuery(pull_number=1))
    assert [item.round_index for item in history.rounds] == list(range(31, 81))
    assert history.earlier_rounds == 30
    assert history.truncated is True
    assert len(history.records) == 1
