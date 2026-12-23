"""Sink implementations and the ``sink_factory`` resolver (W2.3).

A *sink* is anything that knows how to ``write(event)`` for a
:class:`mergecraft.tracing.event.TraceEvent`. The hierarchy:

- :class:`NullSink` — no-op. ``emit`` is provided for the disabled-path
  short-circuit (convention 9): the attrs callable is never invoked.
- :class:`JSONLFileSink` — appends to ``<trace_dir>/YYYY-MM-DD.jsonl`` and
  rotates daily via a settable ``clock`` (W1.4). ``retention_days`` (default
  30) drives :meth:`JSONLFileSink.purge_expired` (D8).
- :class:`MemorySink` — in-memory list used by the structural test and
  available for fixtures.
- :class:`MultiSink` — fan-out. Each child write is wrapped in try/except
  (convention 6) so one misbehaving sink never fails the run.
- :class:`RedactingSink` — wraps a sink (including :class:`MultiSink`) and
  redacts :attr:`TraceEvent.attrs` before delegating ``write``. Redaction is
  applied once, before fan-out — D7.

:func:`sink_factory` resolves :class:`mergecraft.config.settings.TracingSettings`
to a live sink. When ``enabled`` is false, it returns a :class:`NullSink`
without touching the filesystem. ``logfire`` and ``otel`` types are
implemented in :mod:`mergecraft.tracing.exporters` behind the optional
``[tracing]`` extra (W8 / D6); when the extra is absent the factory
degrades to :class:`NullSink` with a clear warning (convention 5).

Exports:
    NullSink, JSONLFileSink, MemorySink, MultiSink, RedactingSink
    sink_factory, read_jsonl_events
"""

from __future__ import annotations

import json
from contextvars import ContextVar
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger

from mergecraft.tracing.cap import cap_event_attrs
from mergecraft.tracing.redaction import redact_event

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from mergecraft.tracing.event import TraceEvent


def _now_utc() -> datetime:
    """Return the current UTC datetime — the default ``clock`` for sinks."""
    return datetime.now(UTC)


class NullSink:
    """No-op sink. The disabled path (convention 9) and the test default."""

    def emit(self, kind: str, attrs_source: Callable[[], dict[str, Any]]) -> None:
        """No-op. ``attrs_source`` is intentionally never called (W1.11)."""

    def write(
        self,
        event: TraceEvent | str,
        attrs_source: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        """No-op write — accepts emit-style calls from disabled-path tests."""
        if isinstance(event, str) and attrs_source is not None:
            self.emit(event, attrs_source)


_PENDING_SINK: ContextVar[object | None] = ContextVar("mergecraft_pending_trace_sink", default=None)
_TRACING_SINK_FINGERPRINT_ATTR = "_mergecraft_tracing_fingerprint"
_DISABLED_SINK_TOPOLOGY = "disabled"


def _tracing_sink_topology_fingerprint(tracing_settings: Any) -> str:
    """Stable sink-transport key for ``claim_sink`` handoff matching.

    Compares only ``enabled`` and sink ``type`` values — not endpoints, paths,
    retention, or other transport parameters. A disabled consumer does not
    request a transport and may claim any pending handoff; an enabled consumer
    with sinks must match the pending topology.
    """
    enabled = getattr(tracing_settings, "enabled", False)
    if not enabled:
        return _DISABLED_SINK_TOPOLOGY
    sinks = getattr(tracing_settings, "sinks", None) or []
    types: list[str] = []
    for entry in sinks:
        sink_type = getattr(entry, "type", None)
        if sink_type is None and isinstance(entry, dict):
            sink_type = entry.get("type")
        if sink_type is not None:
            types.append(str(sink_type))
    return json.dumps(sorted(types), separators=(",", ":"))


def _pending_handoff_compatible(pending_topology: str, tracing_settings: Any) -> bool:
    """Return whether a staged sink matches the consumer's transport request."""
    consumer_topology = _tracing_sink_topology_fingerprint(tracing_settings)
    if consumer_topology == _DISABLED_SINK_TOPOLOGY:
        return True
    return pending_topology == consumer_topology


def _tag_tracing_sink(sink: Any, tracing_settings: Any) -> Any:
    """Attach the topology fingerprint used by :func:`claim_sink`."""
    setattr(
        sink,
        _TRACING_SINK_FINGERPRINT_ATTR,
        _tracing_sink_topology_fingerprint(tracing_settings),
    )
    return sink


class MemorySink:
    """In-memory sink — records every event in a redacted list."""

    def __init__(self) -> None:
        self.events: list[TraceEvent] = []

    def write(self, event: TraceEvent) -> None:
        redacted = redact_event(event)
        capped_attrs = cap_event_attrs(redacted.model_dump())["attrs"]
        self.events.append(redacted.model_copy(update={"attrs": capped_attrs}))


class JSONLFileSink:
    """Append-only JSONL file sink with daily rotation and retention purge.

    Parameters
    ----------
    trace_dir : Path
        Directory where ``YYYY-MM-DD.jsonl`` files are written.
    clock : Callable[[], datetime], optional
        Returns the current UTC datetime; defaults to :func:`datetime.now`.
        Settable as an attribute so tests can advance the clock.
    """

    def __init__(
        self,
        trace_dir: Path,
        clock: Callable[[], datetime] | None = None,
        *,
        retention_days: int = 30,
    ) -> None:
        self.trace_dir = trace_dir
        self.clock = clock if clock is not None else _now_utc
        self.retention_days = retention_days
        self.purge_expired()

    def write(self, event: TraceEvent) -> None:
        """Append ``event`` to today's JSONL file (best-effort)."""
        day_str = self.clock().strftime("%Y-%m-%d")
        path = self.trace_dir / f"{day_str}.jsonl"
        # Same redact-then-cap pass as MemorySink: nothing reaches disk unredacted.
        redacted = redact_event(event)
        capped_attrs = cap_event_attrs(redacted.model_dump())["attrs"]
        persisted = redacted.model_copy(update={"attrs": capped_attrs})
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(persisted.model_dump()) + "\n")
        except OSError as exc:
            logger.warning("trace sink JSONLFileSink write failed: {}", exc)

    def purge_expired(self) -> None:
        """Remove daily trace files older than :attr:`retention_days` (mtime)."""
        if not self.trace_dir.exists():
            return
        cutoff = self.clock().timestamp() - self.retention_days * 86_400
        for path in self.trace_dir.glob("????-??-??.jsonl"):
            try:
                date.fromisoformat(path.stem)
            except ValueError:
                continue
            try:
                mtime = path.stat().st_mtime
            except OSError as exc:
                logger.warning("trace sink stat failed for {}: {}", path, exc)
                continue
            if mtime < cutoff:
                try:
                    path.unlink()
                except OSError as exc:
                    logger.warning("trace sink unlink failed for {}: {}", path, exc)


class MultiSink:
    """Fan-out across a fixed list of child sinks.

    Each child's ``write`` is wrapped in a try/except — one failing child
    must never break the others or the caller (convention 6).
    """

    def __init__(self, sinks: list[Any]) -> None:
        self.sinks = list(sinks)

    def write(self, event: TraceEvent) -> None:
        for sink in self.sinks:
            try:
                sink.write(event)
            except Exception as exc:
                logger.warning("trace sink {} failed: {}", type(sink).__name__, exc)

    def flush(self) -> None:
        """Best-effort flush — propagate to children that expose ``flush``.

        Each child's ``flush`` is wrapped in try/except (convention 6): one
        failing child's flush must never break the others or the caller.
        Children without a ``flush`` attribute are skipped silently.
        """
        for sink in self.sinks:
            flush = getattr(sink, "flush", None)
            if flush is None:
                continue
            try:
                flush()
            except Exception as exc:
                logger.warning("trace sink {} flush failed: {}", type(sink).__name__, exc)


class RedactingSink:
    """Wraps a sink and redacts ``attrs`` before delegating ``write``.

    D7: redaction runs once, before fan-out. The wrapper exposes the inner
    sink as :attr:`inner` so callers (and tests) can assert the structural
    ordering ``RedactingSink(MultiSink([...]))``.
    """

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    def write(self, event: TraceEvent) -> None:
        redacted = redact_event(event)
        capped_attrs = cap_event_attrs(redacted.model_dump())["attrs"]
        try:
            self.inner.write(redacted.model_copy(update={"attrs": capped_attrs}))
        except Exception as exc:
            logger.warning("trace sink write failed: {}", exc)

    def flush(self) -> None:
        """Best-effort flush — delegate to the inner sink (convention 6)."""
        flush = getattr(self.inner, "flush", None)
        if flush is None:
            return
        try:
            flush()
        except Exception as exc:
            logger.warning("trace sink flush failed: {}", exc)


_DEFAULT_LOCAL_TRACES_PATH = ".mergecraft/traces/"


def _reset_exporter_test_seam() -> None:
    """Clear the exporter module's test seam (see :func:`sink_factory`).

    The seam (``_ACTIVE_TRACER_PROVIDERS`` / ``_LAST_ENDPOINT`` / …) is
    test-only state that production code never reads; it is reset here so a
    *disabled* resolution is observed as disabled even when a prior test in
    the same session constructed an ``OTLPSink``. The W7.8 contract pins this
    through ``has_active_tracer_provider() is False``. The import is lazy so
    the factory stays usable when the ``[tracing]`` extra is absent.
    """
    try:
        from mergecraft.tracing.exporters import _reset_test_seam

        _reset_test_seam()
    except ImportError:
        pass


def _null_sink(tracing_settings: Any) -> Any:
    """Build a tagged :class:`NullSink`, resetting the exporter test seam.

    Every :class:`NullSink` outcome of :func:`sink_factory` funnels through
    here so the disabled path, the "enabled but no remote children" path
    (telemetry off / opt-out), and the post-dedupe empty path cannot drift:
    each must leave ``has_active_tracer_provider()`` observing a disabled
    resolution.
    """
    _reset_exporter_test_seam()
    return _tag_tracing_sink(NullSink(), tracing_settings)


def sink_factory(tracing_settings: Any) -> Any:
    """Resolve :class:`TracingSettings` to a live sink.

    When ``tracing.enabled`` is false, returns a :class:`NullSink` without
    touching the filesystem (convention 9). Otherwise, builds one sink per
    ``sinks`` entry, wraps them in :class:`MultiSink`, then :class:`RedactingSink`
    (D7). ``logfire`` and ``otel`` are reserved for the ``[tracing]`` extra
    that ships in W8 — until then they raise ``NotImplementedError``.

    Every :class:`NullSink` outcome goes through :func:`_null_sink`, which
    resets the exporter test seam so the disabled invariant holds regardless
    of which branch produced the no-op sink.
    """
    if not getattr(tracing_settings, "enabled", False):
        return _null_sink(tracing_settings)

    children: list[Any] = []
    for entry in tracing_settings.sinks:
        sink_type = getattr(entry, "type", None)
        if sink_type == "jsonl_file":
            raw_path = getattr(entry, "path", None) or _DEFAULT_LOCAL_TRACES_PATH
            from mergecraft.enterprise.runtime import effective_retention_days

            enterprise_days = effective_retention_days()
            retention_days = (
                enterprise_days
                if enterprise_days is not None
                else int(getattr(tracing_settings, "retention_days", 30))
            )
            jsonl_sink = JSONLFileSink(Path(raw_path), retention_days=retention_days)
            children.append(jsonl_sink)
            continue
        if sink_type == "memory":
            children.append(MemorySink())
            continue
        if sink_type in {"logfire", "otel"}:
            # W8 / D6 — delegated to the lazy exporters module. The module
            # degrades to ``NullSink`` with a clear warning when the
            # ``[tracing]`` extra is uninstalled (convention 5).
            from mergecraft.enterprise.runtime import (
                remote_export_allowed,
                trace_export_residency_refusal,
            )

            if not remote_export_allowed():
                continue
            from mergecraft.tracing.sink_trust import restrict_sink_entry

            entry = restrict_sink_entry(entry)
            refusal = trace_export_residency_refusal(entry)
            if refusal is not None:
                logger.warning("tracing {} sink refused: {}", sink_type, refusal)
                continue
            from mergecraft.tracing.exporters import build_remote_sink

            children.append(build_remote_sink(entry))
            continue
        msg = f"unknown tracing sink type: {sink_type!r}"
        raise ValueError(msg)

    if not children:
        return _null_sink(tracing_settings)
    from mergecraft.tracing.exporters import dedupe_otlp_sinks

    children = dedupe_otlp_sinks(children)
    if not children:
        return _null_sink(tracing_settings)
    resolved = _tag_tracing_sink(RedactingSink(MultiSink(children)), tracing_settings)
    _PENDING_SINK.set(resolved)
    return resolved


def flush_sink(sink: object | None) -> None:
    """Call one sink's ``flush()`` once; a failure is logged, never raised."""
    flush = getattr(sink, "flush", None)
    if not callable(flush):
        return
    try:
        flush()
    except Exception as exc:
        logger.warning("trace sink {} flush failed: {}", type(sink).__name__, exc)


def claim_sink(tracing_settings: Any) -> Any:
    """Claim a sink already resolved for this context, or build one.

    The handoff lets a caller inspect an in-memory sink before an emit-site
    tracer claims it. Production callers that did not pre-resolve a sink take
    the normal factory path.

    A pending sink is honored when the consumer does not request a conflicting
    sink transport (disabled / no sinks) or when its topology matches
    ``tracing_settings``. A stale ``sink_factory`` handoff whose transport
    differs (memory vs otel on xdist workers) is discarded.
    """
    pending = _PENDING_SINK.get()
    if pending is not None:
        _PENDING_SINK.set(None)
        pending_fp = getattr(pending, _TRACING_SINK_FINGERPRINT_ATTR, None)
        if pending_fp is not None and _pending_handoff_compatible(pending_fp, tracing_settings):
            return pending
    resolved = sink_factory(tracing_settings)
    _PENDING_SINK.set(None)
    return resolved


def read_jsonl_events(path: Path) -> Iterator[dict[str, Any]]:
    """Yield parsed JSON objects from a JSONL file, skipping malformed lines."""
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


__all__ = [
    "JSONLFileSink",
    "MemorySink",
    "MultiSink",
    "NullSink",
    "RedactingSink",
    "claim_sink",
    "flush_sink",
    "read_jsonl_events",
    "sink_factory",
]
