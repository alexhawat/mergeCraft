"""Each retrieval metric against a value worked out by hand."""

from __future__ import annotations

import importlib
import importlib.util
import math
from typing import Any

import pytest


class _Lazy:
    """Load the module on first use, so a missing one fails an assertion."""

    def __init__(self, dotted: str) -> None:
        self._dotted = dotted

    def __getattr__(self, name: str) -> Any:
        assert _exists(self._dotted), f"{self._dotted} is not implemented"
        return getattr(importlib.import_module(self._dotted), name)


def _exists(dotted: str) -> bool:
    package, _, _ = dotted.rpartition(".")
    return bool(importlib.util.find_spec(package) and importlib.util.find_spec(dotted))


metrics: Any = _Lazy("evals.history_retrieval.metrics")
pytestmark = pytest.mark.xfail(reason="pending: retrieval metrics", strict=False)

RELEVANT = {"1#aa": 2, "2#bb": 1, "3": 1}


def test_recall_at_k_hand_computed() -> None:
    # Two of the three relevant records are in the first five; the third is sixth.
    ranked = ["9", "1#aa", "8", "2#bb", "7", "3"]
    assert metrics.recall_at_k(ranked, RELEVANT, 5) == pytest.approx(2 / 3)
    assert metrics.recall_at_k(ranked, RELEVANT, 6) == 1.0
    assert metrics.recall_at_k(ranked, RELEVANT, 1) == 0.0


def test_ndcg_graded_hand_computed() -> None:
    # Gain is 2^grade - 1: 1 for grade 1 at rank 1, 3 for grade 2 at rank 3.
    # DCG = 1/log2(2) + 3/log2(4) = 1 + 1.5 = 2.5
    # Best order = 3/log2(2) + 1/log2(3) = 3 + 0.6309297536 = 3.6309297536
    ranked = ["2#bb", "9", "1#aa"]
    assert metrics.ndcg_at_k(ranked, {"1#aa": 2, "2#bb": 1}, 10) == pytest.approx(
        2.5 / 3.6309297536
    )


def test_ndcg_cuts_the_ideal_order_at_k_too() -> None:
    # With k = 1 the best possible gain is one grade 2 record, not all three.
    assert metrics.ndcg_at_k(["1#aa"], RELEVANT, 1) == 1.0
    assert metrics.ndcg_at_k(["2#bb", "1#aa"], RELEVANT, 1) == pytest.approx(1 / 3)


def test_ndcg_is_one_for_ideal_order_and_zero_for_none() -> None:
    assert metrics.ndcg_at_k(["1#aa", "2#bb", "3", "9"], RELEVANT, 10) == pytest.approx(1.0)
    assert metrics.ndcg_at_k(["9", "8"], RELEVANT, 10) == 0.0
    assert metrics.ndcg_at_k([], RELEVANT, 10) == 0.0


def test_reciprocal_rank() -> None:
    assert metrics.reciprocal_rank(["9", "8", "2#bb", "1#aa"], RELEVANT) == pytest.approx(1 / 3)
    assert metrics.reciprocal_rank(["9"], RELEVANT) == 0.0


def test_no_relevant_rows_is_an_error_not_a_zero() -> None:
    for call in (
        lambda: metrics.recall_at_k(["1"], {}, 5),
        lambda: metrics.ndcg_at_k(["1"], {}, 5),
        lambda: metrics.reciprocal_rank(["1"], {}),
    ):
        with pytest.raises(ValueError, match="no relevant record"):
            call()


def test_repeated_result_is_an_error() -> None:
    with pytest.raises(ValueError, match="twice"):
        metrics.recall_at_k(["1#aa", "1#aa"], RELEVANT, 5)


def test_bootstrap_interval_is_seeded_and_contains_the_mean() -> None:
    values = [0.0, 0.25, 0.5, 1.0, 1.0, 0.0, 0.75, 0.5]
    mean = math.fsum(values) / len(values)
    low, high = metrics.bootstrap_mean_interval(values, seed=7)
    assert low < mean < high
    assert (low, high) == metrics.bootstrap_mean_interval(values, seed=7)
    assert (low, high) != metrics.bootstrap_mean_interval(values, seed=8)
    assert metrics.bootstrap_mean_interval([0.5, 0.5], seed=7) == (0.5, 0.5)
    with pytest.raises(ValueError, match="empty"):
        metrics.bootstrap_mean_interval([], seed=7)
