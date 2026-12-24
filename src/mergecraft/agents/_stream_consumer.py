"""Shared NDJSON stream consumer for agent driver migrations (W6).

Module: mergecraft.agents._stream_consumer
Depends: mergecraft.agents.shared, mergecraft.tracing.event, loguru

The W6 migration replaces ``subprocess.run(..., capture_output=True)`` with
incremental reads in the agent drivers that can stream. The driver's stdout is
a sequence of NDJSON events (Claude ``stream-json``, ``codex exec --json``,
``gemini --output-format stream-json``); each event becomes either a
``tool.call`` or ``llm.call`` span emitted through the standard tracer
pathway, so the existing ``MemorySink`` / ``JSONLFileSink`` surface sees it.

The consumer is intentionally **driver-agnostic**: it knows how to read lines
from a stream, parse them as JSON, skip malformed lines (W6.5), render
operator-facing lines through ``stream_render`` (plan 13 W7), and surface a
classifier callback for driver-specific span emission.

Per-harness payload coverage (OB3 — recorded, not faked; plan §OB3.1 note):
    - **OpenCode HTTP path** (``opencode_serve.py::prompt_session``): full
      visibility — mergeCraft sends the prompt and reads the completion over
      HTTP, so ``gen_ai.input.messages`` / ``gen_ai.output.messages`` /
      ``gen_ai.usage.*`` are all populated. The executed model is NOT
      reliably reported by the session response, so ``gen_ai.response.model``
      is left unset there rather than guessed (D11 — a guessed value would
      fake the fallback signal). The ``opencode run`` CLI fallback is not
      payload-wired.
    - **claude** (``stream-json``): ``assistant`` message snapshots carry text +
      thinking blocks → output messages and reasoning (incl.
      ``redacted_thinking`` → ``provider_redacted``) and the message's
      ``usage``; they open one ``provider.call`` / ``llm.call`` per
      ``message.id`` (several snapshots of one message, or the same message
      also sent as ``stream_event``-wrapped streaming-API events, count once).
      ``tool_use`` blocks open ``tool.call`` spans and feed the read-boundary
      audit; ``tool_result`` blocks in ``user`` messages close them.
      ``--effort`` is the one exposed request knob. The raw API request
      (system prompt, tools) is never seen.
    - **codex** (``exec --json``): ``message.completed`` carries assistant
      text → output messages; ``reasoning`` items carry reasoning text;
      ``turn.completed`` usage carries ``output_tokens_details.reasoning_tokens``;
      ``model_reasoning_effort`` (written into ``config.toml`` by mergeCraft)
      is the one exposed request knob.
    - **gemini** (``--output-format stream-json``): assistant ``message``
      events carry text (``"delta": true`` chunks, concatenated) → output
      messages. No reasoning text or request-parameter visibility. The
      ``result`` stats carry no separate thinking count: ``total_tokens -
      input_tokens - output_tokens`` is charged at the output rate and stamped
      as ``mergecraft.usage.reasoning_tokens``, an upper bound for thinking if
      the CLI folds other tokens (tool-use prompts) into the total.
    - **cursor / other CLI harnesses**: no payload visibility at all — nothing
      is emitted rather than faked.
    In every case the bodies route through OB2's ``capture_text`` under the
    policy resolved from ``derive_trust_tier()`` output (D7/D9); where a
    harness cannot supply a payload, no attribute is emitted.

Exports:
    StreamSpanAccumulator -- per-run aggregator for usage + final output.
    consume_stream -- iterate a line stream and dispatch events to a classifier.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from loguru import logger

from mergecraft.agents.shared import resolve_cache_read
from mergecraft.agents.stream_render import emit_rendered_stream_line
from mergecraft.utils import activity

if TYPE_CHECKING:
    from mergecraft.agents.shared import AgentUsage
    from mergecraft.tracing.tracer import Span

# A classifier decides for each parsed event whether to emit a tool.call span,
# an llm.call span, or drop the event entirely. The callable receives the
# parsed dict and the StreamSpanAccumulator; the driver-level code resolves
# the tracer and parent span id and calls ``_emit_event_span`` (defined in
# this module) when a span should be opened and closed.
EventHandler = Callable[["StreamSpanAccumulator", dict[str, Any]], None]


@dataclass(slots=True)
class StreamSpanAccumulator:
    """Per-run aggregator: folds partial usage events into a final ``AgentUsage``.

    Claude ``stream-json`` reports each message's usage on its ``assistant``
    snapshots (and, with partial messages, on ``message_start`` /
    ``message_delta``), not as a single terminal record; the driver folds in
    only what a message adds, and the terminal ``result`` replaces the
    totals. The accumulator buffers them so the final ``AgentUsage`` matches
    what the legacy blob parser would have surfaced.
    """

    agent_name: str
    tokens_in: int = 0
    tokens_out: int = 0
    cache_read: int = 0
    cache_write: int = 0
    # How much of ``cache_read`` is disjoint from ``tokens_in`` and therefore
    # has to be added to it — see ``CacheReadTokens``.
    cache_read_additive: int = 0
    cost_usd: float | None = None
    cost_note: str | None = None
    final_output: str | None = None
    parsed_event_count: int = 0
    malformed_event_count: int = 0
    # First provider-reported fatal error seen on the stream. Providers report
    # these on stdout as structured events, not on stderr, so without capturing
    # them the run's only failure signal is whatever unrelated text the CLI
    # happened to leave on stderr (#445).
    stream_error: str | None = None
    # Bubblewrap namespace failures on command_execution items (plan 13 W8 / #553).
    user_namespace_failure_reported: bool = False
    run_health_notes: list[str] = field(default_factory=list)
    # Set by stream budget enforcement to stop the provider before further spend.
    halt_reason: str | None = None

    def set_stream_error(self, message: str | None) -> None:
        """Record the first provider-reported fatal error on this stream."""
        text = (message or "").strip()
        if text and self.stream_error is None:
            self.stream_error = text

    def replace_stream_error(self, message: str | None) -> None:
        """Record the latest provider-reported error, replacing an earlier notice."""
        text = (message or "").strip()
        if text:
            self.stream_error = text

    def clear_stream_error(self) -> None:
        """Forget a reported error the provider itself recovered from."""
        self.stream_error = None

    def absorb_usage(self, usage_payload: Mapping[str, Any] | None) -> None:
        """Fold one event's ``usage`` mapping into the accumulator totals."""
        if not isinstance(usage_payload, dict):
            return
        self.tokens_in += int(
            usage_payload.get("input_tokens") or usage_payload.get("inputTokens") or 0
        )
        self.tokens_out += int(
            usage_payload.get("output_tokens") or usage_payload.get("outputTokens") or 0
        )
        cache_read = resolve_cache_read(usage_payload)
        self.cache_read += cache_read.reported
        self.cache_read_additive += cache_read.additive
        self.cache_write += int(
            usage_payload.get("cache_creation_input_tokens")
            or usage_payload.get("cacheWriteTokens")
            or 0
        )
        cost = usage_payload.get("total_cost_usd")
        if cost is None:
            cost = usage_payload.get("cost_usd")
        if isinstance(cost, (int, float)):
            self.cost_usd = (self.cost_usd or 0.0) + float(cost)

    def replace_usage(self, usage_payload: Mapping[str, Any] | None) -> None:
        """Replace the accumulator totals with one event's authoritative ``usage``.

        Some streams (Claude ``stream-json``, the recorded W5 fixture) emit
        ``message_start`` and ``message_delta`` events whose ``usage``
        fields roll up incrementally, then emit a final ``result`` event
        whose ``usage`` is the authoritative total. Calling ``replace_usage``
        on the ``result`` event avoids double-counting tokens and matches
        the legacy blob-parse shape that W5.7's equivalence test pins.

        T2 adds OpenAI ``prompt_tokens_details.cached_tokens`` /
        ``input_tokens_details.cached_tokens`` recognition so the
        MiniMax / opencode Responses / Chat Completions paths populate
        ``cache_read`` alongside the Anthropic-native
        ``cache_read_input_tokens`` field. Any native Anthropic value still
        wins, and how much of the count is additive is recorded on
        ``cache_read_additive`` for ``to_usage``.
        """
        if not isinstance(usage_payload, dict):
            return
        self.tokens_in = int(
            usage_payload.get("input_tokens") or usage_payload.get("inputTokens") or 0
        )
        self.tokens_out = int(
            usage_payload.get("output_tokens") or usage_payload.get("outputTokens") or 0
        )
        cache_read = resolve_cache_read(usage_payload)
        self.cache_read = cache_read.reported
        self.cache_read_additive = cache_read.additive
        self.cache_write = int(
            usage_payload.get("cache_creation_input_tokens")
            or usage_payload.get("cacheWriteTokens")
            or 0
        )
        cost = usage_payload.get("total_cost_usd")
        if cost is None:
            cost = usage_payload.get("cost_usd")
        if isinstance(cost, (int, float)):
            self.cost_usd = float(cost)

    def set_output(self, output: str | None) -> None:
        """Replace the run's accumulated output text (last write wins)."""
        if output is not None:
            self.final_output = output

    def to_usage(self) -> AgentUsage | None:
        """Render the accumulator as an ``AgentUsage`` if any field was set.

        ``input_tokens`` adds ``cache_read`` only when the count is disjoint
        from the reported input total (the Anthropic-native counters).
        OpenAI-style ``cached_tokens`` are already inside the reported input
        count, so adding them again inflates the reported prompt size (#273,
        D16). ``cache_read_tokens`` reports the cached count either way.
        """
        from mergecraft.agents.shared import AgentUsage

        if (
            self.tokens_in == 0
            and self.tokens_out == 0
            and self.cache_read == 0
            and self.cache_write == 0
            and self.cost_usd is None
        ):
            return None
        return AgentUsage(
            agent=self.agent_name,
            input_tokens=self.tokens_in + self.cache_read_additive + self.cache_write,
            output_tokens=self.tokens_out,
            cache_read_tokens=self.cache_read or None,
            cache_write_tokens=self.cache_write or None,
            cost_usd=self.cost_usd,
            cost_note=self.cost_note,
        )


def _safe_iter_lines(stream: Iterable[str]) -> Iterator[str]:
    """Yield lines from a stdout stream, tolerating ``None`` and broken pipes."""
    for raw in stream:
        if raw is None:
            continue
        text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
        yield text


def _safe_invoke_handler(
    handler: EventHandler,
    accumulator: StreamSpanAccumulator,
    event: dict[str, Any],
) -> None:
    """Invoke ``handler`` and log handler failures without aborting the stream."""
    try:
        handler(accumulator, event)
    except Exception as exc:
        logger.warning(
            "stream consumer handler failed on event type={!r}: {}",
            event.get("type"),
            exc,
        )


def _resolve_active_span_for_otel_bridge() -> Span | None:
    """Return the currently active mergeCraft ``Span`` for the OTel bridge.

    The lookup is lazy (the import is deferred to the call site) so the
    stream consumer never pulls the tracer module at import time. The
    function returns ``None`` when tracing is disabled, when no span is
    active, or when the optional tracer import is unavailable — the
    result is the same as the pre-T3.2 behaviour: the handler runs
    unwrapped.
    """
    try:
        from mergecraft.tracing import tracer as _tracer_mod
        from mergecraft.tracing.tracer import Span as _Span
    except ImportError:
        return None
    active = _tracer_mod._ACTIVE_SPAN.get()
    if isinstance(active, _Span):
        return active
    return None


def consume_stream(
    *,
    raw_stream: Iterable[str],
    accumulator: StreamSpanAccumulator,
    handler: EventHandler,
) -> None:
    """Read NDJSON lines from ``raw_stream`` and dispatch each event to ``handler``.

    Args:
        raw_stream: Line iterator from a ``subprocess.Popen.stdout`` (text mode).
        accumulator: Per-run aggregator; mutated in place as events arrive.
        handler: Driver-specific callable that inspects one parsed event dict
            and emits any spans via the driver-level tracer. The handler is
            free to ignore events (``content_block_delta`` partials,
            heartbeat events) and is the right place to mutate
            ``accumulator`` (e.g. ``accumulator.absorb_usage(event["usage"])``).

    Examples:
        >>> acc = StreamSpanAccumulator(agent_name="claude")
        >>> consume_stream(raw_stream=[], accumulator=acc, handler=lambda *a, **k: None)
        >>> acc.to_usage() is None
        True
    """
    for raw_line in _safe_iter_lines(raw_stream):
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            event = json.loads(stripped)
        except (json.JSONDecodeError, ValueError):  # fmt: skip
            accumulator.malformed_event_count += 1
            logger.warning("stream consumer skipped malformed line: {!r}", stripped[:200])
            continue

        if not isinstance(event, dict):
            accumulator.malformed_event_count += 1
            logger.warning("stream consumer skipped non-object event: {!r}", stripped[:200])
            continue

        accumulator.parsed_event_count += 1

        activity.mark_activity()
        emit_rendered_stream_line(event)

        # T3.2 — when a mergeCraft span is active, wrap the handler call in
        # ``attach_trace_context`` so any nested OTel auto-instrumented
        # operation (e.g. an ``httpx`` call inside a tool) inherits the
        # run's ``trace_id`` without the driver code having to know
        # about mergeCraft's tracer. The lookup is lazy to avoid
        # circular imports at module load time; a missing span (the
        # disabled path) leaves the handler unwrapped, exactly the
        # pre-T3.2 behaviour.
        active_span = _resolve_active_span_for_otel_bridge()
        if active_span is not None:
            try:
                from mergecraft.tracing.otel_bridge import attach_trace_context
            except ImportError:
                attach_trace_context = None  # type: ignore[assignment]
            if attach_trace_context is not None:
                with attach_trace_context(active_span):
                    _safe_invoke_handler(handler, accumulator, event)
                if accumulator.halt_reason:
                    break
                continue
        _safe_invoke_handler(handler, accumulator, event)
        if accumulator.halt_reason:
            break


__all__ = [
    "EventHandler",
    "StreamSpanAccumulator",
    "consume_stream",
]
