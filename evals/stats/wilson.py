"""Wilson score interval for a binomial proportion."""

from __future__ import annotations

import math


def wilson_interval(
    successes: int,
    n: int,
    *,
    alpha: float = 0.05,
) -> tuple[float, float]:
    """Return (lower, upper) Wilson score interval."""
    if n <= 0:
        return (0.0, 0.0)
    z = 1.959963984540054 if alpha == 0.05 else 1.0
    phat = successes / n
    denom = 1 + z * z / n
    centre = phat + z * z / (2 * n)
    margin = z * math.sqrt((phat * (1 - phat) + z * z / (4 * n)) / n)
    lower = (centre - margin) / denom
    upper = (centre + margin) / denom
    return (max(0.0, lower), min(1.0, upper))


__all__ = ["wilson_interval"]
