"""W5.1, W5.2, W5.6, W5.7 — per-event spans from a recorded stream.

The W6 implementation will switch ``agents/claude.py`` and ``agents/codex.py``
to ``--output-format stream-json`` (or ``codex exec --json``) and consume the
event stream incrementally. The four contracts here pin the shape of the
spans and the robustness of the parser.

All four tests carry a non-strict ``xfail`` marker — they are expected
to fail until W6 wires the streaming read loop. After W6 lands, the test-
creator will be re-dispatched to remove the markers and the tests will pass
without modification.

Design notes
------------

- The recorded stream is delivered via ``patch_driver_subprocess`` (current
  driver shape is ``subprocess.run``; W6 will likely switch to
  ``subprocess.Popen`` — the patch handles both).
- The driver is invoked with the truncated ``--output-format`` family: this
  fixture deliberately writes the **full stream** to ``stdout`` so that
  the parser must iterate even if the driver still uses ``capture_output=True``.
  W6 must therefore switch to a streaming read or to per-line iteration to
  pass the test.
- The ``captured_streaming_sink`` fixture routes tracing through the
  production ``sink_factory`` and the MemorySink. The driver must use the
  standard tracer pathway (``get_tracer_from_settings`` or W6's chosen
  injection mechanism) so the spans land here.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

import pytest
from tests.tracing.streaming.conftest import (
    CLAUDE_TOOL_CALL_STREAM,
    CODEX_TOOL_CALL_STREAM,
    MALFORMED_STREAM,
    claude_code_parallel_subagent_stream,
    claude_code_partial_messages_stream,
    claude_code_partial_subagent_stream,
    claude_code_tool_stream,
    serialize_stream,
)

if TYPE_CHECKING:
    pass  # noqa: TC005


# ----------------------------------------------------------------------------
# W5.1 — per-tool.call spans
# ----------------------------------------------------------------------------


def test_streaming_events_produce_tool_call_spans(
    patch_driver_subprocess: Any,
    make_agent_run_context: Any,
    captured_streaming_sink: Any,
) -> None:
    """W5.1 — one ``tool.call`` span per tool event with timing.

    Drives ``_run_claude_once`` with a recorded stream fixture that includes
    exactly one ``tool_use`` + ``tool_result`` pair. After W6 migrates the
    driver to ``stream-json`` consumption, the read loop must emit one
    ``tool.call`` span whose ``attrs`` carry the tool name and identifiers,
    and whose ``ts_end_ns`` is greater than ``ts_start_ns`` (i.e. the parser
    measures tool-call duration).
    """
    from mergecraft.agents.claude import _run_claude_once

    recorded_stdout = serialize_stream(CLAUDE_TOOL_CALL_STREAM)
    recorded = patch_driver_subprocess(
        "mergecraft.agents.shared",
        stdout=recorded_stdout,
        stderr="",
        returncode=0,
    )

    ctx = make_agent_run_context()
    result = _run_claude_once(
        cli="/usr/bin/claude",
        prompt="review this diff",
        ctx=ctx,
        mcp_config=str(ctx.tmpdir) + "/mcp.json",
    )

    assert result.success, f"driver failed: {result.error!r}"
    assert recorded, "driver did not invoke subprocess"
    assert recorded[-1]["cmd"], "driver did not invoke subprocess"

    captured_streaming_sink.record()
    tool_spans = captured_streaming_sink.by_kind.get("tool.call", [])
    assert len(tool_spans) == 1, (
        f"expected exactly 1 tool.call span, got {len(tool_spans)}: "
        f"{[s.attrs.get('tool.name') for s in tool_spans]}"
    )

    span = tool_spans[0]
    assert span.attrs.get("tool.name") == "Read", (
        f"first tool.call should be the Read event, got {span.attrs.get('tool.name')!r}"
    )
    # The span must carry timing — ts_end_ns must be >= ts_start_ns (a driver
    # that emits without measuring has a zero-duration span and is broken).
    assert span.ts_end_ns >= span.ts_start_ns, (
        f"tool.call span has invalid timing: start={span.ts_start_ns} end={span.ts_end_ns}"
    )
    # And the duration must be a real interval (W6 must apply monotonic
    # `time.time_ns`; an instantaneous emission is also broken).
    assert span.ts_end_ns > span.ts_start_ns, (
        "tool.call span has zero duration; W6 must measure tool-call timing"
    )


# ----------------------------------------------------------------------------
# W5.2 — per-llm.call spans with token attributes
# ----------------------------------------------------------------------------


def test_streaming_events_produce_llm_call_spans(
    patch_driver_subprocess: Any,
    make_agent_run_context: Any,
    captured_streaming_sink: Any,
) -> None:
    """W5.2 — one ``llm.call`` span per message with token attributes.

    The recorded Claude stream has two ``message_start`` events (one per
    turn). After W6, each turn must produce one ``llm.call`` span with
    ``cost.tokens_in`` / ``cost.tokens_out`` populated from the event's
    ``usage`` field, and ``model.id`` carried forward to the span attrs.
    """
    from mergecraft.agents.claude import _run_claude_once

    recorded_stdout = serialize_stream(CLAUDE_TOOL_CALL_STREAM)
    patch_driver_subprocess(
        "mergecraft.agents.shared",
        stdout=recorded_stdout,
        stderr="",
        returncode=0,
    )

    ctx = make_agent_run_context(resolved_model="anthropic/claude-sonnet-5")
    result = _run_claude_once(
        cli="/usr/bin/claude",
        prompt="review this diff",
        ctx=ctx,
        mcp_config=str(ctx.tmpdir) + "/mcp.json",
    )
    assert result.success, f"driver failed: {result.error!r}"

    captured_streaming_sink.record()
    llm_spans = captured_streaming_sink.by_kind.get("llm.call", [])
    assert len(llm_spans) == 2, (
        f"expected 2 llm.call spans (one per message turn), got {len(llm_spans)}"
    )

    # Turn 1: input_tokens=100, output_tokens=0 (the message_start event).
    first = llm_spans[0]
    assert first.attrs.get("cost.tokens_in") == 100, (
        f"first span tokens_in should be 100, got {first.attrs.get('cost.tokens_in')!r}"
    )
    # Turn 2: input_tokens=50, output_tokens=0 from the message_start, with
    # the message_delta adding output_tokens=20 at the end. The aggregated
    # number must be >= 20 (W6 owns the aggregation policy).
    second = llm_spans[1]
    assert second.attrs.get("cost.tokens_in") == 50, (
        f"second span tokens_in should be 50, got {second.attrs.get('cost.tokens_in')!r}"
    )
    assert second.attrs.get("cost.tokens_out", 0) >= 20, (
        f"second span tokens_out should be >= 20, got {second.attrs.get('cost.tokens_out')!r}"
    )

    # Every llm.call span must carry the model identifier on the
    # canonical home — its parent ``provider.call`` span. W6 / L3 moved
    # ``model.id`` off the llm span onto the parent provider span (the
    # helper ``_open_provider_llm_pair`` is the single source of truth).
    # The llm span itself no longer re-stamps ``model.id``; we resolve
    # the parent via ``parent_span_id`` and assert the attribute is on
    # the provider span.
    provider_spans = captured_streaming_sink.by_kind.get("provider.call", [])
    provider_by_id = {s.span_id: s for s in provider_spans}
    assert llm_spans
    for llm_span in llm_spans:
        provider_span = provider_by_id.get(llm_span.parent_span_id or "")
        assert provider_span is not None, (
            f"llm.call span has no provider.call parent: {llm_span.parent_span_id!r}"
        )
        assert provider_span.attrs.get("model.id"), (
            f"provider.call span missing model.id: {provider_span.attrs!r}"
        )


# ----------------------------------------------------------------------------
# W5.6 — malformed stream event is skipped, not fatal
# ----------------------------------------------------------------------------


def test_malformed_stream_event_is_skipped_not_fatal(
    patch_driver_subprocess: Any,
    make_agent_run_context: Any,
    captured_streaming_sink: Any,
) -> None:
    """W5.6 — a truncated or unparseable line does not fail the review.

    The W6 read loop must skip any line whose ``json.loads`` raises and
    continue to the next event. The driver must still return a successful
    ``AgentResult`` whose ``output`` is the ``result`` event's text.
    """
    from mergecraft.agents.claude import _run_claude_once

    recorded_stdout = serialize_stream(MALFORMED_STREAM)
    patch_driver_subprocess(
        "mergecraft.agents.shared",
        stdout=recorded_stdout,
        stderr="",
        returncode=0,
    )

    ctx = make_agent_run_context()
    result = _run_claude_once(
        cli="/usr/bin/claude",
        prompt="review this diff",
        ctx=ctx,
        mcp_config=str(ctx.tmpdir) + "/mcp.json",
    )

    # The driver must not raise; the review must succeed despite the
    # truncated line in the middle of the stream.
    assert result.success is True, (
        f"driver failed on malformed stream: error={result.error!r} output={result.output!r}"
    )
    assert result.output is not None, f"driver returned no output: {result.error!r}"
    assert "ok" in result.output, (
        f"expected the 'result' event's text to be surfaced as output, got {result.output!r}"
    )

    # The parser must have processed both well-formed sides of the
    # truncated line. At minimum the result event's usage must reach the
    # AgentResult (cost / token accounting).
    assert result.usage is not None
    assert result.usage.input_tokens >= 10, (
        f"input_tokens should reflect the message_start event's usage, "
        f"got {result.usage.input_tokens!r}"
    )


# ----------------------------------------------------------------------------
# W5.7 — streaming result parses to the same AgentResult as before
# ----------------------------------------------------------------------------


def test_streaming_result_parsing_matches_previous_final_result(
    patch_driver_subprocess: Any,
    make_agent_run_context: Any,
) -> None:
    """A full stream and its final result event produce identical output and usage."""
    from mergecraft.agents.claude import _run_claude_once

    # Drive the streaming-shaped path.
    recorded_stdout = serialize_stream(CLAUDE_TOOL_CALL_STREAM)
    patch_driver_subprocess(
        "mergecraft.agents.shared",
        stdout=recorded_stdout,
        stderr="",
        returncode=0,
    )

    ctx = make_agent_run_context()
    streaming_result = _run_claude_once(
        cli="/usr/bin/claude",
        prompt="review this diff",
        ctx=ctx,
        mcp_config=str(ctx.tmpdir) + "/mcp.json",
    )

    # A one-event stream is valid and uses the same streaming decoder.
    single_result_event = json.dumps(CLAUDE_TOOL_CALL_STREAM[-1])

    def _patch_driver_subprocess_for_blob(
        single_result_event: str,
        patch_driver_subprocess: Any,
    ) -> Any:
        return patch_driver_subprocess(
            "mergecraft.agents.shared",
            stdout=single_result_event,
            stderr="",
            returncode=0,
        )

    _patch_driver_subprocess_for_blob(single_result_event, patch_driver_subprocess)
    single_result = _run_claude_once(
        cli="/usr/bin/claude",
        prompt="review this diff",
        ctx=ctx,
        mcp_config=str(ctx.tmpdir) + "/mcp.json",
    )

    # Both paths must succeed.
    assert streaming_result.success is True
    assert single_result.success is True

    # Output must match on the contract surface.
    assert streaming_result.output is not None
    assert single_result.output is not None
    assert streaming_result.output == single_result.output, (
        f"output mismatch: streaming={streaming_result.output!r} single-event={single_result.output!r}"
    )

    # Token / cost accounting must match.
    assert streaming_result.usage is not None
    assert single_result.usage is not None
    assert streaming_result.usage.input_tokens == single_result.usage.input_tokens, (
        f"input_tokens mismatch: streaming={streaming_result.usage.input_tokens} "
        f"single-event={single_result.usage.input_tokens}"
    )
    assert streaming_result.usage.output_tokens == single_result.usage.output_tokens, (
        f"output_tokens mismatch: streaming={streaming_result.usage.output_tokens} "
        f"single-event={single_result.usage.output_tokens}"
    )
    assert streaming_result.usage.cost_usd == single_result.usage.cost_usd, (
        f"cost_usd mismatch: streaming={streaming_result.usage.cost_usd} "
        f"single-event={single_result.usage.cost_usd}"
    )


# ----------------------------------------------------------------------------
# The recorded Claude Code stream
# ----------------------------------------------------------------------------
#
# ``CLAUDE_TOOL_CALL_STREAM`` above is written in Anthropic's streaming-API
# event vocabulary (``message_start``, ``content_block_*``, a top-level
# ``tool_result``). ``claude --print --output-format stream-json`` does not
# send those events without ``--include-partial-messages``: the recorded
# ``claude-code/ok`` run is a ``system`` init, ``assistant`` message snapshots
# (each with its ``usage``), ``user`` messages carrying ``tool_result`` blocks
# when a tool ran, and a ``result``. The spans must come from those events.


def _claude_tool_stream_lines() -> list[str]:
    """A Claude Code run that reads one file: the recorded ``ok`` run."""
    from tests.support.recorded import recorded_stream

    return recorded_stream("claude-code", "ok")


def _drive_claude_lines(
    lines: list[str],
    patch_driver_subprocess: Any,
    make_agent_run_context: Any,
) -> Any:
    from mergecraft.agents.claude import _run_claude_once

    patch_driver_subprocess(
        "mergecraft.agents.shared",
        stdout="".join(line + "\n" for line in lines),
        stderr="",
        returncode=0,
    )
    ctx = make_agent_run_context(resolved_model="anthropic/placeholder-model")
    return _run_claude_once(
        cli="/usr/bin/claude",
        prompt="review this diff",
        ctx=ctx,
        mcp_config=str(ctx.tmpdir) + "/mcp.json",
    )


def _assistant_message_ids(events: list[dict[str, Any]]) -> list[str]:
    ids: list[str] = []
    for event in events:
        if event.get("type") == "assistant":
            message_id = str(event["message"]["id"])
            if message_id not in ids:
                ids.append(message_id)
    return ids


def _tool_uses(events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    uses: dict[str, dict[str, Any]] = {}
    for event in events:
        if event.get("type") != "assistant":
            continue
        for block in event["message"]["content"]:
            if block.get("type") == "tool_use":
                uses.setdefault(str(block["id"]), block)
    return uses


def _llm_spans_under_providers(captured_streaming_sink: Any) -> list[Any]:
    llm_spans = captured_streaming_sink.by_kind.get("llm.call", [])
    provider_ids = {s.span_id for s in captured_streaming_sink.by_kind.get("provider.call", [])}
    orphans = [span for span in llm_spans if span.parent_span_id not in provider_ids]
    assert orphans == [], "llm.call span has no provider.call parent"
    return llm_spans


def test_recorded_claude_stream_produces_an_llm_call_span(
    patch_driver_subprocess: Any,
    make_agent_run_context: Any,
    captured_streaming_sink: Any,
) -> None:
    """A real Claude Code run produces one ``llm.call`` under ``provider.call`` per message."""
    from tests.support.recorded import recorded_stream

    lines = recorded_stream("claude-code", "ok")
    events = [json.loads(line) for line in lines]
    types = {event.get("type") for event in events}
    assert {"system", "assistant", "result"} <= types <= {"system", "assistant", "user", "result"}

    result = _drive_claude_lines(lines, patch_driver_subprocess, make_agent_run_context)
    assert result.success, f"driver failed: {result.error!r}"

    captured_streaming_sink.record()
    message_ids = _assistant_message_ids(events)
    assert message_ids
    assert len(_llm_spans_under_providers(captured_streaming_sink)) == len(message_ids)
    assert len(captured_streaming_sink.by_kind.get("provider.call", [])) == len(message_ids)


@pytest.mark.usefixtures("trusted_review_context")
def test_claude_tool_run_produces_one_tool_span_per_call_and_one_llm_span_per_message(
    patch_driver_subprocess: Any,
    make_agent_run_context: Any,
    captured_streaming_sink: Any,
) -> None:
    """``tool_use`` in an ``assistant`` snapshot opens ``tool.call``; its ``tool_result`` closes it.

    One API message arrives as several snapshots with the same ``message.id``:
    it is one ``llm.call`` span, and its tokens are the message's, not the
    sum of its snapshots. The run's usage is the ``result`` event's.
    """
    lines = _claude_tool_stream_lines()
    events = [json.loads(line) for line in lines]
    uses = _tool_uses(events)
    assert any(block["name"] == "Read" for block in uses.values()), "the run must read a file"

    result = _drive_claude_lines(lines, patch_driver_subprocess, make_agent_run_context)
    assert result.success, f"driver failed: {result.error!r}"

    captured_streaming_sink.record()
    tool_spans = captured_streaming_sink.by_kind.get("tool.call", [])
    assert sorted(span.attrs.get("tool.id") for span in tool_spans) == sorted(uses)
    seen = {
        span.attrs["tool.id"]: (
            span.attrs.get("tool.name"),
            span.attrs.get("gen_ai.tool.call.id"),
            span.attrs.get("gen_ai.operation.name"),
            "gen_ai.tool.input" in span.attrs,
            # Only the matching tool_result stamps the output and closes the span.
            "gen_ai.tool.output" in span.attrs,
            span.status,
            span.ts_end_ns >= span.ts_start_ns,
        )
        for span in tool_spans
    }
    assert seen == {
        tool_id: (block["name"], tool_id, "execute_tool", True, True, "ok", True)
        for tool_id, block in uses.items()
    }

    message_ids = _assistant_message_ids(events)
    llm_spans = _llm_spans_under_providers(captured_streaming_sink)
    assert len(llm_spans) == len(message_ids)
    first_usage = next(e for e in events if e.get("type") == "assistant")["message"]["usage"]
    assert llm_spans[0].attrs.get("cost.tokens_in") == first_usage["input_tokens"]
    assert llm_spans[0].attrs.get("cost.tokens_out") == first_usage["output_tokens"]

    final = next(e for e in events if e.get("type") == "result")["usage"]
    assert result.usage is not None
    assert result.usage.input_tokens == (
        final["input_tokens"]
        + final["cache_read_input_tokens"]
        + final["cache_creation_input_tokens"]
    )
    assert result.usage.output_tokens == final["output_tokens"]


def test_claude_failed_tool_result_marks_the_tool_span_failed(
    patch_driver_subprocess: Any,
    make_agent_run_context: Any,
    captured_streaming_sink: Any,
) -> None:
    """A ``tool_result`` block with ``is_error`` closes its span as failed, like the other drivers."""
    lines = [json.dumps(event) for event in claude_code_tool_stream(is_error=True)]

    result = _drive_claude_lines(lines, patch_driver_subprocess, make_agent_run_context)
    assert result.success, "a failed tool is not a failed review"

    captured_streaming_sink.record()
    (span,) = captured_streaming_sink.by_kind.get("tool.call", [])
    assert span.status == "error"
    assert span.attrs.get("tool.exit_code") == "error"


@pytest.mark.usefixtures("trusted_review_context")
def test_claude_stream_carrying_both_forms_of_a_message_counts_it_once(
    patch_driver_subprocess: Any,
    make_agent_run_context: Any,
    captured_streaming_sink: Any,
) -> None:
    """``--include-partial-messages`` sends each message twice: wrapped events and snapshots.

    Each message is still one ``llm.call`` span, each tool call one
    ``tool.call`` span, and a message's tokens are counted once.
    """
    stream = claude_code_partial_messages_stream()

    result = _drive_claude_lines(
        [json.dumps(event) for event in stream], patch_driver_subprocess, make_agent_run_context
    )
    assert result.success, f"driver failed: {result.error!r}"

    captured_streaming_sink.record()
    llm_spans = _llm_spans_under_providers(captured_streaming_sink)
    assert len(llm_spans) == 2
    (tool_span,) = captured_streaming_sink.by_kind.get("tool.call", [])
    assert tool_span.attrs.get("tool.name") == "Read"
    assert "gen_ai.tool.output" in tool_span.attrs
    usage = next(e for e in stream if e.get("type") == "assistant")["message"]["usage"]
    tokens = [
        (span.attrs.get("cost.tokens_in"), span.attrs.get("cost.tokens_out")) for span in llm_spans
    ]
    assert tokens == [(usage["input_tokens"], usage["output_tokens"])] * 2


def test_claude_sub_agent_spans_sit_under_the_task_that_started_them(
    patch_driver_subprocess: Any,
    make_agent_run_context: Any,
    captured_streaming_sink: Any,
) -> None:
    """A sub-agent's messages parent on its ``Task`` call; sibling calls are siblings.

    Two ``Task`` calls of one message run interleaved sub-agents. Each
    ``tool.call`` sits under the ``llm.call`` of the message that made it, and
    each sub-agent ``provider.call`` under the ``tool.call`` its
    ``parent_tool_use_id`` names.
    """
    stream = claude_code_parallel_subagent_stream()

    result = _drive_claude_lines(
        [json.dumps(event) for event in stream], patch_driver_subprocess, make_agent_run_context
    )
    assert result.success, f"driver failed: {result.error!r}"

    captured_streaming_sink.record()
    providers = {s.span_id: s for s in captured_streaming_sink.by_kind.get("provider.call", [])}
    llm_by_tokens = {
        s.attrs.get("cost.tokens_in"): s
        for s in captured_streaming_sink.by_kind.get("llm.call", [])
    }
    tools = {
        s.attrs.get("tool.id"): s for s in captured_streaming_sink.by_kind.get("tool.call", [])
    }
    assert sorted(llm_by_tokens) == [11, 12, 13, 14, 15]
    assert sorted(tools) == ["read-1", "task-1", "task-2"]

    def provider_parent(tokens: int) -> str | None:
        return providers[llm_by_tokens[tokens].parent_span_id].parent_span_id

    assert tools["task-1"].parent_span_id == llm_by_tokens[11].span_id
    assert tools["task-2"].parent_span_id == llm_by_tokens[11].span_id
    assert provider_parent(12) == tools["task-1"].span_id
    assert provider_parent(14) == tools["task-1"].span_id
    assert provider_parent(13) == tools["task-2"].span_id
    assert tools["read-1"].parent_span_id == llm_by_tokens[12].span_id
    assert provider_parent(15) == provider_parent(11)


@pytest.mark.parametrize("envelope_parent", [False, True], ids=["cli-envelope", "named-envelope"])
def test_claude_partial_message_sub_agent_sits_under_its_task(
    patch_driver_subprocess: Any,
    make_agent_run_context: Any,
    captured_streaming_sink: Any,
    envelope_parent: bool,
) -> None:
    """A sub-agent message opened by a ``stream_event`` still nests under its ``Task``.

    The pinned CLI's envelope says ``parent_tool_use_id: null``; the later
    snapshot names the ``Task``, and the open pair is parented on it then.
    An envelope that names the ``Task`` itself is forwarded.
    """
    stream = claude_code_partial_subagent_stream(envelope_parent=envelope_parent)

    result = _drive_claude_lines(
        [json.dumps(event) for event in stream], patch_driver_subprocess, make_agent_run_context
    )
    assert result.success, f"driver failed: {result.error!r}"

    captured_streaming_sink.record()
    providers = {s.span_id: s for s in captured_streaming_sink.by_kind.get("provider.call", [])}
    llm_by_tokens = {
        s.attrs.get("cost.tokens_in"): s
        for s in captured_streaming_sink.by_kind.get("llm.call", [])
    }
    (task,) = captured_streaming_sink.by_kind.get("tool.call", [])
    assert sorted(llm_by_tokens) == [21, 22, 23]
    sub_provider = providers[llm_by_tokens[22].parent_span_id]
    main_provider = providers[llm_by_tokens[21].parent_span_id]
    assert sub_provider.parent_span_id == task.span_id
    assert (
        providers[llm_by_tokens[23].parent_span_id].parent_span_id == main_provider.parent_span_id
    )


@pytest.mark.parametrize(
    "build",
    [claude_code_tool_stream, claude_code_partial_messages_stream],
    ids=["snapshots", "both"],
)
def test_claude_running_usage_counts_each_message_once_without_a_result(build: Any) -> None:
    """A stream cut before its ``result`` still sums each message once, whatever its form."""
    from mergecraft.agents._stream_consumer import StreamSpanAccumulator
    from mergecraft.agents.claude import _claude_stream_event_handler

    stream = [event for event in build() if event.get("type") != "result"]
    handler, close_all = _claude_stream_event_handler(
        tracer=None, parent_span_id=None, model_id="placeholder-model"
    )
    accumulator = StreamSpanAccumulator(agent_name="claude")
    for event in stream:
        handler(accumulator, event)
    close_all()

    usage = next(e for e in stream if e.get("type") == "assistant")["message"]["usage"]
    messages = len(_assistant_message_ids(stream))
    assert (accumulator.tokens_in, accumulator.tokens_out, accumulator.cache_write) == (
        messages * usage["input_tokens"],
        messages * usage["output_tokens"],
        messages * usage["cache_creation_input_tokens"],
    )


# ----------------------------------------------------------------------------
# Smoke — the recorded-stream fixtures themselves round-trip
# ----------------------------------------------------------------------------
#
# This is not a W5 deliverable but a sanity test that the fixtures stay
# valid JSONL. If a future change to the fixture breaks the JSONL shape,
# parsing fails before the assertions even run and the xfail outcome is
# misleading. Pinning the parsing here keeps the diagnostic surface clean.

parse_final_result_check = pytest.mark.parametrize(
    ("stream", "expected_result"),
    [
        (CLAUDE_TOOL_CALL_STREAM, "Review complete: 1 issue found"),
        (CODEX_TOOL_CALL_STREAM, None),  # codex shape carries no top-level result text
    ],
)


@parse_final_result_check
def test_recorded_stream_fixtures_round_trip_through_jsonl(
    stream: list[dict[str, Any]],
    expected_result: str | None,
) -> None:
    """Sanity — the recorded-stream fixtures serialize to parseable JSONL.

    Pins the fixture shape so that ``json.loads(line)`` on every line
    succeeds. The Claude fixture ends with a ``result`` event whose
    ``result`` field is the agent's text; the codex fixture ends with a
    ``turn.completed`` and no top-level result text.
    """
    lines = list(stream_lines(stream))
    assert lines, "fixture is empty"
    for line in lines:
        parsed = json.loads(line)  # raises on malformed
        assert isinstance(parsed, dict), f"line not a JSON object: {line!r}"

    # The Claude fixture's last line is the result event with the expected
    # text; the codex fixture's last line is a turn.completed event.
    final_event = json.loads(lines[-1])
    expected_type = "turn.completed" if expected_result is None else "result"
    assert final_event.get("type") == expected_type
    assert final_event.get("result") == expected_result


def stream_lines(stream: Sequence[dict[str, Any] | str]) -> Any:
    """Local indirection so the parametrize table reads cleanly."""
    from tests.tracing.streaming.conftest import stream_lines as _impl

    return list(_impl(stream))


__all__ = [
    "test_claude_failed_tool_result_marks_the_tool_span_failed",
    "test_claude_running_usage_counts_each_message_once_without_a_result",
    "test_claude_stream_carrying_both_forms_of_a_message_counts_it_once",
    "test_claude_tool_run_produces_one_tool_span_per_call_and_one_llm_span_per_message",
    "test_malformed_stream_event_is_skipped_not_fatal",
    "test_recorded_claude_stream_produces_an_llm_call_span",
    "test_recorded_stream_fixtures_round_trip_through_jsonl",
    "test_streaming_events_produce_llm_call_spans",
    "test_streaming_events_produce_tool_call_spans",
    "test_streaming_result_parsing_matches_previous_final_result",
]
