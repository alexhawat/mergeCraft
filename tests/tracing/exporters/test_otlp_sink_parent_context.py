"""OTel exporter contract for real trace, span, and parent identifiers.

``OTLPSink.write`` maps mergeCraft identifiers onto the OTel ``SpanContext`` and
passes a parent context to ``start_span``. The recording seam below exposes those
SDK identifiers so this test protects the existing exporter behavior.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from tests.tracing.exporters.conftest import export_events_via_otlp_sink

pytestmark = pytest.mark.usefixtures("otlp_exporter_installed")

_CANARY_ENDPOINT = "http://127.0.0.1:1/canary-374-parent-context"
_TRACE_ID_HEX = "37400000000000000000000000000001"
# First 16 hex chars must differ — OTel span_id is 64-bit (16 hex digits).
_PARENT_SPAN_ID = "37400000000000010000000000000001"
_CHILD_SPAN_ID = "37400000000000020000000000000002"


@pytest.fixture(autouse=True)
def _enrich_recording_with_span_context(monkeypatch: pytest.MonkeyPatch) -> None:
    """Augment the recording seam with OTel ``span_id`` / parent from ``SpanContext``.

    Production Logfire reads column ids from OTel context, not mergeCraft attrs.
    Enrich the recording payload from the actual ended span so assertions inspect
    those identifiers instead of the parallel mergeCraft string attributes.
    """
    pytest.importorskip("opentelemetry")

    from mergecraft.tracing import exporters

    original_on_end = exporters._RecordingSpanProcessor.on_end

    def enriched_on_end(self: Any, span: Any) -> None:
        original_on_end(self, span)
        if not exporters._RECORDING_PAYLOADS:
            return
        chunk = exporters._RECORDING_PAYLOADS[-1]
        parsed = json.loads(chunk.decode("utf-8"))
        payload = parsed[0] if isinstance(parsed, list) else parsed

        span_ctx = span.get_span_context()
        payload["otel_span_id"] = format(int(span_ctx.span_id), "016x")

        parent = getattr(span, "parent", None)
        payload["otel_parent_span_id"] = (
            format(int(parent.span_id), "016x") if parent is not None else None
        )

        exporters._RECORDING_PAYLOADS[-1] = b"[" + exporters.json_dumps(payload) + b"]"

    monkeypatch.setattr(exporters._RecordingSpanProcessor, "on_end", enriched_on_end)


def _mergecraft_otel_span_id(mergecraft_span_id: str) -> str:
    """Map mergeCraft ``span_id`` to the OTel width W6 will use (issue #374)."""
    return mergecraft_span_id[:16]


def test_child_export_carries_otel_parent_and_mergecraft_span_id(
    trace_event_payload: dict[str, Any],
) -> None:
    """Child ``TraceEvent`` must link to parent OTel ``span_id`` and carry event ``span_id``."""
    pytest.importorskip("opentelemetry")

    from mergecraft.tracing import TraceEvent

    parent_event = TraceEvent.model_validate(
        trace_event_payload
        | {
            "kind": "provider.call",
            "span_id": _PARENT_SPAN_ID,
            "parent_span_id": None,
            "trace_id": _TRACE_ID_HEX,
        }
    )
    child_event = TraceEvent.model_validate(
        trace_event_payload
        | {
            "kind": "llm.call",
            "span_id": _CHILD_SPAN_ID,
            "parent_span_id": _PARENT_SPAN_ID,
            "trace_id": _TRACE_ID_HEX,
        }
    )

    parent_recorded, child_recorded = export_events_via_otlp_sink(
        [parent_event, child_event],
        endpoint=_CANARY_ENDPOINT,
        service_name="mergecraft-otel-parent-374",
    )

    expected_parent_otel = _mergecraft_otel_span_id(_PARENT_SPAN_ID)
    expected_child_otel = _mergecraft_otel_span_id(_CHILD_SPAN_ID)

    assert parent_recorded["otel_parent_span_id"] is None, (
        "root provider.call must have no OTel parent context"
    )
    assert parent_recorded["otel_span_id"] == expected_parent_otel, (
        "exported OTel span_id must equal mergeCraft event.span_id (first 16 hex chars); "
        f"expected {expected_parent_otel!r}, got {parent_recorded['otel_span_id']!r}"
    )

    assert child_recorded["otel_span_id"] == expected_child_otel, (
        "exported OTel span_id must equal mergeCraft event.span_id (first 16 hex chars); "
        f"expected {expected_child_otel!r}, got {child_recorded['otel_span_id']!r}"
    )
    assert child_recorded["otel_parent_span_id"] == expected_parent_otel, (
        "child span OTel parent must equal parent span's OTel span_id; "
        f"expected {expected_parent_otel!r}, got {child_recorded['otel_parent_span_id']!r}"
    )
