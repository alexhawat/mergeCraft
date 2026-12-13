"""Unbound parity: a chain and roster with no ``credentialEnv`` are unchanged.

These three tests carry **no marker**: they pass on the base and must keep
passing after the feature lands. They pin the plan's "unbound means unchanged"
rule (Global convention 12, D5, D7): the run chain still de-duplicates repeated
slugs, the process environment is never written, an unbound secondary reviewer
still runs one attempt, and a binding that never set ``credentialEnv`` carries
no slot names.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.cli.support_agent_roster import write_config
from tests.support.slot_roster import (
    A,
    B,
    install_slot_fakes,
    make_slot_base_context,
    make_slot_tool_context,
)

from mergecraft.agents.registry import AgentRole, load_registry
from mergecraft.agents.shared import AgentResult, AgentRunContext
from mergecraft.config.settings import RepoSettings, load_repo_settings

_UNBOUND_CONFIG = f"""\
models:
  - {A}
  - {B}
agents:
  reviewer:
    modelChain:
      - {A}
  reviewer2:
    role: reviewer
    modelChain:
      - {A}
      - {B}
"""


class _OnceAgent:
    """Record every attempt and fail retryably, so a walk would be visible."""

    name = "opencode"

    def __init__(self) -> None:
        self.models: list[str | None] = []

    async def install(self) -> None:
        return None

    async def run(self, ctx: AgentRunContext) -> AgentResult:
        self.models.append(ctx.resolved_model)
        return AgentResult(
            success=False,
            error="provider rejected the scripted attempt",
            metadata={"retryable": True},
        )


@pytest.mark.asyncio
async def test_unbound_chain_dedupes_and_never_writes_the_environment() -> None:
    """An unbound chain still drops a repeated slug and leaves ``os.environ`` alone."""
    import os

    from mergecraft.agents.resolution.chain import run_with_model_chain

    settings = RepoSettings.model_validate({"models": [A, A, B]})
    attempts: list[str] = []

    async def run_once(slug: str) -> AgentResult:
        attempts.append(slug)
        return AgentResult(
            success=True,
            output="review complete",
            terminal_submission_received=True,
        )

    before = dict(os.environ)
    _winning_slug, result = await run_with_model_chain(settings=settings, run_once=run_once)

    assert result.success is True
    assert attempts == [A], "an unbound chain must still de-duplicate the repeated slug"
    assert dict(os.environ) == before, "an unbound chain must not write the environment"


@pytest.mark.asyncio
async def test_unbound_secondary_runs_one_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unbound secondary reviewer keeps today's single-attempt dispatch."""
    from mergecraft.review.roster_execution import run_pending_roster_reviewers

    write_config(tmp_path, _UNBOUND_CONFIG)
    monkeypatch.chdir(tmp_path)
    settings = load_repo_settings(root=tmp_path, load_learnings_files=False)
    tool_context = make_slot_tool_context(tmp_path)
    base_ctx = make_slot_base_context(
        tmp_path, tool_context.tool_state, tracker=tool_context.budget_tracker
    )
    agent = _OnceAgent()
    install_slot_fakes(monkeypatch, agent)

    summary = await run_pending_roster_reviewers(
        tool_context=tool_context,
        base_run_ctx=base_ctx,
        settings=settings,
        payload={"event": {"trigger": "unknown"}},
        repo_root=tmp_path,
        per_reviewer_timeout_s=30.0,
    )

    assert agent.models == [A], "an unbound reviewer must run exactly one attempt"
    assert summary.hard_error, "the required secondary's retryable failure is the hard error"
    assert tool_context.tool_state.reviewer_dispatch_errors["reviewer2"]


def test_unbound_registry_binding_has_no_slot_names(tmp_path: Path) -> None:
    """A default, configured-unbound and lens binding all carry no slot names."""
    write_config(
        tmp_path,
        f"""\
models:
  - {A}
agents:
  reviewer:
    modelChain:
      - {A}
  reviewer2:
    role: reviewer
    modelChain:
      - {A}
""",
    )
    settings = load_repo_settings(root=tmp_path, load_learnings_files=False)
    registry = load_registry(settings=settings, repo_root=tmp_path)

    reviewer_bindings = registry.resolve_roles(AgentRole.reviewer)
    assert reviewer_bindings
    assert all(getattr(binding, "credential_env", ()) == () for binding in reviewer_bindings), [
        binding.agent_id for binding in reviewer_bindings
    ]

    lens_bindings = registry.iter_lens_bindings()
    assert lens_bindings, "the bundled lens bindings must still load"
    assert all(getattr(binding, "credential_env", ()) == () for binding in lens_bindings), [
        binding.agent_id for binding in lens_bindings
    ]
