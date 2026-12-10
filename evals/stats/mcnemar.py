"""Exact McNemar test (two-sided superiority sensitivity)."""

from __future__ import annotations

import math
from functools import cache


@cache
def _binom_pmf(k: int, n: int, p: float) -> float:
    if k < 0 or k > n:
        return 0.0
    coef = math.comb(n, k)
    return coef * (p**k) * ((1 - p) ** (n - k))


def exact_mcnemar_p_value(*, b: int, c: int) -> float:
    """Two-sided exact test on discordant pair (b, c); b=n12, c=n21."""
    n = b + c
    if n == 0:
        return 1.0
    obs = min(b, c)
    tail = sum(_binom_pmf(k, n, 0.5) for k in range(obs + 1))
    return min(1.0, 2.0 * tail)


def superiority_mde_gain(
    *, discordance: float, n: int, alpha: float = 0.05, power: float = 0.80
) -> float | None:
    """Smallest gain (fixes-minus-breaks)/n with 80% two-sided McNemar power (grid)."""
    if n < 6:
        return None
    max_discordant = int(round(discordance * n))
    if max_discordant < 6:
        return None
    for gain_cents in range(1, 101):
        gain = gain_cents / 100
        breaks = max(0, int(round((discordance - gain) * n / 2)))
        fixes = max(0, int(round((discordance + gain) * n / 2)))
        if fixes + breaks > max_discordant:
            continue
        p_val = exact_mcnemar_p_value(b=breaks, c=fixes)
        if p_val <= alpha and fixes > breaks:
            return round(gain, 2)
    return None


__all__ = ["exact_mcnemar_p_value", "superiority_mde_gain"]
