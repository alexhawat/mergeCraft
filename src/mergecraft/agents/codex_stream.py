"""Codex NDJSON stream parsing and span bookkeeping for ``codex exec --json``."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any, Final

from loguru import logger

from mergecraft.agents.shared import AgentUsage, log_token_table, resolve_cache_read
from mergecraft.agents.stream_bookkeeping import sync_open_pair_bookkeeping
from mergecraft.tracing._tool_attrs import (
    emit_verb_subevent,
    enrich_tool_request,
    enrich_tool_response,
)
from mergecraft.tracing.genai import (
    ModelParams,
    input_messages_attrs,
    output_messages_attrs,
    request_attrs,
    thinking_attrs,
)
from mergecraft.tracing.redaction import redact_tool_payload
from mergecraft.tracing.tracer import (
    ProviderLLMPair,
    Span,
    _close_provider_llm_pair,
    _open_provider_llm_pair,
)
from mergecraft.utils import gha_log

if TYPE_CHECKING:
    from collections.abc import Callable

    from mergecraft.agents._stream_consumer import StreamSpanAccumulator
    from mergecraft.mcp.tool_state import ToolState
    from mergecraft.tracing.content import ContentCapture
    from mergecraft.tracing.tracer import Tracer

# O4 — the reasoning effort written into ``config.toml`` is the one request
# parameter the codex harness exposes to mergeCraft; the constant keeps the
# TOML value and the span attribute (``mergecraft.reasoning_effort``) from
# drifting apart.
CODEX_MODEL_REASONING_EFFORT = "high"


def parse_codex_payload(data: dict[str, Any]) -> tuple[str, AgentUsage | None]:
    output = str(data.get("result") or data.get("output") or data.get("message") or "")
    usage_raw = data.get("usage") or {}
    usage: AgentUsage | None = None
    if usage_raw or data.get("total_cost_usd") is not None:
        input_tokens = int(usage_raw.get("input_tokens") or usage_raw.get("inputTokens") or 0)
        output_tokens = int(usage_raw.get("output_tokens") or usage_raw.get("outputTokens") or 0)
        cache_read = resolve_cache_read(usage_raw)
        cache_write = int(
            usage_raw.get("cache_creation_input_tokens") or usage_raw.get("cacheWriteTokens") or 0
        )
        cost = data.get("total_cost_usd")
        usage = AgentUsage(
            agent="codex",
            input_tokens=input_tokens + cache_read.additive + cache_write,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read.reported or None,
            cache_write_tokens=cache_write or None,
            cost_usd=float(cost) if cost is not None else None,
        )
        log_token_table(
            input_tokens=input_tokens,
            cache_read=cache_read.reported,
            cache_write=cache_write,
            output=output_tokens,
            cost_usd=usage.cost_usd,
        )
    return output, usage


def _sole_open_llm_span(open_pairs: dict[str, ProviderLLMPair | None]) -> Any:
    """Return the llm span of the single open provider pair, else ``None``.

    Codex's ``message.completed`` / reasoning ``item.completed`` events do
    not carry the thread id, so payload attrs can only be stamped when
    exactly one pair is open (the typical shape — one thread per run).
    """
    live = [pair.llm for pair in open_pairs.values() if pair is not None]
    return live[0] if len(live) == 1 else None


# Codex shows its model at most 10,000 tokens of a command's output, counted as four
# bytes each, and cuts the middle; ``aggregated_output`` still carries all of it. Read
# from the source of the pinned CLI (0.179.0: ``unified_exec`` and its model catalog).
_CODEX_MODEL_OUTPUT_BYTES: Final[int] = 40_000


def _record_command_execution(
    tool_state: ToolState | None,
    item: dict[str, Any],
    output_text: str,
    *,
    environment_failure: bool = False,
) -> None:
    """Record one finished ``command_execution`` item on the run's trajectory (#858).

    When the driver detected the nested user-namespace signature in the output,
    the row is stamped ``failure_class="environment"`` explicitly (#1083): the
    sandbox refused to *start* the command, and the exit code alone would record
    that refusal as an ordinary — even successful — shell row, leaving the
    capability loss invisible to the packet's ``run_health`` section.
    """
    if tool_state is None:
        return
    from mergecraft.evidence.trajectory import (
        _EXEC_OUTPUT_TAIL_CHARS,
        record_driver_exec,
        record_tool_call,
    )

    if environment_failure:
        try:
            record_tool_call(
                tool_state,
                tool="shell",
                arguments={"command": str(item.get("command") or "")},
                ok=False,
                # The sandbox never started the command, so it has no outcome.
                # ``outcome_ok=False`` would also make the trajectory audit emit
                # a Critical ``unresolved-failure`` for a capability loss that is
                # advisory by design (#1083).
                outcome_ok=None,
                error=output_text[-_EXEC_OUTPUT_TAIL_CHARS:]
                or "codex platform sandbox unavailable",
                failure_class="environment",
            )
        except Exception as exc:  # evidence never breaks the stream it describes
            logger.debug("trajectory: failed to record sandbox capability loss — {}", exc)
        return

    raw_code = item.get("exit_code")
    status = str(item.get("status") or "")
    record_driver_exec(
        tool_state,
        command=item.get("command"),
        exit_code=raw_code
        if isinstance(raw_code, int) and not isinstance(raw_code, bool)
        else None,
        output=output_text,
        failed=status == "failed",
        declined=status == "declined",
        output_cut=len(output_text.encode("utf-8", "replace")) > _CODEX_MODEL_OUTPUT_BYTES,
    )


def codex_stream_event_handler(
    *,
    tracer: Tracer | None,
    model_id: str,
    capture_policy: ContentCapture | None = None,
    input_prompt: str | None = None,
    tool_state: ToolState | None = None,
) -> tuple[
    Callable[[StreamSpanAccumulator, dict[str, Any]], None],
    Callable[[], None],
]:
    """Build a ``consume_stream`` handler for codex NDJSON events (W6).

    Codex ``--json`` events:
      - ``thread.started``: open a ``llm.call`` span for the thread.
      - ``mcp_tool_call`` items carry the request and terminal response for an
        MCP tool. Open on ``item.started`` and close on ``item.completed``.
      - ``item.started`` with legacy ``item.type == "tool_call"``: open a
        ``tool.call`` span keyed on the tool call id.
      - ``item.completed`` with ``item.type == "tool_call"``: stamp
        the tool call's name + input on the open span.
      - ``item.completed`` with ``item.type == "tool_result"``: close
        the matching ``tool.call`` span.
      - ``item.completed`` with ``item.type == "reasoning"``: capture the
        reasoning text on the open ``llm.call`` span (O6/D9, OB3) — gated
        by ``capture_policy``; reasoning inherits the prompt gate.
      - ``message.completed``: surface the assistant text as the
        run's final output; with ``capture_policy`` set, also capture the
        output messages on the open ``llm.call`` span (O5, OB3).
      - ``turn.completed``: replace the accumulator's usage with the
        authoritative final usage and close the thread's ``llm.call``
        span. An earlier ``error`` the turn recovered from is cleared.

    ``item.completed`` with ``item.type == "command_execution"`` is also recorded
    on ``tool_state``'s trajectory (#858) when one is supplied: a command Codex ran
    natively never crosses the MCP door, so this is the only place its real outcome
    is seen. Recording is evidence only and never raises.

    ``capture_policy=None`` (the default) keeps the pre-OB3 attribute
    surface byte-identical: no payload attrs are stamped. The driver
    resolves it via ``resolve_capture_policy(ctx.tool_state.trust_tier)``
    — the ``derive_trust_tier()`` output, never an env fallback (D7).
    """
    open_tool_spans: dict[str, dict[str, Any]] = {}
    open_pairs: dict[str, ProviderLLMPair | None] = {}
    open_pair_bookkeeping: dict[str, dict[str, Any]] = {}
    turn_failed = False

    def close_tool_span(tool_id: str, output: Any, *, failed: bool) -> None:
        entry = open_tool_spans.pop(tool_id, None)
        if entry is None:
            return
        span = entry["span"]
        enrich_tool_response(span, output=output)
        if failed:
            span.set_attribute("tool.exit_code", "error")
            span.set_status("error", "tool result reported failure")
        span.close()
        emit_verb_subevent(
            tracer,
            parent_span_id=span.span_id,
            tool_name=entry["name"],
            attrs=dict(span._attrs),
        )

    def capture_assistant_output(accumulator: StreamSpanAccumulator, text: Any) -> None:
        if not isinstance(text, str) or not text:
            return
        accumulator.set_output(text)
        if capture_policy is not None:
            llm_span = _sole_open_llm_span(open_pairs)
            if llm_span is not None:
                for attr_key, attr_value in output_messages_attrs(
                    [{"role": "assistant", "content": text}],
                    policy=capture_policy,
                ).items():
                    llm_span.set_attribute(attr_key, attr_value)

    def handler(
        accumulator: StreamSpanAccumulator,
        event: dict[str, Any],
    ) -> None:
        nonlocal turn_failed
        event_type = str(event.get("type") or "")

        if not event_type:
            output, usage = parse_codex_payload(event)
            if output:
                accumulator.set_output(output)
            if usage is not None:
                usage_dict = {
                    "input_tokens": usage.input_tokens,
                    "output_tokens": usage.output_tokens,
                    "total_cost_usd": usage.cost_usd,
                }
                accumulator.replace_usage(usage_dict)
                sync_open_pair_bookkeeping(open_pair_bookkeeping, usage_dict)
            return

        # Codex reports a fatal turn failure as a stdout event, never on
        # stderr. With no branch here the message was counted and dropped, and
        # the run surfaced whatever unrelated line stderr happened to hold —
        # PR #443 reported "Reading additional input from stdin..." for a quota
        # exhaustion (#445).
        if event_type in {"error", "turn.failed"}:
            turn_failed = turn_failed or event_type == "turn.failed"
            payload = event.get("error")
            message = (
                payload.get("message")
                if isinstance(payload, dict)
                else (payload if isinstance(payload, str) else None)
            )
            if not message:
                message = event.get("message")
            accumulator.replace_stream_error(str(message) if message else None)
            return

        if event_type == "thread.started":
            thread_id = str(event.get("thread_id") or "default")
            if thread_id in open_pairs:
                return
            if tracer is not None:
                pair = _open_provider_llm_pair(
                    tracer,
                    model_id=model_id,
                    family="responses_api",
                    provider_id="openai_codex",
                )
                if pair is not None:
                    pair.llm.set_attribute("model.event", "thread.started")
                    pair.llm.set_attribute("gen_ai.system", "openai")
                    pair.llm.set_attribute("gen_ai.operation.name", "chat")
                    pair.llm.set_attribute("gen_ai.request.model", model_id)
                    pair.llm.set_attribute("gen_ai.response.model", model_id)
                    for attr_key, attr_value in request_attrs(
                        model=None,
                        params=ModelParams(reasoning_effort=CODEX_MODEL_REASONING_EFFORT),
                    ).items():
                        pair.llm.set_attribute(attr_key, attr_value)
                    if capture_policy is not None and input_prompt:
                        for attr_key, attr_value in input_messages_attrs(
                            [{"role": "user", "content": input_prompt}],
                            policy=capture_policy,
                        ).items():
                            pair.llm.set_attribute(attr_key, attr_value)
                open_pairs[thread_id] = pair
                open_pair_bookkeeping[thread_id] = {"tokens_in": 0, "tokens_out": 0}
            return

        if event_type == "item.started":
            item = event.get("item") or {}
            if not isinstance(item, dict) or item.get("type") not in ("tool_call", "mcp_tool_call"):
                return
            tool_id = str(item.get("id") or "")
            tool_name = str(item.get("tool") or item.get("name") or "unknown")
            if not tool_id:
                return
            if tool_id in open_tool_spans:
                return
            if tracer is not None:
                span = tracer.start_span("tool.call")
                # Results can arrive out of order. Keep the explicit parent
                # without holding a ContextVar frame across stream callbacks.
                if isinstance(span, Span):
                    span.ts_start_ns = time.time_ns()
                span.set_attribute("tool.name", tool_name)
                span.set_attribute("tool.id", tool_id)
                span.set_attribute("tool.server", str(item.get("server") or "codex"))
                span.set_attribute("gen_ai.operation.name", "execute_tool")
                span.set_attribute("gen_ai.tool.name", tool_name)
                span.set_attribute("gen_ai.tool.call.id", tool_id)
                open_tool_spans[tool_id] = {"span": span, "name": tool_name}
            return

        if event_type == "item.completed":
            item = event.get("item") or {}
            if not isinstance(item, dict):
                return
            item_type = item.get("type")
            if item_type == "agent_message":
                capture_assistant_output(accumulator, item.get("text"))
                return
            if item_type == "mcp_tool_call":
                tool_id = str(item.get("id") or "")
                entry = open_tool_spans.get(tool_id)
                if entry is None:
                    return
                span = entry["span"]
                arguments = item.get("arguments")
                span.set_attribute("tool.input", arguments)
                span.set_attribute("gen_ai.tool.input", redact_tool_payload(arguments))
                enrich_tool_request(span, arguments=arguments)
                # MCP tool errors still carry a result. Transport errors carry an error object.
                result = item.get("result")
                close_tool_span(
                    tool_id,
                    result if result is not None else item.get("error"),
                    failed=item.get("status") == "failed",
                )
                return
            if item_type == "tool_call":
                tool_id = str(item.get("id") or "")
                entry = open_tool_spans.get(tool_id)
                if entry is None:
                    return
                span_obj = entry.get("span")
                if span_obj is not None:
                    resolved_name = str(item.get("name") or entry.get("name") or "unknown")
                    entry["name"] = resolved_name
                    span_obj.set_attribute("tool.name", resolved_name)
                    span_obj.set_attribute("gen_ai.tool.name", resolved_name)
                    tool_input = str(item.get("input") or "")
                    span_obj.set_attribute("tool.input", tool_input)
                    span_obj.set_attribute("gen_ai.tool.input", redact_tool_payload(tool_input))
                    enrich_tool_request(span_obj, arguments=tool_input)
                return
            if item_type == "tool_result":
                tool_id = str(
                    item.get("tool_call_id") or item.get("call_id") or item.get("id") or ""
                )
                close_tool_span(
                    tool_id,
                    item.get("output", item.get("content", "")),
                    failed=bool(item.get("is_error")),
                )
                return
            if item_type == "command_execution":
                from mergecraft.agents.codex import (
                    is_user_namespace_failure,
                    user_namespace_failure_hint,
                )

                output_text = str(item.get("aggregated_output") or "")
                raw_code = item.get("exit_code")
                command_failed = (
                    isinstance(raw_code, int) and not isinstance(raw_code, bool) and raw_code != 0
                ) or str(item.get("status") or "").lower() in {"failed", "errored"}
                # A successful `rg`/`cat` over this very file contains the bwrap
                # strings; only a command the sandbox actually refused counts as
                # the capability loss (#1083). The hint still follows the marker
                # text, as it always has, so an exit-zero bubblewrap refusal is
                # reported instead of silently passing.
                sandbox_marker = is_user_namespace_failure(output_text)
                sandbox_unavailable = command_failed and sandbox_marker
                _record_command_execution(
                    tool_state, item, output_text, environment_failure=sandbox_unavailable
                )
                if sandbox_marker and not accumulator.user_namespace_failure_reported:
                    accumulator.user_namespace_failure_reported = True
                    hint = user_namespace_failure_hint()
                    logger.warning("{}", hint)
                    gha_log.warning(
                        "Codex platform sandbox unavailable: bubblewrap cannot create a user "
                        "namespace inside this container. See logs for remedies."
                    )
                    run_health_line = (
                        "Codex native shell unavailable: bubblewrap cannot create a user "
                        "namespace in this container; the review continues with mergeCraft "
                        "MCP tools only (capability loss recorded as run-scope evidence)."
                    )
                    accumulator.run_health_notes.append(run_health_line)
                    logger.info("run_health: {}", run_health_line)
                return
            if item_type == "reasoning":
                if capture_policy is not None:
                    reasoning_text = item.get("text")
                    llm_span = _sole_open_llm_span(open_pairs)
                    if llm_span is not None and isinstance(reasoning_text, str):
                        for attr_key, attr_value in thinking_attrs(
                            reasoning_text, policy=capture_policy
                        ).items():
                            llm_span.set_attribute(attr_key, attr_value)
                return
            return

        if event_type == "message.completed":
            message = event.get("message") or {}
            content = message.get("content") if isinstance(message, dict) else None
            capture_assistant_output(accumulator, content)
            return

        if event_type == "turn.completed":
            # Codex also sends ``error`` for a fault it retries itself
            # ("Reconnecting... 1/5"). A turn that then completes recovered from
            # it; a turn that did not ends in ``turn.failed``, which stays final.
            if accumulator.stream_error is not None and not turn_failed:
                logger.warning("codex recovered from a stream error: {}", accumulator.stream_error)
                accumulator.clear_stream_error()
            usage = event.get("usage") if isinstance(event.get("usage"), dict) else None
            if usage is not None:
                accumulator.replace_usage(usage)
                completed_thread_id = event.get("thread_id")
                active_key = (
                    completed_thread_id
                    if isinstance(completed_thread_id, str) and completed_thread_id
                    else None
                )
                sync_open_pair_bookkeeping(
                    open_pair_bookkeeping,
                    usage,
                    active_key=active_key,
                )
            cost = event.get("total_cost_usd")
            if isinstance(cost, (int, float)) and usage is not None:
                accumulator.cost_usd = float(cost)
            reasoning_tokens: int | None = None
            if isinstance(usage, dict):
                details = usage.get("output_tokens_details")
                if isinstance(details, dict) and isinstance(
                    details.get("reasoning_tokens"), (int, float)
                ):
                    reasoning_tokens = int(details["reasoning_tokens"])
            for key in list(open_pairs.keys()):
                pair = open_pairs[key]
                bookkeeping = open_pair_bookkeeping.get(key, {})
                if pair is not None:
                    pair.llm.set_attribute("cost.tokens_in", bookkeeping.get("tokens_in", 0))
                    pair.llm.set_attribute("cost.tokens_out", bookkeeping.get("tokens_out", 0))
                    pair.llm.set_attribute(
                        "gen_ai.usage.input_tokens", bookkeeping.get("tokens_in", 0)
                    )
                    pair.llm.set_attribute(
                        "gen_ai.usage.output_tokens", bookkeeping.get("tokens_out", 0)
                    )
                    if reasoning_tokens is not None:
                        pair.llm.set_attribute(
                            "mergecraft.usage.reasoning_tokens", reasoning_tokens
                        )
            for key in list(open_pairs.keys()):
                _close_provider_llm_pair(open_pairs.pop(key))
            open_pair_bookkeeping.clear()
            return

    def close_all() -> None:
        for entry in list(open_tool_spans.values()):
            span_obj = entry.get("span")
            if span_obj is not None:
                span_obj.close()
        open_tool_spans.clear()
        for key in list(reversed(list(open_pairs.keys()))):
            _close_provider_llm_pair(open_pairs.pop(key))
        open_pair_bookkeeping.clear()

    return handler, close_all
