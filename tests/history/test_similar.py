"""Finding earlier findings like one, and how they ended."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError

from tests.history.query_support import (
    CACHE_FP,
    LOOP_FP,
    RETRY_FP,
    RETRY_PATH,
    RETRY_TEXT,
    TIMEOUT_FP,
    LazyModule,
    build_index,
    demo_records,
    keys,
)

if TYPE_CHECKING:
    from pathlib import Path

query = LazyModule("mergecraft.history.query")
pytestmark = pytest.mark.xfail(strict=True, reason="green after W2")


@pytest.fixture
def demo(index_path: Path) -> Path:
    """Return the demo index."""
    return build_index(index_path, demo_records())


def _similar(index: Path, **fields: Any) -> Any:
    return query.similar_findings(index, query.SimilarQuery(**fields))


@pytest.mark.parametrize(
    "source",
    [{"fingerprint": RETRY_FP, "pull_number": 7}, {"path": RETRY_PATH, "text": RETRY_TEXT}],
)
def test_same_fingerprint_other_pr_ranks_first(demo: Path, source: dict[str, Any]) -> None:
    result = _similar(demo, **source)
    assert keys(result)[0] == (9, RETRY_FP)
    assert result.records[0].relation == "same_fingerprint"


def test_same_path_ranks_before_lexical_neighbour(demo: Path) -> None:
    result = _similar(demo, fingerprint=RETRY_FP, pull_number=7)
    # The other finding on the path shares only "the"; the loop shares "retry budget".
    assert keys(result)[:3] == [(9, RETRY_FP), (9, TIMEOUT_FP), (9, LOOP_FP)]
    assert [item.relation for item in result.records[:3]] == [
        "same_fingerprint",
        "same_path",
        "similar_text",
    ]


def test_same_pr_excluded_by_default(demo: Path) -> None:
    default = _similar(demo, fingerprint=TIMEOUT_FP)
    assert {number for number, _ in keys(default)} == {7, 8}
    asked = _similar(demo, fingerprint=TIMEOUT_FP, include_same_pull=True)
    assert (9, RETRY_FP) in keys(asked)
    assert (9, TIMEOUT_FP) not in keys(asked), "a finding is not its own neighbour"


def test_newest_holder_of_a_fingerprint_is_the_source(demo: Path) -> None:
    result = _similar(demo, fingerprint=RETRY_FP)
    assert keys(result)[0] == (7, RETRY_FP)
    assert 9 not in {number for number, _ in keys(result)}


def test_path_and_text_of_a_named_pull_request_exclude_it(demo: Path) -> None:
    result = _similar(demo, path=RETRY_PATH, text=RETRY_TEXT, pull_number=9)
    assert keys(result)[0] == (7, RETRY_FP)
    assert 9 not in {number for number, _ in keys(result)}


def test_outcome_counts_match_returned_set(demo: Path) -> None:
    result = _similar(demo, path=RETRY_PATH, text=RETRY_TEXT)
    assert len(result.records) == 5
    assert result.outcome_counts == {
        "fixed": 2,
        "ignored": 1,
        "rejected": 1,
        "stale": 1,
    }
    one = _similar(demo, path=RETRY_PATH, text=RETRY_TEXT, limit=1)
    assert (len(one.records), one.outcome_counts, one.more_records) == (1, {"ignored": 1}, True)


def test_unrelated_text_returns_nothing(demo: Path) -> None:
    result = _similar(demo, path="src/none.py", text="Zebra xylophone")
    assert (keys(result), result.outcome_counts) == ([], {})
    assert keys(_similar(demo, path="src/none.py", text="*")) == []
    assert keys(_similar(demo, path="src/none.py", text="tenant OR *")) == [(8, CACHE_FP)]


@pytest.mark.parametrize(
    "source", [{"fingerprint": "0" * 24}, {"fingerprint": CACHE_FP, "pull_number": 7}]
)
def test_unknown_fingerprint_is_typed_error(demo: Path, source: dict[str, Any]) -> None:
    with pytest.raises(query.HistoryQueryError) as caught:
        _similar(demo, **source)
    assert caught.value.code == "unknown_fingerprint"


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"path": RETRY_PATH},
        {"text": RETRY_TEXT},
        {"fingerprint": RETRY_FP, "text": RETRY_TEXT},
        {"fingerprint": "not a fingerprint"},
        {"path": RETRY_PATH, "text": "  "},
    ],
)
def test_input_is_a_fingerprint_or_a_path_with_text(fields: dict[str, Any]) -> None:
    assert query.SimilarQuery(fingerprint=RETRY_FP).limit == 10
    with pytest.raises(ValidationError):
        query.SimilarQuery(**fields)
