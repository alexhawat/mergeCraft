"""Tango score non-inferiority test for paired binary outcomes (section 7)."""

from __future__ import annotations

import math

from pydantic import BaseModel, ConfigDict

_Z_ALPHA_005 = -1.645  # one-sided 0.05 rejection threshold (spec)


class TangoResult(BaseModel):
    """Result of the Tango NI test."""

    model_config = ConfigDict(extra="forbid")

    b: int
    c: int
    n: int
    delta: float
    q: float
    z_statistic: float
    reject_non_inferiority_null: bool
    passes_gate: bool


def constrained_q(*, b: int, c: int, n: int, delta: float) -> float:
    """Constrained MLE of p21 under H0: p12 - p21 = delta (Tango 1998)."""
    if n <= 0:
        return 0.0
    a_coef = 2 * n
    b_coef = -b - c + (2 * n - b + c) * delta
    c_coef = -c * delta * (1.0 - delta)
    disc = b_coef * b_coef - 4 * a_coef * c_coef
    if disc < 0:
        return max(c / n, 0.0)
    root = (math.sqrt(disc) - b_coef) / (2 * a_coef)
    return min(max(root, 0.0), 1.0)


def tango_z_statistic(*, b: int, c: int, n: int, delta: float, q: float | None = None) -> float:
    """Score statistic Z = (b - c - n*delta) / sqrt(n*(2*q + delta - delta^2))."""
    if n <= 0:
        return 0.0
    q_hat = constrained_q(b=b, c=c, n=n, delta=delta) if q is None else q
    denom = n * (2 * q_hat + delta - delta * delta)
    if denom <= 0:
        return 0.0
    return (b - c - n * delta) / math.sqrt(denom)


def tango_non_inferiority(
    *,
    b: int,
    c: int,
    n: int,
    delta: float = 0.10,
    z_alpha: float = _Z_ALPHA_005,
) -> TangoResult:
    """Test H0: true drop >= delta; pass when Z <= z_alpha (non-inferior)."""
    q = constrained_q(b=b, c=c, n=n, delta=delta)
    z = tango_z_statistic(b=b, c=c, n=n, delta=delta, q=q)
    reject = z <= z_alpha
    return TangoResult(
        b=b,
        c=c,
        n=n,
        delta=delta,
        q=q,
        z_statistic=z,
        reject_non_inferiority_null=reject,
        passes_gate=reject,
    )


__all__ = ["TangoResult", "constrained_q", "tango_non_inferiority", "tango_z_statistic"]
