"""Shared MCP tool-call helpers — argument coercion, validation, trajectory, RPC shaping."""

from __future__ import annotations

import json
import time
from math import isfinite
from typing import TYPE_CHECKING, Any

from jsonschema import SchemaError
from jsonschema.exceptions import best_match
from jsonschema.validators import validator_for
from loguru import logger

from mergecraft.mcp.rpc_types import RpcError
from mergecraft.mcp.shared import JsonSchema, ToolResult, ToolSpec
from mergecraft.modes._time_budget import elapsed_notice

if TYPE_CHECKING:
    from collections.abc import Callable

    from jsonschema.protocols import Validator

    from mergecraft.evidence.trajectory import FailureClass
    from mergecraft.mcp.context import ToolContext
    from mergecraft.mcp.tool_state import ToolState


def tool_result_to_rpc(result: ToolResult | Any) -> dict[str, Any]:
    if isinstance(result, ToolResult):
        out: dict[str, Any] = {"content": result.content}
        if result.is_error:
            out["isError"] = True
        return out
    if isinstance(result, dict) and "content" in result:
        return result
    return {"content": [{"type": "text", "text": json.dumps(result, default=str)}]}


#: Key the ⏱ notice is added under in a JSON-object tool payload.
TIME_BUDGET_FIELD = "timeBudget"


def with_elapsed_notice(
    rpc_result: dict[str, Any],
    state: ToolState,
    *,
    now: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Return ``rpc_result`` carrying the ⏱ notice once the agent is past 60%.

    OpenCode 2.x code mode joins a result's text parts and ``JSON.parse``s the
    whole string, so a trailing text part turns every JSON result into a bare
    string and the agent's ``r.output`` reads go ``undefined``. A JSON-object
    payload therefore gets the notice as a :data:`TIME_BUDGET_FIELD` key, which
    the parse keeps; a plain-text payload gets a trailing text part, since it is
    a string either way. Any other JSON (array, scalar) is left alone.

    The input is never mutated: the trajectory and trace already hold the
    un-noticed result. Error results and runs with no deadline pass through.
    """
    started = state.agent_started_monotonic
    deadline_s = state.agent_deadline_s
    content = rpc_result.get("content")
    if started is None or deadline_s is None or rpc_result.get("isError"):
        return rpc_result
    if not isinstance(content, list) or not content:
        return rpc_result
    first = content[0]
    if not isinstance(first, dict) or not isinstance(first.get("text"), str):
        return rpc_result
    notice = elapsed_notice(now() - started, deadline_s)
    if notice is None:
        return rpc_result
    try:
        payload = json.loads(first["text"])
    except ValueError:
        return {**rpc_result, "content": [*content, {"type": "text", "text": notice}]}
    if not isinstance(payload, dict) or TIME_BUDGET_FIELD in payload:
        return rpc_result
    # ``mcp.shared``'s dict layout, but with ⏱ left literal: drivers without code
    # mode hand the model this text verbatim, and ``\u23f1`` reads as noise.
    text = json.dumps(
        {**payload, TIME_BUDGET_FIELD: notice}, indent=2, default=str, ensure_ascii=False
    )
    return {**rpc_result, "content": [{**first, "text": text}, *content[1:]]}


def span_tool_call_id() -> str:
    """Generate a stable id for a ``tool.call`` span's ``gen_ai.tool.call.id``."""
    import uuid

    return uuid.uuid4().hex


def charge_tool_call_budget(ctx: ToolContext | None) -> None:
    """Increment the per-run tool-call budget before executing an MCP tool."""
    if ctx is None or ctx.budget_tracker is None:
        return
    ctx.budget_tracker.record_tool_call()


_OUTCOME_KEYS: tuple[str, ...] = ("exitCode", "exit_code", "timedOut", "timed_out")


def _result_payload(result: Any) -> Any:
    """Return the structured payload a tool result carries, for outcome reading.

    ``rpc.py`` hands the recorder the :class:`ToolResult` that ``execute()``
    wrapped the tool body's return value in, so the body's dict (the shell
    tool's ``exit_code``, a gate tool's ``exitCode``) only survives as the JSON
    text of the first content item. Without unwrapping it, every MCP tool call
    read as "no outcome claimed" (#1027). An error result, or text that is not
    a JSON object, carries no payload; a bare dict passes through unchanged.

    Only the execution-outcome keys (exit code, timed out) are kept. Several
    publication tools return ``{"success": False, "skipped": True, ...}`` for a
    deliberate, already-diagnosed skip; those never reached the recorder
    before, and reading them as failed outcomes would add unresolvable
    ``unresolved-failure`` rows — the false Critical noise #885 removed.
    """
    if not isinstance(result, ToolResult):
        return result
    payload = _result_json(result)
    if payload is None:
        return None
    return {key: payload[key] for key in _OUTCOME_KEYS if key in payload}


def _result_json(result: Any) -> dict[str, Any] | None:
    """Return the JSON object a successful tool result carries, if any."""
    if isinstance(result, dict):
        return result
    if not isinstance(result, ToolResult) or result.is_error or not result.content:
        return None
    text = result.content[0].get("text")
    if not isinstance(text, str):
        return None
    try:
        payload = json.loads(text)
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _result_shown_lines(result: Any) -> tuple[int, int] | None:
    """Return the output lines a cut result still shows; ``None`` when it is whole.

    A command started in the background returns a handle and none of its output, and
    a command that failed may have printed only its error. Lines of another version than
    the one under review are not lines of the change.
    """
    if isinstance(result, ToolResult) and result.is_error:
        return (1, 0)
    payload = _result_json(result)
    if payload is None:
        return None
    if payload.get("exit_code") or ("handle" in payload and "output" not in payload):
        return (1, 0)
    if payload.get("reviewedVersion") is False:
        return (1, 0)
    shown = payload.get("shownLines")
    if (
        isinstance(shown, (list, tuple))
        and len(shown) == 2
        and all(isinstance(line, int) for line in shown)
    ):
        return (shown[0], shown[1])
    return None


def record_trajectory(
    ctx: ToolContext | None,
    name: str,
    arguments: dict[str, Any],
    *,
    ok: bool,
    result: Any = None,
    error: str | None = None,
    duration_ms: int | None = None,
    failure_class: FailureClass | None = None,
) -> None:
    """Record one mediated tool call on the run's trajectory (#43, D8).

    ``failure_class`` is the typed classification the caller already knows —
    ``"refused"`` when a guard stopped the call before it ran (#1073). When
    omitted, ``record_tool_call`` derives the class from the error text.
    """
    if ctx is None:
        return
    try:
        from mergecraft.evidence.trajectory import outcome_ok_from_result, record_tool_call

        record_tool_call(
            ctx.tool_state,
            tool=name,
            arguments=arguments,
            ok=ok,
            outcome_ok=(
                outcome_ok_from_result(_result_payload(result), tool=name, arguments=arguments)
                if ok
                else None
            ),
            error=error,
            duration_ms=duration_ms,
            failure_class=failure_class,
            shown_lines=_result_shown_lines(result) if ok else None,
            output=(_result_json(result) or {}).get("output") if ok else None,
        )
    except Exception as exc:  # an audit trail never breaks a tool call
        logger.debug("trajectory: failed to record {} — {}", name, exc)


_TRUE_STRINGS = frozenset({"true", "1"})
_FALSE_STRINGS = frozenset({"false", "0"})
_PULL_NUMBER_ALIASES: tuple[str, ...] = ("pr_number", "issue_number")


def normalize_pull_number_aliases(arguments: dict[str, Any], schema: JsonSchema) -> dict[str, Any]:
    """Map ``pr_number`` / ``issue_number`` to ``pull_number`` for PR-scoped tools."""
    properties = schema.get("properties")
    if not isinstance(properties, dict) or "pull_number" not in properties:
        return arguments
    if "pull_number" in arguments:
        return arguments
    for alias in _PULL_NUMBER_ALIASES:
        if alias not in arguments:
            continue
        normalized = dict(arguments)
        normalized["pull_number"] = arguments[alias]
        del normalized[alias]
        logger.debug(
            "normalized pull_number from {}={} for PR-scoped tool",
            alias,
            arguments[alias],
        )
        return normalized
    return arguments


def _declared_types(schema: JsonSchema | None) -> frozenset[str]:
    """Return the ``type`` keywords a property schema declares."""
    declared = schema.get("type") if schema is not None else None
    if isinstance(declared, str):
        return frozenset({declared})
    if isinstance(declared, list):
        return frozenset(item for item in declared if isinstance(item, str))
    return frozenset()


def _coerce_scalar(value: object, types: frozenset[str]) -> object:
    """Read a string-encoded scalar as the type the schema declares, or leave it."""
    if not isinstance(value, str) or "string" in types:
        return value
    text = value.strip()
    if "integer" in types:
        try:
            return int(text)
        except ValueError:
            return value
    if "number" in types:
        try:
            number = int(text) if text.lstrip("+-").isdigit() else float(text)
        except ValueError:
            return value
        if isinstance(number, float) and not isfinite(number):
            return value
        return number
    if "boolean" in types:
        folded = text.casefold()
        if folded in _TRUE_STRINGS:
            return True
        if folded in _FALSE_STRINGS:
            return False
    return value


def coerce_arguments(arguments: dict[str, Any], schema: JsonSchema) -> dict[str, Any]:
    """Absorb loosely-typed scalars models routinely send at the MCP boundary."""
    arguments = normalize_pull_number_aliases(arguments, schema)
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return arguments
    coerced = dict(arguments)
    for key, value in arguments.items():
        declared = properties.get(key)
        types = _declared_types(declared if isinstance(declared, dict) else None)
        if types:
            coerced[key] = _coerce_scalar(value, types)
    return coerced


def argument_schema_error(
    tool: ToolSpec,
    arguments: dict[str, Any],
    cache: dict[str, Validator],
) -> RpcError | None:
    """Check ``arguments`` against ``tool.input_schema``; return an error or ``None``."""
    validator = cache.get(tool.name)
    if validator is None:
        validator_cls = validator_for(tool.input_schema)
        try:
            validator_cls.check_schema(tool.input_schema)
        except SchemaError as exc:
            return RpcError(
                -32603, f"tool {tool.name} declares an invalid input schema: {exc.message}"
            )
        validator = validator_cls(tool.input_schema)
        cache[tool.name] = validator
    error = best_match(validator.iter_errors(arguments))
    if error is None:
        return None
    return RpcError(
        -32602, f"invalid arguments for {tool.name} at {error.json_path}: {error.message}"
    )


__all__ = [
    "TIME_BUDGET_FIELD",
    "argument_schema_error",
    "charge_tool_call_budget",
    "coerce_arguments",
    "normalize_pull_number_aliases",
    "record_trajectory",
    "span_tool_call_id",
    "tool_result_to_rpc",
    "with_elapsed_notice",
]
