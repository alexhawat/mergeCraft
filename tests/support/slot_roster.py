"""Scripted roster harness for a credential bound to each model-chain position.

The RED suite for a slot credential needs a reviewer whose chain has several
positions and whose provider key is taken from a per-position variable for one
attempt only. The helpers here build the same fixture the my-ci image test used
(three reviewers, an ``after:`` chain, one scripted agent) against the native
seams, so the chain and roster suites share one definition:

* :data:`A` / :data:`B` / :data:`C` are the three model slugs.
* :data:`SLOT_SOURCES` name the per-position variables; :data:`SLOT_VALUES`
  are their obvious placeholder values (never a real key, K-SAFE).
* :func:`slot_config` writes the ``agents:`` roster a test needs.
* :func:`make_slot_tool_context` / :func:`make_slot_base_context` build the
  run context and the budget tracker the roster executor charges.
* :func:`install_slot_fakes` replaces the provider seams with a scripted agent
  so no test reaches a provider, a binary or the network.
* :class:`RecordingSlotAgent` records ``(slug, value of the provider target)``
  for every attempt, so a test can assert which key each position ran with.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

from mergecraft.agents.registry import ResolvedAgentModel
from mergecraft.agents.shared import AgentResult, AgentRunContext
from mergecraft.config.settings import load_repo_settings
from mergecraft.mcp.context import PayloadEvent, RepoIdentity, ResolvedPayload, ToolContext
from mergecraft.mcp.tool_state import init_tool_state, record_reviewer_dispatch_run
from mergecraft.utils.github import GitHubClient
from mergecraft.utils.instructions import ResolvedInstructions
from mergecraft.utils.run_bounds import BudgetTracker, resolve_run_bounds
from tests.agents.conftest import make_agent_run_context

if TYPE_CHECKING:
    from collections.abc import Callable

    from _pytest.monkeypatch import MonkeyPatch

    from mergecraft.config.settings import RepoSettings
    from mergecraft.mcp.tool_state import ToolState

A = "anthropic/claude-sonnet"
B = "openai/gpt-5.3-codex"
C = "opencode-go/deepseek-v4.1-flash"

PRIMARY_ID = "mergecraft-reviewer"
SECONDARY_ID = "reviewer-2"
THIRD_ID = "reviewer-3"

SLOT_SOURCES: tuple[str, ...] = ("REVIEW_KEY_0", "REVIEW_KEY_1", "REVIEW_KEY_2")
SLOT_VALUES: dict[str, str] = {
    source: f"slot-key-{index}-DO-NOT-LEAK" for index, source in enumerate(SLOT_SOURCES)
}

#: The provider target each scripted agent reads for a slug.
_TARGET_MODULE = "mergecraft.agents.resolution.credentials"


def slot_target(slug: str, settings: RepoSettings) -> str:
    """Return the provider target variable for *slug* (product import deferred)."""
    from mergecraft.agents.resolution.credentials import slot_target as _slot_target

    return _slot_target(slug, settings)


def _positions(chain: tuple[str, ...], sources: tuple[str, ...] | None) -> str:
    models = "\n".join(f"      - {slug}" for slug in chain)
    if sources is None:
        return f"    modelChain:\n{models}"
    names = "\n".join(f"      - {source}" for source in sources)
    return f"    modelChain:\n{models}\n    credentialEnv:\n{names}\n"


def slot_config(
    *,
    second_chain: tuple[str, ...] = (A, B, C),
    second_sources: tuple[str, ...] = SLOT_SOURCES,
    third_chain: tuple[str, ...] = (C,),
    third_sources: tuple[str, ...] | None = (SLOT_SOURCES[0],),
    second_after: str | None = "reviewer",
    third_after: str | None = "reviewer-2",
    second_required: bool | None = None,
    third_required: bool | None = None,
) -> str:
    """Return the three-reviewer YAML fixture with bound secondary positions.

    ``third_sources=None`` leaves ``reviewer-3`` unbound, for a peer that
    shares a provider target with a bound reviewer in the same dispatch level.
    """
    after_second = f"    after: {second_after}\n" if second_after else ""
    after_third = f"    after: {third_after}\n" if third_after else ""
    required_second = f"    required: {str(second_required).lower()}\n" if second_required else ""
    required_third = f"    required: {str(third_required).lower()}\n" if third_required else ""
    return (
        "models:\n"
        f"  - {A}\n"
        "agents:\n"
        "  reviewer:\n"
        "    role: reviewer\n"
        "    modelChain:\n"
        f"      - {A}\n"
        "  reviewer-2:\n"
        "    role: reviewer\n"
        f"{after_second}{required_second}"
        f"{_positions(second_chain, second_sources)}"
        "  reviewer-3:\n"
        "    role: reviewer\n"
        f"{after_third}{required_third}"
        f"{_positions(third_chain, third_sources)}"
    )


def make_slot_tool_context(
    tmp_path: Any,
    *,
    budget_tracker: BudgetTracker | None = None,
) -> ToolContext:
    """Build the trusted run context the roster executor charges against."""
    state = init_tool_state(owner="local", name="demo", dir=str(tmp_path))
    tracker = budget_tracker or slot_budget_tracker(tmp_path)
    return ToolContext(
        agent_id="opencode",
        repo=RepoIdentity(owner="local", name="demo"),
        payload=ResolvedPayload(event=PayloadEvent(trigger="unknown"), shell="disabled"),
        github=GitHubClient(token=""),
        github_installation_token="",
        git_token="",
        api_token="",
        modes=(),
        tool_state=state,
        mcp_server_url="",
        tmpdir=str(tmp_path),
        trust_tier="trusted",
        budget_tracker=tracker,
    )


def slot_budget_tracker(tmp_path: Any) -> BudgetTracker:
    """Return a tracker sized by the fixture repository's run bounds."""
    settings = load_repo_settings(root=tmp_path, load_learnings_files=False)
    return BudgetTracker(resolve_run_bounds(settings=settings))


def make_slot_base_context(
    tmp_path: Any,
    state: ToolState,
    *,
    tracker: BudgetTracker | None = None,
) -> AgentRunContext:
    """Build the primary run context the secondary dispatch is derived from."""
    base = make_agent_run_context(tmp_path, resolved_model=A)
    return AgentRunContext(
        payload=base.payload,
        mcp_server_url="",
        tmpdir=str(tmp_path),
        subagent_denied_tools=(),
        instructions=ResolvedInstructions(system="review", user=""),
        tool_state=state,
        budget_tracker=tracker,
    )


def install_slot_fakes(monkeypatch: MonkeyPatch, agent: Any) -> None:
    """Replace provider/model/instructions seams with a scripted agent."""
    monkeypatch.setattr(
        "mergecraft.review.roster_execution.resolve_runtime_agent",
        lambda **_kwargs: agent,
    )
    monkeypatch.setattr(
        "mergecraft.review.roster_execution.resolve_model",
        lambda slug, respect_env_override=False: slug,
    )
    monkeypatch.setattr(
        "mergecraft.review.roster_execution.credential_status_for_slug",
        lambda *_args, **_kwargs: type("_Status", (), {"available": True})(),
    )
    # The bound position picker also checks the harness binary; the suite must not
    # depend on which model CLIs this machine happens to have installed.
    monkeypatch.setattr(
        "mergecraft.review.roster_execution.agent_binary_available",
        lambda _slug: True,
    )
    monkeypatch.setattr(
        "mergecraft.utils.instructions.resolve_instructions",
        lambda **_kwargs: ResolvedInstructions(system="review", user=""),
    )
    monkeypatch.setattr(
        "mergecraft.review.roster_execution.subagent_denied_tool_names",
        lambda *_args, **_kwargs: [],
    )
    monkeypatch.setattr(
        "mergecraft.review.roster_execution.verifier_denied_tool_names",
        lambda *_args, **_kwargs: [],
    )

    def _resolved(binding: Any, **_kwargs: Any) -> ResolvedAgentModel:
        slug = binding.model_chain[0] if binding.model_chain else "mock/model"
        return ResolvedAgentModel(
            requested_model=slug,
            executed_model=slug,
            recorded_model=slug,
            dispatched_model=slug,
        )

    monkeypatch.setattr("mergecraft.agents.registry.resolve_agent_model", _resolved)


def recording_agent_id(instructions: Any) -> str | None:
    """Return the reviewer id the roster submit block names, if it names one."""
    system = getattr(instructions, "system", "") or ""
    for agent_id in (SECONDARY_ID, THIRD_ID):
        if f"Your reviewer agent_id is `{agent_id}`." in system:
            return agent_id
    return None


class RecordingSlotAgent:
    """Record ``(slug, value of the provider target variable)`` per attempt."""

    name = "opencode"

    def __init__(
        self,
        settings: RepoSettings,
        *,
        result_for: Callable[[str | None, str, AgentRunContext], AgentResult] | None = None,
    ) -> None:
        self._settings = settings
        self._result_for = result_for or self._default_result
        self.attempts: list[tuple[str, str | None]] = []

    async def install(self) -> None:
        return None

    async def run(self, ctx: AgentRunContext) -> AgentResult:
        agent_id = recording_agent_id(ctx.instructions)
        slug = ctx.resolved_model or ""
        target = slot_target(slug, self._settings)
        self.attempts.append((slug, os.environ.get(target)))
        result = self._result_for(agent_id, slug, ctx)
        if result.success and agent_id is not None:
            # A successful secondary reviewer records its run, as a real one does
            # (and as the roster executor now requires). A failed attempt stays
            # unrecorded: the product records its own error.
            record_reviewer_dispatch_run(
                ctx.tool_state,
                agent_id=agent_id,
                findings=[],
                model_slug=ctx.resolved_model,
            )
        return result

    @staticmethod
    def _default_result(agent_id: str | None, slug: str, ctx: AgentRunContext) -> AgentResult:
        del agent_id, ctx
        return AgentResult(success=slug == C, error=None if slug == C else "provider rejected")


__all__ = [
    "PRIMARY_ID",
    "SECONDARY_ID",
    "SLOT_SOURCES",
    "SLOT_VALUES",
    "THIRD_ID",
    "A",
    "B",
    "C",
    "RecordingSlotAgent",
    "install_slot_fakes",
    "make_slot_base_context",
    "make_slot_tool_context",
    "recording_agent_id",
    "slot_budget_tracker",
    "slot_config",
    "slot_target",
]
