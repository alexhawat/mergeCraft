"""Cost estimate for live detection runs."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CostEstimate:
    cases: int
    repeats: int
    estimated_input_tokens_per_review: int
    estimated_output_tokens_per_review: int
    price_per_million_input_usd: float
    price_per_million_output_usd: float

    @property
    def reviews(self) -> int:
        return self.cases * self.repeats

    @property
    def estimated_total_usd(self) -> float:
        inp = self.reviews * self.estimated_input_tokens_per_review
        out = self.reviews * self.estimated_output_tokens_per_review
        return (inp / 1_000_000) * self.price_per_million_input_usd + (
            out / 1_000_000
        ) * self.price_per_million_output_usd

    def format_human(self) -> str:
        return (
            f"cases={self.cases} repeats={self.repeats} reviews={self.reviews}; "
            f"tokens≈{self.estimated_input_tokens_per_review} in + "
            f"{self.estimated_output_tokens_per_review} out per review; "
            f"estimated total ${self.estimated_total_usd:.4f}"
        )


def default_cost_estimate(*, cases: int, repeats: int) -> CostEstimate:
    """Conservative placeholder pricing for operator confirmation."""
    return CostEstimate(
        cases=cases,
        repeats=repeats,
        estimated_input_tokens_per_review=80_000,
        estimated_output_tokens_per_review=4_000,
        price_per_million_input_usd=2.50,
        price_per_million_output_usd=10.00,
    )


__all__ = ["CostEstimate", "default_cost_estimate"]
