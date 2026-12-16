"""MCP tool primitives: ToolSpec, ToolRefusedError, mutates flag, tool() helper."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar, Token
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any, Final

from loguru import logger

from mergecraft.agents.stream_render import emit_tool_failure_line
from mergecraft.utils.git_hardening import local_review_git_scope

JsonSchema = dict[str, Any]
# Tool bodies vary across modules; wrap loosely then normalize in ``execute``.
ToolBody = Callable[..., Awaitable[Any]]
ToolHandler = Callable[[Mapping[str, Any]], Awaitable[Any]]


class ToolRefusedError(ValueError):
    """A guard refused the tool call before it ran (#1073).

    Raised by the allowlist, path-confinement, config-flag and mode guards —
    never by the tool's own work. ``execute()`` tags the error result so the
    trajectory can record the call as ``ok=False, failure_class="refused"``
    instead of a phantom success, while the agent still receives an ordinary
    tool error. Subclasses ``ValueError`` so existing guard call sites and
    their ``pytest.raises(ValueError)`` pins keep working unchanged.
    """


class ToolClass(StrEnum):
    """D14 — ten closed values; role toolsets derive from class filters."""

    SCOPE = "scope"
    REPOSITORY_READ = "repository-read"
    ANALYSIS = "analysis"
    VERIFICATION = "verification"
    REVIEW_READ = "review-read"
    REVIEW_WRITE = "review-write"
    GITHUB_MUTATION = "github-mutation"
    REPOSITORY_MUTATION = "repository-mutation"
    SHELL = "shell"
    TERMINAL_PROTOCOL = "terminal-protocol"


REVIEWER_ALLOWED_TOOL_CLASSES: Final[frozenset[ToolClass]] = frozenset(
    {
        ToolClass.SCOPE,
        ToolClass.REPOSITORY_READ,
        ToolClass.ANALYSIS,
        ToolClass.REVIEW_READ,
    }
)
# Primary reviewer adds:
#   - REVIEW_WRITE   so ``create_pull_request_review`` / ``report_progress`` /
#                    ``record_finding_verdict`` can be admitted on /mcp/reviewer (D9 / C6).
#   - TERMINAL_PROTOCOL so ``submit_review_verdict`` (playbook step 10, C6) is
#                    admitted. mutates=False so no mutating-allowlist entry is needed.
#   - VERIFICATION   so ``verify_agent_findings`` (playbook step 8, C6) is admitted.
#                    mutates=False so no mutating-allowlist entry is needed.
# Subagents use REVIEWER_ALLOWED_TOOL_CLASSES (without these additions) so they
# remain denied publication and cannot call orchestrator-only tools.
PRIMARY_REVIEWER_ALLOWED_TOOL_CLASSES: Final[frozenset[ToolClass]] = (
    REVIEWER_ALLOWED_TOOL_CLASSES
    | frozenset(
        {
            ToolClass.REVIEW_WRITE,
            ToolClass.TERMINAL_PROTOCOL,
            ToolClass.VERIFICATION,
        }
    )
)
VERIFIER_ALLOWED_TOOL_CLASSES: Final[frozenset[ToolClass]] = frozenset(
    {
        ToolClass.REPOSITORY_READ,
        ToolClass.ANALYSIS,
        ToolClass.VERIFICATION,
    }
)
# ``checkout_pr`` is SCOPE + mutates=True but must stay on the reviewer surface
# (HA4.2 / D14). Every other mutating tool is orchestrator-only even when its
# class is otherwise allowed on a read-only role.
READONLY_MUTATING_ALLOWLIST: Final[frozenset[str]] = frozenset(
    {"checkout_pr", "establish_review_scope"}
)
# Primary reviewer additionally allows review publication (D9) and the three
# session tools the primary must be able to call:
#   - ``set_output``      (ANALYSIS, mutates=True) — Action output_schema + offline --json
#   - ``select_mode``     (SCOPE, mutates=True)    — default procedure Step 1
#   - ``report_progress`` (REVIEW_WRITE, mutates=True) — no-action path
# Subagents still use READONLY_MUTATING_ALLOWLIST so they cannot publish reviews
# or emit structured output.
PRIMARY_MUTATING_ALLOWLIST: Final[frozenset[str]] = READONLY_MUTATING_ALLOWLIST | frozenset(
    {
        "create_pull_request_review",
        "set_output",
        "select_mode",
        "report_progress",
        # C6: primary must persist verifier verdicts (REVIEW_WRITE + mutates).
        # Subagents keep READONLY_MUTATING_ALLOWLIST so they remain denied this write.
        "record_finding_verdict",
    }
)
# Session tools that must run in review-only (including before select_mode).
# Publication and labeling do not edit the reviewed tree; they stay available
# after write-capable modes were dropped from the production registry.
# Every other mutates=True tool is default-denied.
_REVIEW_SESSION_MUTATIONS: Final[frozenset[str]] = PRIMARY_MUTATING_ALLOWLIST | frozenset(
    {
        "upload_file",
        "add_labels",
        "remove_labels",
        "create_issue_comment",
    }
)

_selected_mode_var: ContextVar[str | None] = ContextVar(
    "mergecraft_mcp_selected_mode", default=None
)


def bind_selected_mode(mode: str | None) -> Token[str | None]:
    """Bind the run's selected mode for mutating-tool gates (MCP request scope)."""
    return _selected_mode_var.set(mode)


def reset_selected_mode(token: Token[str | None]) -> None:
    """Restore the selected-mode binding from :func:`bind_selected_mode`."""
    _selected_mode_var.reset(token)


def clear_selected_mode_binding() -> None:
    """Drop any selected-mode binding (xdist / autouse test isolation)."""
    _selected_mode_var.set(None)


def reset_mcp_process_state() -> None:
    """Reset module-level MCP caches so parallel tests do not share state.

    Called from ``tests/mcp/conftest.py`` (autouse) and available for explicit
    resets when a test starts an MCP HTTP server.
    """
    from mergecraft.mcp.shell import reset_detection_cache

    reset_detection_cache()
    clear_selected_mode_binding()


def guard_mutating_tool(tool_name: str, *, selected_mode: str | None = None) -> None:
    """Refuse tree/repo mutations in every production mode."""
    if tool_name in _REVIEW_SESSION_MUTATIONS:
        return
    from mergecraft.modes import refuse_review_only_mutation

    mode = selected_mode if selected_mode is not None else _selected_mode_var.get()
    refuse_review_only_mutation(mode, action=tool_name)


@dataclass(slots=True)
class ToolResult:
    content: list[dict[str, str]]
    is_error: bool = False
    refused: bool = False
    """True when a guard refused the call before it ran (#1073). Never
    serialized onto the wire — ``tool_result_to_rpc`` copies only ``content``
    and ``is_error`` — so the agent-visible result is unchanged; the flag
    exists for the trajectory recorder in ``mcp/rpc.py``."""


@dataclass(slots=True)
class ToolSpec:
    """A mergeCraft MCP tool definition.

    ``mutates`` marks a named state-changing tool. Read-only role filters
    intersect class membership with this flag: mutating tools stay off
    reviewer/verifier unless the name is in ``READONLY_MUTATING_ALLOWLIST``.
    """

    name: str
    description: str
    input_schema: JsonSchema
    execute: ToolHandler
    tool_class: ToolClass
    mutates: bool = False
    annotations: dict[str, Any] = field(default_factory=dict)
    timeout_ms: int | None = None

    def list_entry(self) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
        }
        if self.annotations:
            entry["annotations"] = self.annotations
        return entry


def admits_readonly_role(
    spec: ToolSpec,
    allowed: frozenset[ToolClass],
    *,
    mutating_allowlist: frozenset[str] = READONLY_MUTATING_ALLOWLIST,
) -> bool:
    """True when ``spec`` may appear on a class-filtered read-only surface.

    Class membership is necessary but not sufficient: ``mutates=True`` tools
    stay off reviewer/verifier unless their name is in ``mutating_allowlist``.

    D9: publication is gated by name, not class.  ``REVIEW_WRITE`` is shared
    by several tools (``create_pull_request_review``, ``record_finding_verdict``,
    ``report_progress``, ``resolve_review_thread``); class membership alone
    would leak all of them to the reviewer.  The primary reviewer passes
    ``PRIMARY_MUTATING_ALLOWLIST`` which adds ``create_pull_request_review``,
    ``record_finding_verdict``, ``set_output``, ``select_mode``, and
    ``report_progress`` by name; subagents keep ``READONLY_MUTATING_ALLOWLIST``
    (checkout_pr only) so they remain denied publication and cannot call
    session tools.
    """
    if spec.tool_class not in allowed:
        return False
    return not spec.mutates or spec.name in mutating_allowlist


def tool(
    *,
    name: str,
    description: str,
    input_schema: JsonSchema,
    execute: ToolHandler,
    tool_class: ToolClass,
    mutates: bool = False,
    annotations: dict[str, Any] | None = None,
    timeout_ms: int | None = None,
) -> ToolSpec:
    handler = execute
    if mutates:
        inner = execute

        async def _gated(params: Mapping[str, Any]) -> Any:
            try:
                guard_mutating_tool(name)
            except Exception as error:
                # Everything the mutating-mode guard raises is a refusal.
                return handle_tool_error(error, refused=True)
            return await inner(params)

        handler = _gated
    return ToolSpec(
        name=name,
        description=description,
        input_schema=input_schema,
        execute=handler,
        tool_class=tool_class,
        mutates=mutates,
        annotations=annotations or {},
        timeout_ms=timeout_ms,
    )


def bind_local_review_git_mode(spec: ToolSpec, *, enabled: bool) -> ToolSpec:
    """Wrap a tool handler so git helpers see the explicit local-review flag."""
    inner = spec.execute

    async def _scoped(params: Mapping[str, Any]) -> Any:
        with local_review_git_scope(enabled):
            return await inner(params)

    return replace(spec, execute=_scoped)


def handle_tool_success(data: Mapping[str, Any] | str) -> ToolResult:
    text = data if isinstance(data, str) else json.dumps(data, indent=2, default=str)
    return ToolResult(content=[{"type": "text", "text": text}])


def handle_tool_error(error: object, *, refused: bool = False) -> ToolResult:
    message = str(error)
    if isinstance(error, Exception):
        message = str(error)
    return ToolResult(
        content=[{"type": "text", "text": f"Error: {message}"}],
        is_error=True,
        refused=refused,
    )


def get_http_status(err: object) -> int | None:
    status = getattr(err, "status", None)
    if isinstance(status, int):
        return status
    response = getattr(err, "response", None)
    code = getattr(response, "status_code", None)
    return code if isinstance(code, int) else None


def execute(fn: ToolBody, tool_name: str | None = None) -> ToolHandler:
    """Wrap a tool body with success/error ToolResult handling.

    Mutation gating is applied once in :func:`tool` via ``guard_mutating_tool``.
    Callers must not pass ``mutates`` here.
    """

    async def _fn(params: Mapping[str, Any]) -> ToolResult:
        try:
            result = await fn(params)
            if isinstance(result, Mapping | str):
                return handle_tool_success(result)
            return handle_tool_success({"result": result})
        except ToolRefusedError as error:
            # A guard refused the call before it ran: the agent gets an
            # ordinary tool error, but the result is tagged so ``mcp/rpc.py``
            # records ``ok=False, failure_class="refused"`` on the trajectory
            # instead of a phantom success (#1073).
            prefix = f"[{tool_name}]" if tool_name else "tool"
            message = str(error)
            logger.debug("{} refused: {}", prefix, message)
            logger.debug("{} params: {}", prefix, params)
            emit_tool_failure_line(tool_name or "tool", message)
            return handle_tool_error(error, refused=True)
        except Exception as error:
            prefix = f"[{tool_name}]" if tool_name else "tool"
            message = str(error)
            logger.debug("{} error: {}", prefix, message)
            logger.debug("{} params: {}", prefix, params)
            emit_tool_failure_line(tool_name or "tool", message)
            return handle_tool_error(error)

    return _fn


EMPTY_SCHEMA: JsonSchema = {"type": "object", "properties": {}, "additionalProperties": False}
