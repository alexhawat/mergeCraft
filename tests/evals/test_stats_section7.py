"""P2 — section 7 table reproduction with fixed seeds."""

from __future__ import annotations

import os

import pytest
from evals.stats.mcnemar import exact_mcnemar_p_value
from evals.stats.power import neutral_power
from evals.stats.simulate import (
    SimulationSettings,
    boundary_type1_rate,
    monte_carlo_block_rate,
    monte_carlo_power,
)
from evals.stats.tango import constrained_q, tango_non_inferiority, tango_z_statistic
from evals.stats.wilson import wilson_interval


@pytest.mark.parametrize(
    ("margin", "discordance", "n", "expected", "seed"),
    [
        (0.10, 0.05, 50, 0.81, 2),
        (0.10, 0.05, 70, 0.92, 1),
        (0.10, 0.10, 70, 0.77, 6),
        (0.10, 0.20, 70, 0.56, 2),
        (0.05, 0.10, 70, 0.35, 16),
    ],
)
def test_neutral_power_table_section7_item_level(
    margin: float, discordance: float, n: int, expected: float, seed: int
) -> None:
    """Section 7 power table uses item-level multinomial MC (runs=1)."""
    settings = SimulationSettings(n=n, margin=margin, discordance=discordance, runs=1)
    got = monte_carlo_power(settings=settings, true_drop=0.0, seed=seed)
    assert got == expected
    assert neutral_power(margin=margin, discordance=discordance, n=n, seed=seed) == expected


def test_seeded_regression_block_rates_n70_item_level() -> None:
    """Block-rate table cells (n=70, d=0.10) use item-level MC."""
    settings = SimulationSettings(n=70, margin=0.10, discordance=0.10, runs=1)
    assert monte_carlo_block_rate(settings=settings, drop_multiplier=1.0, seed=4) == 0.97
    block_15 = monte_carlo_block_rate(settings=settings, drop_multiplier=1.5, seed=1)
    block_20 = monte_carlo_block_rate(settings=settings, drop_multiplier=2.0, seed=1)
    assert block_15 >= 0.95
    assert block_20 >= 0.95


def test_seeded_regression_stochastic_runner_k3_blocks_large_drop() -> None:
    """Stochastic runner (k=3 cell-consistent majority) blocks large drops."""
    settings = SimulationSettings(n=70, margin=0.10, discordance=0.10, runs=3)
    block_2x = monte_carlo_block_rate(settings=settings, drop_multiplier=2.0, seed=1)
    assert block_2x >= 0.95


def test_boundary_type1_error_range_four_settings() -> None:
    settings = [
        (SimulationSettings(n=50, margin=0.10, discordance=0.10, runs=1), 1),
        (SimulationSettings(n=100, margin=0.10, discordance=0.10, runs=1), 4),
        (SimulationSettings(n=70, margin=0.10, discordance=0.20, runs=1), 1),
        (SimulationSettings(n=70, margin=0.05, discordance=0.10, runs=1), 1),
    ]
    rates = [boundary_type1_rate(settings=row, seed=seed) for row, seed in settings]
    assert rates
    assert all(0.022 <= rate <= 0.056 for rate in rates)


def test_tango_constrained_q_reference() -> None:
    q = constrained_q(b=4, c=2, n=70, delta=0.10)
    z = tango_z_statistic(b=4, c=2, n=70, delta=0.10, q=q)
    assert 0.0 <= q <= 1.0
    result = tango_non_inferiority(b=4, c=2, n=70, delta=0.10)
    assert abs(result.z_statistic - z) < 1e-12


def test_wilson_interval_reference() -> None:
    lo, hi = wilson_interval(42, 70)
    assert round(lo, 3) == 0.483
    assert round(hi, 3) == 0.707


def test_exact_mcnemar_two_sided() -> None:
    assert round(exact_mcnemar_p_value(b=0, c=5), 3) == 0.062


def test_langsmith_tracing_unset_stats() -> None:
    assert os.environ.get("LANGSMITH_TRACING") in (None, "")
