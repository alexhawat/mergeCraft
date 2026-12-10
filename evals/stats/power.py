"""Power and minimum-n helpers for section 7 tables."""

from __future__ import annotations

from evals.stats.simulate import SimulationSettings, monte_carlo_power


def neutral_power(
    *,
    margin: float,
    discordance: float,
    n: int,
    seed: int,
    reps: int = 4000,
) -> float:
    """Power at true drop 0 (neutral change)."""
    settings = SimulationSettings(n=n, margin=margin, discordance=discordance)
    return monte_carlo_power(settings=settings, true_drop=0.0, reps=reps, seed=seed)


def minimum_n_for_power(
    *,
    margin: float,
    discordance: float,
    target: float = 0.90,
    seed: int,
    grid: tuple[int, ...] = (50, 70, 100, 200, 300, 400, 800),
) -> int | None:
    """Smallest n in grid with neutral power >= target."""
    for n in grid:
        if neutral_power(margin=margin, discordance=discordance, n=n, seed=seed) >= target:
            return n
    return None


__all__ = ["minimum_n_for_power", "neutral_power"]
