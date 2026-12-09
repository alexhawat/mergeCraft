"""Record multi-reviewer roster dispatch outcomes on ``ToolState`` (D15/D7)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from mergecraft.config.settings_snapshot import repo_settings_from_context
from mergecraft.mcp.shared import ToolClass, execute, tool
from mergecraft.mcp.tool_state import (
    primary_repo_state,
    record_reviewer_dispatch_error,
    record_reviewer_dispatch_run,
)

if TYPE_CHECKING:
    from mergecraft.mcp.context import ToolContext
    from mergecraft.mcp.shared import ToolSpec


def _validate_reviewer_agent_id(ctx: ToolContext, agent_id: str) -> None:
    """Reject caller-supplied ids that are not roster reviewer bindings (D6/D7)."""
    from mergecraft.agents.registry import AgentRole, load_registry

    repo_root = Path(primary_repo_state(ctx.tool_state).dir)
    settings = repo_settings_from_context(ctx)
    registry = load_registry(settings=settings, repo_root=repo_root)
    reviewer_ids = {binding.agent_id for binding in registry.resolve_roles(AgentRole.reviewer)}
    if agent_id not in reviewer_ids:
        expected = ", ".join(sorted(reviewer_ids))
        msg = f"unknown reviewer agent_id {agent_id!r}; expected one of: {expected}"
        raise ValueError(msg)


def _require_running_bound_reviewer(ctx: ToolContext, agent_id: str) -> str | None:
    """Return a bound reviewer's running slug, or refuse a bound one with none.

    An unbound reviewer returns ``None`` and keeps today's behaviour. Only the
    server can hand a bound reviewer its key, so only its active attempt may
    record the reviewer's outcome.
    """
    from mergecraft.agents.registry import load_registry

    repo_root = Path(primary_repo_state(ctx.tool_state).dir)
    registry = load_registry(
        settings=repo_settings_from_context(ctx),
        repo_root=repo_root,
    )
    try:
        binding = registry.resolve_agent_ref(agent_id)
    except KeyError:
        return None
    if not binding.credential_env:
        return None
    running = ctx.tool_state.reviewer_running_models.get(agent_id)
    if running is None:
        msg = (
            f"Only the active pipeline reviewer can record its outcome: {agent_id!r} "
            "is bound but has no running attempt"
        )
        raise ValueError(msg)
    return running


def _refuse_during_file_group(ctx: ToolContext, tool_name: str) -> None:
    """Refuse a roster record while a file group is dispatched.

    A file-group reviewer runs under a registry binding; letting it record a
    run or an error under that binding's id would satisfy the roster and skip
    that reviewer's own provider. mergeCraft records a group's outcome itself.
    """
    from mergecraft.review.file_group_fanout import active_file_groups

    groups = active_file_groups(ctx.tool_state)
    if not groups:
        return
    named = ", ".join(groups)
    msg = (
        f"{tool_name} is not available to file-group reviewer {named}: mergeCraft "
        "records the group's outcome itself"
    )
    raise ValueError(msg)


class RecordReviewerDispatchErrorParams(BaseModel):
    """Parameters for ``record_reviewer_dispatch_error``."""

    agent_id: str = Field(
        min_length=1, description="Reviewer agent id that failed to produce findings."
    )
    reason: str = Field(
        min_length=1, description="Why the reviewer produced no findings (quota, timeout, …)."
    )


class RecordReviewerDispatchRunParams(BaseModel):
    """Parameters for ``record_reviewer_dispatch_run``."""

    agent_id: str = Field(min_length=1, description="Reviewer agent id that produced findings.")
    findings: list[dict[str, Any]] = Field(
        default_factory=list,
        description="Structured findings from the reviewer subagent.",
    )


def record_reviewer_dispatch_error_tool(ctx: ToolContext) -> ToolSpec:
    async def _run(params: dict[str, Any]) -> dict[str, Any]:
        validated = RecordReviewerDispatchErrorParams.model_validate(params)
        _refuse_during_file_group(ctx, "record_reviewer_dispatch_error")
        _require_running_bound_reviewer(ctx, validated.agent_id)
        record_reviewer_dispatch_error(
            ctx.tool_state,
            agent_id=validated.agent_id,
            reason=validated.reason,
        )
        return {
            "recorded": True,
            "agent_id": validated.agent_id,
            "reason": validated.reason,
        }

    return tool(
        name="record_reviewer_dispatch_error",
        description=(
            "Record that a roster reviewer subagent failed or produced no findings. "
            "Call once per failed reviewer before submit_review_verdict so the "
            "terminal summary names which reviewers degraded and why (D15)."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "agent_id": {
                    "type": "string",
                    "description": "Reviewer binding id (for example reviewer2).",
                },
                "reason": {
                    "type": "string",
                    "description": "Failure reason shown in the degradation summary.",
                },
            },
            "required": ["agent_id", "reason"],
            "additionalProperties": False,
        },
        tool_class=ToolClass.REVIEW_WRITE,
        mutates=False,
        execute=execute(_run, "record_reviewer_dispatch_error"),
    )


def record_reviewer_dispatch_run_tool(ctx: ToolContext) -> ToolSpec:
    async def _run(params: dict[str, Any]) -> dict[str, Any]:
        validated = RecordReviewerDispatchRunParams.model_validate(params)
        _refuse_during_file_group(ctx, "record_reviewer_dispatch_run")
        _validate_reviewer_agent_id(ctx, validated.agent_id)
        active_model = _require_running_bound_reviewer(ctx, validated.agent_id)
        from mergecraft.agents.registry import AgentRole, load_registry, resolve_agent_model

        repo_root = Path(primary_repo_state(ctx.tool_state).dir)
        settings = repo_settings_from_context(ctx)
        registry = load_registry(settings=settings, repo_root=repo_root)
        model_slug: str | None = active_model
        if model_slug is None:
            for binding in registry.resolve_roles(AgentRole.reviewer):
                if binding.agent_id == validated.agent_id:
                    try:
                        model_slug = resolve_agent_model(
                            binding, settings=settings
                        ).dispatched_model
                    except RuntimeError:
                        model_slug = binding.model_chain[0] if binding.model_chain else None
                    break
        record_reviewer_dispatch_run(
            ctx.tool_state,
            agent_id=validated.agent_id,
            findings=validated.findings,
            model_slug=model_slug,
        )
        return {
            "recorded": True,
            "agent_id": validated.agent_id,
            "finding_count": len(validated.findings),
        }

    return tool(
        name="record_reviewer_dispatch_run",
        description=(
            "Record findings from one roster reviewer subagent before "
            "submit_review_verdict so server-side raised_by attribution is "
            "preserved (D7)."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "agent_id": {
                    "type": "string",
                    "description": "Reviewer binding id (for example reviewer2).",
                },
                "findings": {
                    "type": "array",
                    "description": "Structured findings from the reviewer subagent.",
                    "items": {"type": "object"},
                },
            },
            "required": ["agent_id", "findings"],
            "additionalProperties": False,
        },
        tool_class=ToolClass.REVIEW_WRITE,
        mutates=False,
        execute=execute(_run, "record_reviewer_dispatch_run"),
    )


__all__ = [
    "RecordReviewerDispatchErrorParams",
    "RecordReviewerDispatchRunParams",
    "record_reviewer_dispatch_error_tool",
    "record_reviewer_dispatch_run_tool",
]
