"""Confidence intervals for detection eval aggregates."""

from __future__ import annotations

import math
import random
from statistics import NormalDist
from typing import TYPE_CHECKING

from mergecraft.evals.campaign_metrics import BOOTSTRAP_SAMPLES, BOOTSTRAP_SEED
from mergecraft.evals.publication import _percentile

if TYPE_CHECKING:
    from collections.abc import Sequence


def wilson_interval(
    successes: int,
    n: int,
    *,
    alpha: float = 0.05,
) -> tuple[float, float] | None:
    """Wilson score interval for a binomial proportion at ``1 - alpha``."""
    if n <= 0:
        return None
    z = NormalDist().inv_cdf(1 - alpha / 2)
    phat = successes / n
    denom = 1 + z * z / n
    centre = phat + z * z / (2 * n)
    margin = z * math.sqrt((phat * (1 - phat) + z * z / (4 * n)) / n)
    lower = (centre - margin) / denom
    upper = (centre + margin) / denom
    return (max(0.0, lower), min(1.0, upper))


def bootstrap_rate_ci(
    indicators: Sequence[bool],
    *,
    n_resamples: int = BOOTSTRAP_SAMPLES,
    seed: int = BOOTSTRAP_SEED,
    alpha: float = 0.05,
) -> tuple[float, float] | None:
    """Percentile bootstrap CI for the mean of boolean indicators (e.g. clean FP)."""
    if not indicators:
        return None
    if len(indicators) < 2:
        rate = sum(1 for x in indicators if x) / len(indicators)
        return (rate, rate)
    rng = random.Random(seed)
    n = len(indicators)
    samples: list[float] = []
    for _ in range(n_resamples):
        draw = [indicators[rng.randrange(n)] for _ in range(n)]
        samples.append(sum(1 for x in draw if x) / n)
    return (_percentile(samples, alpha / 2), _percentile(samples, 1 - alpha / 2))


__all__ = ["bootstrap_rate_ci", "wilson_interval"]
