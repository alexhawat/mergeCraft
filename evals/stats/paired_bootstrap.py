"""Paired bootstrap on per-item baseline/candidate pass indicators."""

from __future__ import annotations

import random
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence


def paired_bootstrap_drop_ci(
    baseline_pass: Sequence[bool],
    candidate_pass: Sequence[bool],
    *,
    n_resamples: int = 2000,
    seed: int = 1379,
    alpha: float = 0.05,
) -> tuple[float, float]:
    """Percentile CI for drop = (b-c)/n on paired items."""
    if len(baseline_pass) != len(candidate_pass):
        msg = "baseline and candidate lengths must match"
        raise ValueError(msg)
    n = len(baseline_pass)
    if n == 0:
        return (0.0, 0.0)
    rng = random.Random(seed)
    drops: list[float] = []
    for _ in range(n_resamples):
        idxs = [rng.randrange(n) for _ in range(n)]
        b = sum(1 for i in idxs if baseline_pass[i] and not candidate_pass[i])
        c = sum(1 for i in idxs if not baseline_pass[i] and candidate_pass[i])
        drops.append((b - c) / n)
    drops.sort()
    lo = drops[int((alpha / 2) * n_resamples)]
    hi = drops[int((1 - alpha / 2) * n_resamples) - 1]
    return (lo, hi)


__all__ = ["paired_bootstrap_drop_ci"]
