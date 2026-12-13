"""Majority of k binary runs per item."""

from __future__ import annotations

import random  # noqa: TC003 — RNG draws


def majority_pass(*, passes: int, runs: int) -> bool:
    """Return whether passes >= ceil(runs/2)."""
    return passes * 2 >= runs


def item_pass_counts(
    rng: random.Random,
    *,
    n: int,
    pi_baseline: float,
    pi_candidate: float,
    runs: int = 3,
) -> tuple[int, int, int]:
    """Simulate n items; return (b, c, n) on majority-of-runs outcomes."""
    b = c = 0
    for _ in range(n):
        base_passes = sum(rng.random() < pi_baseline for _ in range(runs))
        cand_passes = sum(rng.random() < pi_candidate for _ in range(runs))
        base_pass = majority_pass(passes=base_passes, runs=runs)
        cand_pass = majority_pass(passes=cand_passes, runs=runs)
        if base_pass and not cand_pass:
            b += 1
        elif not base_pass and cand_pass:
            c += 1
    return b, c, n


__all__ = ["item_pass_counts", "majority_pass"]
