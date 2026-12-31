"""Published OpenAI list-price estimates for Codex reviews that report no cost.

Module: mergecraft.agents.openai_pricing
Depends: mergecraft.models

Exports:
    Functions:
        estimate_codex_cost — Price one Codex review's token totals in USD.

The rates are the ``list_price`` entries of the model catalog.

The Codex CLI reports tokens but never a cost, with an API key or a ChatGPT
login. The estimate is what the tokens would cost at standard API list prices.
A ChatGPT subscription is billed separately and not per review.

Codex reports totals for the whole review, so a single request above the
long-context threshold cannot be told apart. All tokens are priced at the
short-context rates, which understates a review that had such a request.
"""

from __future__ import annotations

from mergecraft.models import PROVIDERS

CODEX_ESTIMATED_COST_NOTE = (
    "includes Codex cost estimated at OpenAI list prices; a ChatGPT subscription is "
    "billed separately"
)


def estimate_codex_cost(
    *,
    model: str | None,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int,
) -> float | None:
    """Estimate one review's cost from the totals Codex reported.

    Args:
        model (str | None): Fully qualified provider/model; no aliases.
        input_tokens (int): All input tokens, cached ones included.
        output_tokens (int): Output tokens, reasoning included.
        cache_read_tokens (int): The cached part of ``input_tokens``.

    Returns:
        float | None: The estimate, or None when the model has no listed price
        here or the counters contradict each other.

    Examples:
        >>> estimate_codex_cost(
        ...     model="openai/gpt-6.1-terra",
        ...     input_tokens=1_000_000,
        ...     output_tokens=100_000,
        ...     cache_read_tokens=800_000,
        ... )
        0.74
    """
    rates = next(
        (
            entry.list_price
            for entry in PROVIDERS["openai"].models.values()
            if entry.resolve == model
        ),
        None,
    )
    if rates is None:
        return None
    if min(input_tokens, output_tokens, cache_read_tokens) < 0 or cache_read_tokens > input_tokens:
        return None
    input_rate, cached_rate, output_rate = rates
    return (
        (input_tokens - cache_read_tokens) * input_rate
        + cache_read_tokens * cached_rate
        + output_tokens * output_rate
    ) / 1_000_000
