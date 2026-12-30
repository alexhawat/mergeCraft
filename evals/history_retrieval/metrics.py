"""Recall@k, nDCG@k, reciprocal rank and a bootstrap interval of their mean.

A record is named by its key and ``relevant`` maps keys to grades: 2 answers the
question, 1 is related to it.
"""

from __future__ import annotations

import math
import random
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


def _check(ranked: Sequence[str], relevant: Mapping[str, int]) -> None:
    """Refuse input for which a score would be meaningless."""
    if not relevant:
        msg = "no relevant record: the question cannot be scored"
        raise ValueError(msg)
    if len(set(ranked)) != len(ranked):
        msg = "a result list names a record twice"
        raise ValueError(msg)


def recall_at_k(ranked: Sequence[str], relevant: Mapping[str, int], k: int) -> float:
    """Return the share of relevant records among the first ``k`` results."""
    _check(ranked, relevant)
    return sum(key in relevant for key in ranked[:k]) / len(relevant)


def _discounted_gain(grades: Sequence[int]) -> float:
    """Return the gain of grades in rank order, each worth less further down."""
    return math.fsum((2**grade - 1) / math.log2(rank + 1) for rank, grade in enumerate(grades, 1))


def ndcg_at_k(ranked: Sequence[str], relevant: Mapping[str, int], k: int) -> float:
    """Return the discounted gain of the first ``k`` results over the best possible one."""
    _check(ranked, relevant)
    best = _discounted_gain(sorted(relevant.values(), reverse=True)[:k])
    return _discounted_gain([relevant.get(key, 0) for key in ranked[:k]]) / best


def reciprocal_rank(ranked: Sequence[str], relevant: Mapping[str, int]) -> float:
    """Return 1 over the rank of the first relevant result, or 0 when there is none."""
    _check(ranked, relevant)
    return next((1 / rank for rank, key in enumerate(ranked, 1) if key in relevant), 0.0)


def bootstrap_mean_interval(
    values: Sequence[float], *, seed: int, n_resamples: int = 2000, alpha: float = 0.05
) -> tuple[float, float]:
    """Return a percentile interval of the mean, resampling whole questions.

    ``evals.stats.paired_bootstrap`` compares pass and fail of two runs. These
    scores are fractions of one run, so its statistic does not apply.
    """
    if not values:
        msg = "empty sample: there is no mean to bound"
        raise ValueError(msg)
    rng = random.Random(seed)
    count = len(values)
    means = sorted(math.fsum(rng.choices(values, k=count)) / count for _ in range(n_resamples))
    low = means[int((alpha / 2) * n_resamples)]
    high = means[int((1 - alpha / 2) * n_resamples) - 1]
    return low, high
