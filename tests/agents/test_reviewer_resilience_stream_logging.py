"""Plan 13 W1.5 — logging and stream rendering RED contracts (W6/W7)."""

from __future__ import annotations

import io
import json
import sys
import threading
from collections.abc import Iterator
from typing import Any, cast

import pytest

from mergecraft.agents._stream_consumer import StreamSpanAccumulator, consume_stream
from mergecraft.utils.log import configure_logging


def _handler_ids() -> frozenset[int]:
    """Return the process-global Loguru handler identities owned by the suite."""
    from loguru import logger

    return frozenset(cast("Any", logger)._core.handlers)


@pytest.fixture(autouse=True)
def _logging_tests_restore_process_handlers() -> Iterator[None]:
    """Keep this module's logger exercises from leaking into later tests."""
    from loguru import logger

    before = _handler_ids()
    yield
    logger.complete()
    assert _handler_ids() == before


@pytest.mark.parametrize("configured", [False, True])
def test_loguru_sinks_use_enqueue_true(
    monkeypatch: pytest.MonkeyPatch,
    configured: bool,
) -> None:
    from loguru import logger as loguru_logger

    from mergecraft.utils import log as log_mod

    added: list[dict[str, Any]] = []
    original_handler_id = log_mod._STDERR_HANDLER_ID

    def _recording_add(*args: Any, **kwargs: Any) -> int:
        added.append(kwargs)
        return original_handler_id if original_handler_id is not None else 0

    monkeypatch.setattr(log_mod, "_remove_stderr_handler", lambda: None)
    monkeypatch.setattr(log_mod, "_STDERR_HANDLER_ID", original_handler_id)
    monkeypatch.setattr(log_mod, "_CONFIGURED", configured)
    monkeypatch.setattr(loguru_logger, "configure", lambda **_kwargs: None)
    monkeypatch.setattr(loguru_logger, "remove", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(loguru_logger, "add", _recording_add)
    configure_logging(force=True)
    assert added, "expected at least one sink registration"
    assert all(entry.get("enqueue") is True for entry in added)


def test_log_queue_drain_registered_on_atexit() -> None:
    from mergecraft.utils import git_setup
    from mergecraft.utils import log as log_mod

    assert hasattr(log_mod, "drain_loguru_queue")
    assert hasattr(git_setup, "_register_log_drain")


def test_concurrent_logger_and_stream_writes_do_not_interleave() -> None:
    from loguru import logger

    buffer = io.StringIO()
    sink_id = logger.add(buffer, format="{message}", enqueue=True)

    stop = threading.Event()

    def _logger_thread() -> None:
        for i in range(2000):
            logger.info("LOG-LINE-{:04d}-END", i)
        stop.set()

    def _stream_thread() -> None:
        acc = StreamSpanAccumulator(agent_name="codex")
        lines = (
            json.dumps({"type": "item.completed", "item": {"id": f"s{i}"}}) for i in range(2000)
        )
        consume_stream(
            raw_stream=lines,
            accumulator=acc,
            handler=lambda _acc, event: logger.info("{}", json.dumps(event)),
        )
        stop.set()

    try:
        t1 = threading.Thread(target=_logger_thread)
        t2 = threading.Thread(target=_stream_thread)
        t1.start()
        t2.start()
        t1.join(timeout=30)
        t2.join(timeout=30)
        assert not t1.is_alive()
        assert not t2.is_alive()

        logger.complete()
        output = buffer.getvalue().splitlines()
        log_lines = [line for line in output if line.startswith("LOG-LINE-")]
        assert len(log_lines) == 2000
        assert all(line.endswith("-END") for line in log_lines)
        parsed_events = [json.loads(line) for line in output if line.startswith("{")]
        assert [event["item"]["id"] for event in parsed_events] == [f"s{i}" for i in range(2000)]
        assert len(output) == len(log_lines) + len(parsed_events)
    finally:
        logger.complete()
        logger.remove(sink_id)


def test_consume_stream_marks_activity_per_event(monkeypatch: pytest.MonkeyPatch) -> None:
    marks: list[str] = []
    monkeypatch.setattr(
        "mergecraft.utils.activity.mark_activity",
        lambda: marks.append("tick"),
    )

    events = [
        json.dumps({"type": "item.completed", "item": {"id": "a"}}),
        json.dumps({"type": "turn.completed"}),
    ]
    consume_stream(
        raw_stream=events,
        accumulator=StreamSpanAccumulator(agent_name="codex"),
        handler=lambda *_a, **_k: None,
    )
    assert len(marks) == 2


def test_consume_stream_does_not_echo_raw_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    writes: list[str] = []
    monkeypatch.setattr("sys.stdout.write", lambda s: writes.append(s))

    consume_stream(
        raw_stream=[json.dumps({"type": "item.completed", "item": {"id": "x"}})],
        accumulator=StreamSpanAccumulator(agent_name="codex"),
        handler=lambda *_a, **_k: None,
    )
    assert writes == []


@pytest.mark.parametrize(
    ("event", "needle"),
    [
        (
            {"type": "tool_call", "name": "checkout_pr", "arguments": {"pull_number": 1}},
            "checkout_pr",
        ),
        (
            {"type": "tool_result", "name": "get_pull_request", "duration_ms": 1200},
            "get_pull_request",
        ),
        (
            {
                "type": "tool_failure",
                "name": "checkout_pr",
                "error": "auth: could not read Username",
            },
            "checkout_pr",
        ),
    ],
)
def test_stream_render_emits_expected_line_shape(event: dict[str, Any], needle: str) -> None:
    from mergecraft.agents.stream_render import render_stream_event

    line = render_stream_event(event)
    assert needle in line
    assert line.endswith("\n") or "→" in line or "✓" in line or "✗" in line


def test_actions_step_debug_no_longer_dumps_raw_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D8 — the raw NDJSON dump is dropped, not demoted, now the packet survives.

    Plan 12's W7 (``f34b2ef4``) uploads the evidence packet as a workflow
    artifact on every review rung, so the trajectory record — tool identity,
    outcome, paths, failure class — is the forensic surface. The interleaved
    raw dump is not reinstated, even under ``ACTIONS_STEP_DEBUG``.
    """
    from loguru import logger

    monkeypatch.setenv("ACTIONS_STEP_DEBUG", "true")
    raw = json.dumps({"type": "item.completed", "item": {"id": "debug"}})
    sink_id = logger.add(sys.stderr, level="DEBUG", enqueue=True)
    try:
        consume_stream(
            raw_stream=[raw],
            accumulator=StreamSpanAccumulator(agent_name="codex"),
            handler=lambda *_a, **_k: None,
        )
        logger.complete()
    finally:
        logger.remove(sink_id)
    captured = capsys.readouterr()
    assert raw not in captured.out
    assert raw not in captured.err


@pytest.mark.asyncio
async def test_mcp_execute_emits_single_error_log_line() -> None:
    from loguru import logger

    from mergecraft.mcp.shared import execute

    captured: list[str] = []
    sink_id = logger.add(lambda message: captured.append(message.record["message"]), level="INFO")

    async def _boom(_params: dict[str, object]) -> None:
        msg = "simulated tool failure"
        raise RuntimeError(msg)

    try:
        handler = execute(_boom, "demo_tool")
        result = await handler({})
        assert result.is_error is True
        assert sum("simulated tool failure" in line for line in captured) == 1
    finally:
        logger.remove(sink_id)
