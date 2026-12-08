"""Model dispatch and provider budget shared by review entry points."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from mergecraft.agents.resolution.chain import run_with_model_chain

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from mergecraft.agents.resolution.credentials import SlotBinding
    from mergecraft.agents.shared import AgentResult
    from mergecraft.config.settings import RepoSettings
    from mergecraft.jev.cost import TokenBudget
    from mergecraft.mcp.tool_state import ToolState


def resolve_review_provider_budget(
    *,
    model: str,
    max_tokens: int,
    enforce_ceiling: bool = False,
) -> TokenBudget:
    """Use the current review budget or start a provider budget for this dispatch."""
    from mergecraft.agents.token_budget import current_run_budget, token_budget_for

    return current_run_budget() or token_budget_for(
        model=model,
        max_tokens=max_tokens,
        advisory=not enforce_ceiling,
    )


@dataclass(frozen=True, slots=True)
class ReviewerDispatchResult:
    """The reviewer result and its winning model slug."""

    winning_slug: str | None
    agent_result: AgentResult


async def dispatch_reviewer(
    settings: RepoSettings,
    *,
    model_head: str | None,
    model_pin: bool,
    tool_state: ToolState,
    run_once: Callable[[str], Awaitable[AgentResult]],
    single_attempt: Callable[[], Awaitable[tuple[str | None, AgentResult]]] | None = None,
) -> ReviewerDispatchResult:
    """Dispatch the configured model chain or an explicitly selected single attempt.

    Args:
        settings: Resolved settings for the reviewer and fallback chain.
        model_head: Model requested at the head of the chain.
        model_pin: Whether to collapse the chain to one model.
        tool_state: Shared evidence and terminal submission state.
        run_once: How this entry point runs one fallback candidate.
        single_attempt: Standalone attempt when the entry point bypasses the chain.

    Returns:
        The attempt result and its selected or winning model slug.
    """
    if single_attempt is not None:
        winning_slug, agent_result = await single_attempt()
        return ReviewerDispatchResult(winning_slug, agent_result)
    from mergecraft.agents.resolution.credentials import bound_credential_env_names
    from mergecraft.utils.secrets import bound_credential_env_scope

    slots = _primary_slots(settings)
    with bound_credential_env_scope(bound_credential_env_names(settings)):
        winning_slug, agent_result = await run_with_model_chain(
            settings=settings,
            run_once=run_once,
            head=model_head,
            pin=model_pin,
            tool_state=tool_state,
            slots=slots,
        )
    return ReviewerDispatchResult(winning_slug, agent_result)


def _primary_slots(settings: RepoSettings) -> list[SlotBinding] | None:
    """Return the primary reviewer's bound positions, or ``None`` when unbound.

    A bound primary runs the binding's own ``modelChain`` so the same model may
    appear twice with two keys; an unbound primary keeps today's effective
    chain exactly.
    """
    from mergecraft.agents.registry import AgentRole, load_registry
    from mergecraft.agents.resolution.credentials import SlotBinding

    registry = load_registry(settings=settings)
    primary = registry.resolve_roles(AgentRole.reviewer)[0]
    if not primary.credential_env:
        return None
    # Fail closed when a bound position has no API-key target, before a
    # provider is started with a key the run cannot place.
    registry.validate()
    return [
        SlotBinding(slug=slug, source=source, agent_id=primary.agent_id)
        for slug, source in zip(primary.model_chain, primary.credential_env, strict=True)
    ]
