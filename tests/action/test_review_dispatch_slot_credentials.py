"""A bound primary reviewer never takes the Action's single-attempt shortcut.

The Action normally dispatches an unbound single-model reviewer through
``dispatch_reviewer(single_attempt=…)``, which returns before the bound
position's overlay and child-environment scope. A primary reviewer whose
``credentialEnv`` binds its chain must always take the chain path, so the
slot's key is written for the attempt and removed from the child environment.
These tests drive the production decision in
:func:`mergecraft.action.review_dispatch._run_agent_task_with_deadline` — the
composition root the Action uses — and observe which dispatch shape it hands to
the public :func:`mergecraft.review.pipeline.dispatch.dispatch_reviewer`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from tests.cli.support_agent_roster import write_config
from tests.support.publication import RecordingReviewGitHub, publication_ctx, run_ctx_for

import mergecraft.main as main_mod
from mergecraft.action import review_dispatch
from mergecraft.agents.shared import AgentResult, AgentRunContext, ResolvedInstructions
from mergecraft.config.settings import (
    RepoInfo,
    RepoSettings,
    RunContextData,
    load_repo_settings,
)
from mergecraft.review.pipeline import dispatch as pipeline_dispatch
from mergecraft.types import AgentId
from mergecraft.utils.run_bounds import BudgetTracker, resolve_run_bounds

if TYPE_CHECKING:
    from pathlib import Path

A = "anthropic/claude-sonnet"
SOURCE_0 = "REVIEW_KEY_0"
SOURCE_1 = "REVIEW_KEY_1"


def _config(chain: tuple[str, ...], sources: tuple[str, ...] | None) -> str:
    models = "\n".join(f"      - {slug}" for slug in chain)
    body = (
        f"models:\n  - {A}\nagents:\n  reviewer:\n    role: reviewer\n    modelChain:\n{models}\n"
    )
    if sources is not None:
        names = "\n".join(f"      - {source}" for source in sources)
        body += f"    credentialEnv:\n{names}\n"
    return body


class _Reviewer:
    """Record the model every attempt runs as; never touch a provider."""

    name: AgentId = "claude"

    def __init__(self) -> None:
        self.models: list[str | None] = []

    async def install(self, token: str | None = None) -> str:
        return ""

    async def run(self, ctx: AgentRunContext) -> AgentResult:
        self.models.append(ctx.resolved_model)
        return AgentResult(success=True, terminal_submission_received=True)


def _action_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    settings: RepoSettings,
    reviewer: _Reviewer,
) -> main_mod.RunContext:
    """Build the Action run state ``_run_agent_task_with_deadline`` needs."""
    tool_context = publication_ctx(tmp_path, github=RecordingReviewGitHub(), trust_tier="trusted")
    tracker = BudgetTracker(resolve_run_bounds(env={}))
    tool_context.budget_tracker = tracker
    run_ctx = run_ctx_for(tool_context)
    run_ctx.instructions = ResolvedInstructions(system="run start", user="review")
    run_ctx.resolved_model = A
    run_ctx.budget_tracker = tracker
    run = main_mod.RunContext(
        settings=settings,
        tool_context=tool_context,
        tool_state=tool_context.tool_state,
        run_ctx=run_ctx,
        tmpdir=tool_context.tmpdir,
        budget_tracker=tracker,
        agent=reviewer,
        agent_id="claude",
        resolved_model=A,
    )
    run.run_context = RunContextData(
        repo=RepoInfo(owner="acme", name="demo"), repoSettings=settings
    )
    monkeypatch.setattr(review_dispatch, "resolve_runtime_agent", lambda **_: reviewer)
    monkeypatch.setattr(
        review_dispatch, "resolve_model", lambda slug, respect_env_override=False: slug
    )
    return run


async def _dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    chain: tuple[str, ...],
    sources: tuple[str, ...] | None,
) -> dict[str, Any]:
    """Run the Action decision and report which dispatch shape it chose."""
    write_config(tmp_path, _config(chain, sources))
    monkeypatch.chdir(tmp_path)
    settings = load_repo_settings(root=tmp_path, load_learnings_files=False)
    reviewer = _Reviewer()
    run = _action_run(tmp_path, monkeypatch, settings, reviewer)
    seen: dict[str, Any] = {"single_attempt": "unset", "chain_slots": None, "reviewer": reviewer}

    real_dispatch = pipeline_dispatch.dispatch_reviewer

    async def recording_dispatch(settings_arg: RepoSettings, **kwargs: Any) -> Any:
        seen["single_attempt"] = kwargs["single_attempt"]
        return await real_dispatch(settings_arg, **kwargs)

    async def recording_chain(*, slots: Any = None, **_kwargs: Any) -> tuple[str, AgentResult]:
        seen["chain_slots"] = [slot.slug for slot in (slots or [])]
        return A, AgentResult(success=True, terminal_submission_received=True)

    monkeypatch.setattr(review_dispatch, "dispatch_reviewer", recording_dispatch)
    monkeypatch.setattr(pipeline_dispatch, "run_with_model_chain", recording_chain)
    await main_mod._run_agent_task_with_deadline(run)
    return seen


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("chain", "sources"),
    [
        pytest.param((A,), (SOURCE_0,), id="one-position"),
        pytest.param((A, A), (SOURCE_0, SOURCE_1), id="same-model-twice"),
    ],
)
async def test_a_bound_primary_is_never_dispatched_through_single_attempt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    chain: tuple[str, ...],
    sources: tuple[str, ...],
) -> None:
    """A bound primary reaches the chain (and its slots), not the single attempt."""
    seen = await _dispatch(tmp_path, monkeypatch, chain=chain, sources=sources)

    assert seen["single_attempt"] is None, (
        "the Action passed its single-attempt shortcut for a bound primary"
    )
    assert seen["chain_slots"] == list(chain)
    assert seen["reviewer"].models == [], "the single-attempt path ran for a bound primary"


@pytest.mark.asyncio
async def test_an_unbound_primary_keeps_the_single_attempt_shortcut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unbound single-model reviewer still uses the Action's shortcut."""
    seen = await _dispatch(tmp_path, monkeypatch, chain=(A,), sources=None)

    assert callable(seen["single_attempt"]), "the unbound shortcut was dropped"
    assert seen["chain_slots"] is None, "an unbound reviewer must not enter the bound path"
    assert seen["reviewer"].models == [A]
