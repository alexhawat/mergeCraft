"""Tool span payload bodies follow the run's content-capture level.

The claude, codex and gemini stream handlers each stamp tool arguments and
results on ``tool.call`` spans. On a run whose review context reports a
non-trusted tier the ``metadata`` cap applies to those bodies too: each body is
replaced by ``.bytes`` / ``.sha256`` of the original, unless an operator-owned
source opts in to exporting bodies. Bodies are kept only when the bound review
context reports the trusted tier: a span closed with no context, or under a
tier that is empty or not recognised, is reduced the same way.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Any

import pytest

from mergecraft.tracing.tool_payload import TOOL_PAYLOAD_ATTRS, cap_tool_payload_attrs

if TYPE_CHECKING:
    from collections.abc import Callable

_INPUT_MARKER = "input-marker-7f3a"
_OUTPUT_MARKER = "output-marker-9c1d"


@pytest.fixture(autouse=True)
def _clean_capture_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    for key in ("MERGECRAFT_TRACING_CONTENT", "MERGECRAFT_TRACING_EXPORT_UNTRUSTED_CONTENT"):
        monkeypatch.delenv(key, raising=False)
    # ``resolve_capture_policy`` reads ``.mergecraft/config.yaml`` from the cwd.
    monkeypatch.chdir(tmp_path)


def _claude(tracer: Any) -> None:
    from mergecraft.agents._stream_consumer import StreamSpanAccumulator
    from mergecraft.agents.claude import _claude_stream_event_handler

    handler, close_all = _claude_stream_event_handler(
        tracer=tracer, parent_span_id=None, model_id="claude-sonnet-4"
    )
    acc = StreamSpanAccumulator(agent_name="claude")
    handler(
        acc,
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {
                "type": "tool_use",
                "id": "tool-1",
                "name": "Read",
                "input": {"file_path": _INPUT_MARKER},
            },
        },
    )
    handler(acc, {"type": "tool_result", "tool_use_id": "tool-1", "content": _OUTPUT_MARKER})
    close_all()


def _codex(tracer: Any) -> None:
    from mergecraft.agents._stream_consumer import StreamSpanAccumulator
    from mergecraft.agents.codex_stream import codex_stream_event_handler

    handler, close_all = codex_stream_event_handler(tracer=tracer, model_id="codex-mini")
    acc = StreamSpanAccumulator(agent_name="codex")
    item = {"type": "tool_call", "id": "tool-1", "name": "shell", "input": _INPUT_MARKER}
    handler(acc, {"type": "item.started", "item": item})
    handler(acc, {"type": "item.completed", "item": item})
    handler(
        acc,
        {
            "type": "item.completed",
            "item": {
                "type": "tool_result",
                "tool_call_id": "tool-1",
                "output": _OUTPUT_MARKER,
            },
        },
    )
    close_all()


def _gemini(tracer: Any) -> None:
    from mergecraft.agents._stream_consumer import StreamSpanAccumulator
    from mergecraft.agents.gemini import _gemini_stream_event_handler

    handler, close_all = _gemini_stream_event_handler(tracer=tracer, model_id="gemini-2")
    acc = StreamSpanAccumulator(agent_name="gemini")
    handler(
        acc,
        {
            "type": "tool_use",
            "tool_id": "tool-1",
            "tool_name": "read_file",
            "parameters": {"p": _INPUT_MARKER},
        },
    )
    handler(
        acc,
        {"type": "tool_result", "tool_id": "tool-1", "status": "success", "output": _OUTPUT_MARKER},
    )
    close_all()


_DRIVERS: dict[str, Callable[[Any], None]] = {"claude": _claude, "codex": _codex, "gemini": _gemini}


def _tool_spans(driver: str, *, trust_tier: str | None) -> list[Any]:
    from mergecraft.tracing import MemorySink, Tracer
    from mergecraft.tracing.review_context import ReviewContext, bind_review_context

    sink = MemorySink()
    tracer = Tracer(sink=sink, session_id="payload-cap", run_id="payload-cap-run")
    if trust_tier is None:
        _DRIVERS[driver](tracer)
    else:
        with bind_review_context(ReviewContext(source="action", trust_tier=trust_tier)):
            _DRIVERS[driver](tracer)
    return [event for event in sink.events if event.kind.startswith("tool.")]


def _all_text(spans: list[Any]) -> str:
    return " ".join(repr(span.attrs) for span in spans)


@pytest.mark.parametrize("driver", sorted(_DRIVERS))
def test_untrusted_run_exports_no_tool_payload_bodies(driver: str) -> None:
    spans = _tool_spans(driver, trust_tier="untrusted")

    assert spans, f"{driver} emitted no tool spans"
    text = _all_text(spans)
    assert _INPUT_MARKER not in text
    assert _OUTPUT_MARKER not in text
    assert spans
    for span in spans:
        assert not set(TOOL_PAYLOAD_ATTRS) & set(span.attrs)


@pytest.mark.parametrize("driver", sorted(_DRIVERS))
def test_untrusted_run_keeps_payload_metadata(driver: str) -> None:
    spans = _tool_spans(driver, trust_tier="untrusted")
    call = next(span for span in spans if span.kind == "tool.call")

    hashed = {key: value for key, value in call.attrs.items() if key.endswith(".sha256")}
    assert hashed, f"{driver} tool.call carries no payload hash"
    items = list(hashed.items())
    assert items
    for key, value in items:
        assert isinstance(value, str)
        assert len(value) == 64
        assert isinstance(call.attrs[key.removesuffix(".sha256") + ".bytes"], int)


def test_metadata_hash_covers_the_original_body() -> None:
    spans = _tool_spans("gemini", trust_tier="untrusted")
    call = next(span for span in spans if span.kind == "tool.call")

    assert call.attrs["tool.output.sha256"] == hashlib.sha256(_OUTPUT_MARKER.encode()).hexdigest()


@pytest.mark.parametrize("driver", sorted(_DRIVERS))
def test_trusted_run_keeps_tool_payload_bodies(driver: str) -> None:
    spans = _tool_spans(driver, trust_tier="trusted")

    assert _INPUT_MARKER in _all_text(spans)


def test_operator_opt_in_lifts_the_untrusted_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MERGECRAFT_TRACING_EXPORT_UNTRUSTED_CONTENT", "true")

    spans = _tool_spans("claude", trust_tier="untrusted")

    assert _OUTPUT_MARKER in _all_text(spans)


def test_content_off_drops_payload_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MERGECRAFT_TRACING_CONTENT", "off")

    spans = _tool_spans("claude", trust_tier="untrusted")
    call = next(span for span in spans if span.kind == "tool.call")

    assert not [key for key in call.attrs if key.endswith(".sha256")]
    assert _OUTPUT_MARKER not in _all_text(spans)


def test_pre_binding_untrusted_floor_applies_the_cap() -> None:
    """Before the resolved tier is stamped, the raw event floor decides."""
    from mergecraft.tracing import MemorySink, Tracer
    from mergecraft.tracing.review_context import ReviewContext, bind_review_context

    sink = MemorySink()
    tracer = Tracer(sink=sink, session_id="payload-cap", run_id="payload-cap-run")
    context = ReviewContext(source="action", raw_event_trust_floor="untrusted")
    with bind_review_context(context):
        _claude(tracer)

    assert _OUTPUT_MARKER not in _all_text(list(sink.events))


def _body_keys(spans: list[Any]) -> set[str]:
    return {key for span in spans for key in span.attrs if key in TOOL_PAYLOAD_ATTRS}


@pytest.mark.parametrize("driver", sorted(_DRIVERS))
def test_span_closed_without_a_review_context_is_reduced(driver: str) -> None:
    spans = _tool_spans(driver, trust_tier=None)

    assert spans, f"{driver} emitted no tool spans"
    text = _all_text(spans)
    assert _INPUT_MARKER not in text
    assert _OUTPUT_MARKER not in text
    assert _body_keys(spans) == set()
    assert any(key.endswith(".sha256") for span in spans for key in span.attrs)


@pytest.mark.parametrize("tier", ["TRUSTED", "trusted ", "elevated", "unknown"])
def test_unrecognised_tier_is_reduced(tier: str) -> None:
    spans = _tool_spans("claude", trust_tier=tier)

    assert spans
    assert _OUTPUT_MARKER not in _all_text(spans)
    assert _body_keys(spans) == set()


def test_bound_context_without_a_tier_is_reduced() -> None:
    from mergecraft.tracing import MemorySink, Tracer
    from mergecraft.tracing.review_context import ReviewContext, bind_review_context

    sink = MemorySink()
    tracer = Tracer(sink=sink, session_id="payload-cap", run_id="payload-cap-run")
    with bind_review_context(ReviewContext(source="cli")):
        _claude(tracer)

    spans = list(sink.events)
    assert spans
    assert _OUTPUT_MARKER not in _all_text(spans)
    assert _body_keys(spans) == set()


@pytest.mark.parametrize("tier", [None, "", "untrusted", "elevated"])
def test_cap_keeps_bodies_only_for_the_trusted_tier(tier: str | None) -> None:
    attrs = {"tool.name": "Read", "tool.output": _OUTPUT_MARKER}

    capped = cap_tool_payload_attrs(dict(attrs), trust_tier=tier)

    assert capped == {
        "tool.name": "Read",
        "tool.output.bytes": len(_OUTPUT_MARKER),
        "tool.output.sha256": hashlib.sha256(_OUTPUT_MARKER.encode()).hexdigest(),
    }
    assert cap_tool_payload_attrs(dict(attrs), trust_tier="trusted") == attrs


@pytest.mark.parametrize("tier", [None, "", "untrusted", "elevated"])
def test_failed_cap_drops_bodies_unless_trusted(
    tier: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.tracing import MemorySink, Tracer, tool_payload
    from mergecraft.tracing.review_context import ReviewContext, bind_review_context

    def _fail(attrs: dict[str, Any], *, trust_tier: str | None) -> dict[str, Any]:
        raise RuntimeError("cap unavailable")

    monkeypatch.setattr(tool_payload, "cap_tool_payload_attrs", _fail)
    sink = MemorySink()
    tracer = Tracer(sink=sink, session_id="payload-cap", run_id="payload-cap-run")
    if tier is None:
        _claude(tracer)
    else:
        with bind_review_context(ReviewContext(source="action", trust_tier=tier)):
            _claude(tracer)

    spans = [event for event in sink.events if event.kind.startswith("tool.")]
    assert spans
    assert _OUTPUT_MARKER not in _all_text(spans)
    assert _body_keys(spans) == set()


def test_failed_cap_keeps_bodies_on_a_trusted_run(monkeypatch: pytest.MonkeyPatch) -> None:
    from mergecraft.tracing import tool_payload

    def _fail(attrs: dict[str, Any], *, trust_tier: str | None) -> dict[str, Any]:
        raise RuntimeError("cap unavailable")

    monkeypatch.setattr(tool_payload, "cap_tool_payload_attrs", _fail)

    spans = _tool_spans("claude", trust_tier="trusted")

    assert _OUTPUT_MARKER in _all_text(spans)
