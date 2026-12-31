"""Batch HD — Gemini/Codex ``llm.call`` span token attrs (#436).

Pins that terminal stream usage (Gemini ``result``, Codex ``turn.completed``)
reaches ``cost.tokens_*`` and ``gen_ai.usage.*`` on the traced ``llm.call``
span.

The Gemini events are the recorded ``gemini-cli/ok`` capture, whose ``result``
reports tokens as ``stats``. The Codex events are the recorded ``codex/ok``
capture; partial-usage cases are derived from its ``turn.completed`` event.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from tests.support.recorded import recorded_stream

from mergecraft.agents import gemini as gemini_mod
from mergecraft.agents._stream_consumer import StreamSpanAccumulator
from mergecraft.agents.codex_stream import codex_stream_event_handler
from mergecraft.tracing.sinks import MemorySink
from mergecraft.tracing.tracer import Tracer


def _gemini_recorded(event_type: str) -> dict[str, Any]:
    """Return the first recorded ``gemini-cli/ok`` event of ``event_type``."""
    events = [json.loads(line) for line in recorded_stream("gemini-cli", "ok")]
    return next(event for event in events if event.get("type") == event_type)


_GEMINI_STATS = _gemini_recorded("result")["stats"]
#: The CLI's ``output_tokens`` leaves out the tokens the model spent thinking;
#: ``total_tokens - input_tokens`` is everything the turn produced.
_GEMINI_SPENT_OUTPUT = _GEMINI_STATS["total_tokens"] - _GEMINI_STATS["input_tokens"]
_GEMINI_THINKING = _GEMINI_SPENT_OUTPUT - _GEMINI_STATS["output_tokens"]


def _codex_recorded(event_type: str) -> dict[str, Any]:
    """Return the first recorded ``codex/ok`` event of ``event_type``."""
    events = [json.loads(line) for line in recorded_stream("codex", "ok")]
    return next(event for event in events if event.get("type") == event_type)


_CODEX_USAGE = _codex_recorded("turn.completed")["usage"]


def _gemini_tracer() -> tuple[MemorySink, Tracer]:
    sink = MemorySink()
    return sink, Tracer(sink=sink, session_id="hd-gem-session", run_id="hd-gem-run")


def _gemini_spans(sink: MemorySink, kind: str) -> list[Any]:
    return [event for event in sink.events if getattr(event, "kind", None) == kind]


def _codex_handler() -> tuple[Any, Any, MemorySink, StreamSpanAccumulator]:
    sink = MemorySink()
    tracer = Tracer(sink=sink, session_id="hd-codex-session", run_id="hd-codex-run")
    handler, close_all = codex_stream_event_handler(
        tracer=tracer,
        model_id="gpt-5.3-codex",
    )
    return handler, close_all, sink, StreamSpanAccumulator(agent_name="codex")


def _codex_llm_attrs(sink: MemorySink) -> dict[str, Any]:
    llm_events = [event for event in sink.events if event.kind == "llm.call"]
    assert len(llm_events) == 1, f"expected one llm.call span, got {len(llm_events)}"
    return llm_events[0].attrs


def _assert_span_token_attrs(
    attrs: dict[str, Any],
    *,
    input_tokens: int,
    output_tokens: int,
) -> None:
    assert attrs["gen_ai.usage.input_tokens"] == input_tokens
    assert attrs["gen_ai.usage.output_tokens"] == output_tokens
    assert attrs["cost.tokens_in"] == input_tokens
    assert attrs["cost.tokens_out"] == output_tokens


# --- #436 Gemini ``result`` → ``llm.call`` span attrs -------------------------


def test_result_event_usage_reaches_the_llm_span_token_attrs() -> None:
    """Token counts on the terminal ``result`` event must land on ``llm.call``."""
    sink, tracer = _gemini_tracer()
    handler, close_all = gemini_mod._gemini_stream_event_handler(tracer=tracer, model_id="gemini-3")
    acc = StreamSpanAccumulator(agent_name="gemini")

    handler(acc, _gemini_recorded("init"))
    handler(acc, _gemini_recorded("result"))
    close_all()

    _assert_span_token_attrs(
        _gemini_spans(sink, "llm.call")[0].attrs,
        input_tokens=_GEMINI_STATS["input_tokens"],
        output_tokens=_GEMINI_SPENT_OUTPUT,
    )


def test_result_event_partial_usage_stamps_zero_for_missing_output_tokens() -> None:
    """Defensive branch: ``stats`` without output or total counts must not invent one."""
    sink, tracer = _gemini_tracer()
    handler, close_all = gemini_mod._gemini_stream_event_handler(tracer=tracer, model_id="gemini-3")
    acc = StreamSpanAccumulator(agent_name="gemini")
    result = _gemini_recorded("result")
    stats = {
        key: value
        for key, value in result["stats"].items()
        if key not in {"output_tokens", "total_tokens"}
    }

    handler(acc, _gemini_recorded("init"))
    handler(acc, {**result, "stats": stats})
    close_all()

    attrs = _gemini_spans(sink, "llm.call")[0].attrs
    assert attrs["gen_ai.usage.input_tokens"] == stats["input_tokens"]
    assert attrs["gen_ai.usage.output_tokens"] == 0
    assert attrs["cost.tokens_in"] == stats["input_tokens"]
    assert attrs["cost.tokens_out"] == 0


# --- #436 Codex ``turn.completed`` → ``llm.call`` span attrs ------------------


def test_turn_completed_usage_reaches_the_llm_span_token_attrs() -> None:
    """Token counts on ``turn.completed`` must land on the thread's ``llm.call``."""
    handler, close_all, sink, acc = _codex_handler()

    handler(acc, _codex_recorded("thread.started"))
    handler(acc, {**_codex_recorded("turn.completed"), "total_cost_usd": 0.75})
    close_all()

    _assert_span_token_attrs(
        _codex_llm_attrs(sink),
        input_tokens=_CODEX_USAGE["input_tokens"],
        output_tokens=_CODEX_USAGE["output_tokens"],
    )


def test_turn_completed_partial_usage_stamps_zero_for_missing_output_tokens() -> None:
    """``turn.completed`` with only ``input_tokens`` must not invent output counts."""
    handler, close_all, sink, acc = _codex_handler()

    handler(acc, _codex_recorded("thread.started"))
    handler(acc, {**_codex_recorded("turn.completed"), "usage": {"input_tokens": 7}})
    close_all()

    attrs = _codex_llm_attrs(sink)
    assert attrs["gen_ai.usage.input_tokens"] == 7
    assert attrs["gen_ai.usage.output_tokens"] == 0
    assert attrs["cost.tokens_in"] == 7
    assert attrs["cost.tokens_out"] == 0


# --- compatibility pins (agent usage + span attrs agree) ----------------------


def test_gemini_result_usage_reaches_both_agent_usage_and_span_attrs() -> None:
    """Run-level ``AgentUsage`` and ``llm.call`` span attrs must agree."""
    sink, tracer = _gemini_tracer()
    handler, close_all = gemini_mod._gemini_stream_event_handler(tracer=tracer, model_id="gemini-3")
    acc = StreamSpanAccumulator(agent_name="gemini")

    for line in recorded_stream("gemini-cli", "ok"):
        handler(acc, json.loads(line))
    close_all()

    usage = acc.to_usage()
    assert usage is not None
    assert usage.input_tokens == _GEMINI_STATS["input_tokens"]
    assert usage.output_tokens == _GEMINI_SPENT_OUTPUT

    _assert_span_token_attrs(
        _gemini_spans(sink, "llm.call")[0].attrs,
        input_tokens=_GEMINI_STATS["input_tokens"],
        output_tokens=_GEMINI_SPENT_OUTPUT,
    )


# --- Gemini thinking tokens and malformed ``stats`` --------------------------


def test_gemini_thinking_tokens_are_charged_as_spent_output() -> None:
    """The recorded ``ok`` run spent tokens on thinking that ``output_tokens`` leaves out.

    Budgets charge input plus output, so the difference ``total - input -
    output`` is charged as output, as Codex and Claude Code report reasoning
    inside their output count. It is also stamped on the span as
    ``mergecraft.usage.reasoning_tokens``, an informational attribute that is
    never added to a total, so nothing is counted twice.
    """
    assert _GEMINI_THINKING > 0, "the recorded ok run no longer spends thinking tokens"
    sink, tracer = _gemini_tracer()
    handler, close_all = gemini_mod._gemini_stream_event_handler(tracer=tracer, model_id="gemini-3")
    acc = StreamSpanAccumulator(agent_name="gemini")

    for line in recorded_stream("gemini-cli", "ok"):
        handler(acc, json.loads(line))
    close_all()

    usage = acc.to_usage()
    assert usage is not None
    assert usage.input_tokens + usage.output_tokens == _GEMINI_STATS["total_tokens"]
    attrs = _gemini_spans(sink, "llm.call")[0].attrs
    assert attrs["mergecraft.usage.reasoning_tokens"] == _GEMINI_THINKING
    assert attrs["cost.tokens_out"] == _GEMINI_THINKING + _GEMINI_STATS["output_tokens"]


def test_a_total_not_above_input_plus_output_charges_the_reported_output() -> None:
    """With no thinking (``total`` equals input plus output) nothing is added."""
    result = _gemini_recorded("result")
    stats = {
        **result["stats"],
        "total_tokens": _GEMINI_STATS["input_tokens"] + _GEMINI_STATS["output_tokens"],
    }
    sink, tracer = _gemini_tracer()
    handler, close_all = gemini_mod._gemini_stream_event_handler(tracer=tracer, model_id="gemini-3")
    acc = StreamSpanAccumulator(agent_name="gemini")

    handler(acc, _gemini_recorded("init"))
    handler(acc, {**result, "stats": stats})
    close_all()

    usage = acc.to_usage()
    assert usage is not None
    assert usage.output_tokens == _GEMINI_STATS["output_tokens"]
    assert "mergecraft.usage.reasoning_tokens" not in _gemini_spans(sink, "llm.call")[0].attrs


def _usage_for(stats: dict[str, Any]) -> Any:
    handler, close_all = gemini_mod._gemini_stream_event_handler(tracer=None, model_id="gemini-3")
    acc = StreamSpanAccumulator(agent_name="gemini")
    handler(acc, {**_gemini_recorded("result"), "stats": stats})
    close_all()
    return acc.to_usage()


@pytest.mark.parametrize("bad", ["abc", True, -5, None, 1.5, [3], {"n": 3}])
@pytest.mark.parametrize("field", ["input_tokens", "output_tokens", "total_tokens", "cached"])
def test_a_bad_stats_field_is_ignored_and_the_others_still_count(field: str, bad: object) -> None:
    """A non-numeric, boolean, negative or fractional field never raises or goes negative.

    Only that field is ignored: the run still reports the usage of the others.
    """
    stats = {**_GEMINI_STATS, field: bad}

    usage = _usage_for(stats)

    assert usage is not None
    assert usage.input_tokens == (0 if field == "input_tokens" else _GEMINI_STATS["input_tokens"])
    reported_output = 0 if field == "output_tokens" else _GEMINI_STATS["output_tokens"]
    spent = (
        reported_output
        if field in {"input_tokens", "total_tokens"}
        else max(reported_output, _GEMINI_SPENT_OUTPUT)
    )
    assert usage.output_tokens == spent
    assert usage.cache_read_tokens == (None if field == "cached" else _GEMINI_STATS["cached"])


def test_an_integral_float_field_counts_as_its_integer() -> None:
    usage = _usage_for({**_GEMINI_STATS, "input_tokens": float(_GEMINI_STATS["input_tokens"])})

    assert usage is not None
    assert usage.input_tokens == _GEMINI_STATS["input_tokens"]


def test_codex_turn_completed_usage_reaches_both_agent_usage_and_span_attrs() -> None:
    """Run-level ``AgentUsage`` and ``llm.call`` span attrs must agree."""
    handler, close_all, sink, acc = _codex_handler()
    usage_payload = {
        **_CODEX_USAGE,
        "output_tokens_details": {"reasoning_tokens": 4},
    }

    handler(acc, _codex_recorded("thread.started"))
    handler(
        acc,
        {
            **_codex_recorded("turn.completed"),
            "usage": usage_payload,
            "total_cost_usd": 0.75,
        },
    )
    close_all()

    usage = acc.to_usage()
    assert usage is not None
    assert usage.input_tokens == _CODEX_USAGE["input_tokens"]
    assert usage.output_tokens == _CODEX_USAGE["output_tokens"]
    assert usage.cost_usd == 0.75

    attrs = _codex_llm_attrs(sink)
    _assert_span_token_attrs(
        attrs,
        input_tokens=_CODEX_USAGE["input_tokens"],
        output_tokens=_CODEX_USAGE["output_tokens"],
    )
    assert attrs["mergecraft.usage.reasoning_tokens"] == 4
