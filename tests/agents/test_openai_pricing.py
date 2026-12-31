"""Codex list-price estimates: published rates, labelling and unknown prices."""

from __future__ import annotations

import pytest

from mergecraft.agents.curated_model_catalog import apply_catalog_cost_to_usage
from mergecraft.agents.openai_pricing import CODEX_ESTIMATED_COST_NOTE, estimate_codex_cost
from mergecraft.agents.shared import AgentUsage
from mergecraft.utils.review_cost import recorded_run_cost

TERRA = "openai/gpt-6.1-terra"


def _usage(agent: str = "codex", cost_usd: float | None = None) -> AgentUsage:
    return AgentUsage(
        agent=agent,
        input_tokens=1_000_000,
        output_tokens=100_000,
        cache_read_tokens=800_000,
        cost_usd=cost_usd,
    )


def test_cached_input_is_priced_once_at_the_cached_rate() -> None:
    cost = estimate_codex_cost(
        model=TERRA, input_tokens=1_000_000, output_tokens=100_000, cache_read_tokens=800_000
    )
    assert cost == pytest.approx(0.2 * 1.00 + 0.8 * 0.05 + 0.1 * 5.00)


@pytest.mark.parametrize(
    ("model", "tokens"),
    [
        (None, (10, 1, 0)),
        ("openai/gpt-6.2-sol", (10, 1, 0)),
        ("openrouter/openai/gpt-6.1-terra", (10, 1, 0)),
        (TERRA, (-1, 1, 0)),
        (TERRA, (10, 1, 11)),
    ],
)
def test_unlisted_models_and_contradictory_counters_stay_unknown(
    model: str | None, tokens: tuple[int, int, int]
) -> None:
    given, written, cached = tokens
    assert (
        estimate_codex_cost(
            model=model, input_tokens=given, output_tokens=written, cache_read_tokens=cached
        )
        is None
    )


def test_a_codex_review_records_an_available_cost_marked_as_an_estimate() -> None:
    priced = apply_catalog_cost_to_usage(_usage(), model=TERRA)
    recorded = recorded_run_cost([priced])
    assert recorded.amount_usd == pytest.approx(0.74)
    assert recorded.availability == "available"
    assert recorded.notes == (CODEX_ESTIMATED_COST_NOTE,)


def test_a_reported_cost_is_never_replaced_by_an_estimate() -> None:
    usage = _usage(cost_usd=0.01)
    assert apply_catalog_cost_to_usage(usage, model=TERRA) == usage


@pytest.mark.parametrize(
    ("agent", "model"), [("codex", "openai/gpt-6.2-sol"), ("opencode", TERRA), ("codex", None)]
)
def test_a_review_without_a_known_price_records_no_cost(agent: str, model: str | None) -> None:
    usage = _usage(agent)
    assert apply_catalog_cost_to_usage(usage, model=model) == usage
    assert recorded_run_cost([usage]).availability == "unavailable"
