"""Public tracing package surface.

Batch A (W2) ships the configuration schema, the canonical event model, the
local JSONL sink, and the redaction boundary. Remote exporters land in W8
behind the optional ``[tracing]`` extra (D6).
"""

from __future__ import annotations

from mergecraft.tracing.cap import TRACE_ATTRS_JSON_MAX_BYTES, cap_event_attrs
from mergecraft.tracing.event import TraceEvent
from mergecraft.tracing.exporters import OTLPSink
from mergecraft.tracing.sinks import (
    JSONLFileSink,
    MemorySink,
    MultiSink,
    NullSink,
    RedactingSink,
    read_jsonl_events,
    sink_factory,
)
from mergecraft.tracing.tracer import (
    _ACTIVE_SPAN,
    NullTracer,
    Span,
    Tracer,
    get_tracer_from_settings,
    resolve_correlation_from_env,
    resolve_session_id,
)


def current_tracer() -> Tracer | NullTracer | None:
    """Return the tracer that owns the currently-active mergeCraft ``Span``.

    Used by narrow instrumentation sites (``instrument_httpx`` consumers,
    custom provider wires) when the caller has not been handed a tracer
    explicitly but is known to be invoked under a traced span. Returns
    ``None`` when tracing is disabled or no span is active — the caller
    must treat that as a no-op rather than falling back to a fresh tracer
    (a fresh tracer would orphan the new span from the run's trace tree).
    """
    active = _ACTIVE_SPAN.get()
    if isinstance(active, Span):
        return active.tracer
    return None


def resolve_driver_tracer() -> Tracer | None:
    """Tracer for CLI stream drivers: prefer the live run tracer.

    Production reviews already have an in-flight ``agent.attempt`` span on
    the process tracer. Reusing that tracer is what parents ``tool.call`` /
    per-turn ``llm.call`` onto the same Logfire tree. A fresh ``Tracer``
    from ``claim_sink`` orphans those spans (or never flushes them).

    Tests that pre-seed ``_PENDING_SINK`` without opening a parent span
    still take the ``claim_sink`` fallback.
    """
    live = current_tracer()
    if isinstance(live, Tracer):
        return live
    try:
        from mergecraft.tracing.resolve import resolve_active_tracing
        from mergecraft.tracing.sinks import claim_sink

        sink = claim_sink(resolve_active_tracing())
    except Exception:
        return None
    if sink is None:
        return None
    correlation = resolve_correlation_from_env()
    session_id = resolve_session_id()
    run_id = str(correlation.get("run_id") or session_id)
    return Tracer(sink=sink, session_id=session_id, run_id=run_id)


__all__ = [
    "TRACE_ATTRS_JSON_MAX_BYTES",
    "JSONLFileSink",
    "MemorySink",
    "MultiSink",
    "NullSink",
    "NullTracer",
    "OTLPSink",
    "RedactingSink",
    "Span",
    "TraceEvent",
    "Tracer",
    "cap_event_attrs",
    "current_tracer",
    "get_tracer_from_settings",
    "read_jsonl_events",
    "resolve_driver_tracer",
    "sink_factory",
]
