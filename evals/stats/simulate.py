"""Seeded stochastic gate simulation (section 7 tables)."""

from __future__ import annotations

import random
from dataclasses import dataclass

from evals.stats.tango import tango_non_inferiority


@dataclass(frozen=True)
class SimulationSettings:
    """Generative parameters aligned with section 7 notation."""

    n: int
    margin: float
    discordance: float
    concordant_pass_share: float = 0.92
    runs: int = 3


def _multinomial_bc(
    rng: random.Random,
    *,
    n: int,
    discordance: float,
    true_drop: float,
    concordant_pass_share: float,
) -> tuple[int, int]:
    """One (b,c) via cell probabilities with p12-p21=true_drop and p12+p21=discordance."""
    drop = max(-discordance, min(discordance, true_drop))
    p12 = max(0.0, (discordance + drop) / 2)
    p21 = max(0.0, (discordance - drop) / 2)
    p11 = max(0.0, (1.0 - discordance) * concordant_pass_share)
    p22 = max(0.0, 1.0 - p11 - p12 - p21)
    b = c = 0
    for _ in range(n):
        u = rng.random()
        if u < p11:
            continue
        u -= p11
        if u < p12:
            b += 1
        elif u < p12 + p21:
            c += 1
    return b, c


def _majority_bc_from_marginals(
    rng: random.Random,
    *,
    n: int,
    pi_b: float,
    pi_c: float,
    runs: int,
) -> tuple[int, int]:
    """k-run majority per item from independent marginal pass probabilities."""
    b = c = 0
    for _ in range(n):
        base_majority = sum(rng.random() < pi_b for _ in range(runs)) * 2 >= runs
        cand_majority = sum(rng.random() < pi_c for _ in range(runs)) * 2 >= runs
        if base_majority and not cand_majority:
            b += 1
        elif not base_majority and cand_majority:
            c += 1
    return b, c


def simulate_bc(
    rng: random.Random,
    settings: SimulationSettings,
    *,
    true_drop: float,
) -> tuple[int, int]:
    """Draw one (b, c) pair under stochastic majority-of-k replay."""
    if settings.runs <= 1:
        return _multinomial_bc(
            rng,
            n=settings.n,
            discordance=settings.discordance,
            true_drop=true_drop,
            concordant_pass_share=settings.concordant_pass_share,
        )
    pi_b = 0.5 + settings.discordance / 2
    pi_c = pi_b - true_drop
    pi_c = max(0.01, min(0.99, pi_c))
    pi_b = max(0.01, min(0.99, pi_b))
    return _majority_bc_from_marginals(rng, n=settings.n, pi_b=pi_b, pi_c=pi_c, runs=settings.runs)


def monte_carlo_power(
    *,
    settings: SimulationSettings,
    true_drop: float,
    reps: int = 4000,
    seed: int,
) -> float:
    """Fraction of reps where Tango NI passes (P(pass gate) at given true drop)."""
    rng = random.Random(seed)
    passes = 0
    for _ in range(reps):
        b, c = simulate_bc(rng, settings, true_drop=true_drop)
        if tango_non_inferiority(b=b, c=c, n=settings.n, delta=settings.margin).passes_gate:
            passes += 1
    return round(passes / reps, 2)


def monte_carlo_block_rate(
    *,
    settings: SimulationSettings,
    drop_multiplier: float,
    reps: int = 4000,
    seed: int,
) -> float:
    """Fraction of reps where the gate blocks (fails NI)."""
    rng = random.Random(seed)
    true_drop = drop_multiplier * settings.margin
    blocked = 0
    for _ in range(reps):
        b, c = simulate_bc(rng, settings, true_drop=true_drop)
        if not tango_non_inferiority(b=b, c=c, n=settings.n, delta=settings.margin).passes_gate:
            blocked += 1
    return round(blocked / reps, 2)


def boundary_type1_rate(
    *,
    settings: SimulationSettings,
    reps: int = 4000,
    seed: int,
) -> float:
    """Rejection rate when true drop equals margin (boundary)."""
    return monte_carlo_power(settings=settings, true_drop=settings.margin, reps=reps, seed=seed)


__all__ = [
    "SimulationSettings",
    "boundary_type1_rate",
    "monte_carlo_block_rate",
    "monte_carlo_power",
    "simulate_bc",
]
