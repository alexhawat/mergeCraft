"""Shared fixtures for the W5 stream-json migration RED suite.

What this conftest pins:

- **Recorded stream fixtures.** Three realistic NDJSON sessions — a Claude
  ``stream-json`` session with two message turns and one tool call, a codex
  ``exec --json`` session with the same shape, and a malformed-stream session
  that drops a corrupted line in the middle. These are byte-for-byte the
  fixtures W6 will assert against; changing them moves the contract.
- **Driver subprocess monkeypatch.** A helper that swaps ``subprocess.run``
  (current driver shape) and ``subprocess.Popen`` (the W6 likely shape) for
  fakes that deliver the recorded stream. The test marks the assertion
  ``xfail`` until W6 wires the streaming read loop.
- **MemorySink + Tracer capture.** A fixture that resolves ``RepoSettings``
  to a live ``MemorySink`` via ``sink_factory`` and exposes a ``CapturedSink``
  for assertions. The W6 impl must route the per-event spans into this sink
  via the standard tracer pathway (``get_tracer_from_settings``).

The conftest is intentionally additive — it does **not** shadow the parent
``tests/tracing/conftest.py`` or ``tests/tracing/instrumentation/conftest.py``.
"""

from __future__ import annotations

import copy
import importlib
import io
import json
import subprocess
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

import pytest

# ----------------------------------------------------------------------------
# Recorded stream fixtures
# ----------------------------------------------------------------------------
#
# Each fixture is a list of dicts the test serializes via ``json.dumps`` +
# newline. They are hand-written, not recorded. The Claude one uses the
# streaming-API vocabulary (``message_start``, ``content_block_*``, a top-level
# ``tool_result``) the handler matches on; the recorded ``claude-code`` runs
# show that ``claude --output-format stream-json`` sends none of it (only
# ``system``, ``assistant`` and ``result`` at the top level), see
# ``test_recorded_claude_stream_produces_an_llm_call_span``. The codex one is
# the shape the handler assumes for ``codex exec --json``; no codex run is
# recorded yet.

# A realistic two-turn Claude stream-json session. Turn 1 reads a file
# (one tool_use + tool_result); turn 2 produces the final assistant text
# and a ``result`` event carrying ``usage`` and ``total_cost_usd``.
CLAUDE_TOOL_CALL_STREAM: list[dict[str, Any]] = [
    {
        "type": "message_start",
        "message": {
            "id": "msg_1",
            "role": "assistant",
            "usage": {"input_tokens": 100, "output_tokens": 0},
        },
    },
    {
        "type": "content_block_start",
        "index": 0,
        "content_block": {"type": "text", "text": ""},
    },
    {
        "type": "content_block_delta",
        "index": 0,
        "delta": {"type": "text_delta", "text": "Reading the diff..."},
    },
    {"type": "content_block_stop", "index": 0},
    {
        "type": "content_block_start",
        "index": 1,
        "content_block": {
            "type": "tool_use",
            "id": "tu_read_1",
            "name": "Read",
            "input": {"file_path": "src/foo.py"},
        },
    },
    {
        "type": "content_block_delta",
        "index": 1,
        "delta": {"type": "input_json_delta", "partial_json": ""},
    },
    {"type": "content_block_stop", "index": 1},
    {"type": "message_delta", "delta": {"stop_reason": "tool_use"}},
    {"type": "message_stop"},
    {
        "type": "tool_result",
        "tool_use_id": "tu_read_1",
        "content": "x = 1\n",
    },
    {
        "type": "message_start",
        "message": {
            "id": "msg_2",
            "role": "assistant",
            "usage": {"input_tokens": 50, "output_tokens": 0},
        },
    },
    {
        "type": "content_block_start",
        "index": 0,
        "content_block": {"type": "text", "text": ""},
    },
    {
        "type": "content_block_delta",
        "index": 0,
        "delta": {"type": "text_delta", "text": "Review complete."},
    },
    {"type": "content_block_stop", "index": 0},
    {
        "type": "message_delta",
        "delta": {"stop_reason": "end_turn", "usage": {"output_tokens": 20}},
    },
    {"type": "message_stop"},
    {
        "type": "result",
        "result": "Review complete: 1 issue found",
        "usage": {"input_tokens": 150, "output_tokens": 20},
        "total_cost_usd": 0.001,
    },
]


# A simpler codex ``exec --json`` session — one turn, one tool call, one
# result event. Mirrors what ``codex.py`` parses today via
# ``_parse_codex_stdout`` but in the streaming-incremental form W6 will
# consume.
CODEX_TOOL_CALL_STREAM: list[dict[str, Any]] = [
    {
        "type": "thread.started",
        "thread_id": "thread_1",
    },
    {
        "type": "item.started",
        "item": {"type": "tool_call", "id": "tc_1", "name": "Read"},
    },
    {
        "type": "item.completed",
        "item": {
            "type": "tool_call",
            "id": "tc_1",
            "name": "Read",
            "input": {"file_path": "src/foo.py"},
        },
    },
    {
        "type": "item.completed",
        "item": {
            "type": "tool_result",
            "tool_use_id": "tc_1",
            "content": "x = 1\n",
        },
    },
    {
        "type": "message.completed",
        "message": {"role": "assistant", "content": "Reviewed."},
    },
    {
        "type": "turn.completed",
        "usage": {"input_tokens": 80, "output_tokens": 30},
        "total_cost_usd": 0.0005,
    },
]


# A session where one line is intentionally malformed (truncated JSON). The
# parser must skip the bad line and continue to the next event — same pattern
# as ``read_jsonl_events`` in ``tracing/sinks.py``.
MALFORMED_STREAM: list[dict[str, Any] | str] = [
    {"type": "message_start", "message": {"id": "msg_1", "usage": {"input_tokens": 10}}},
    '{"type": "message_start", "message": {"id": "msg_2", "us',  # truncated
    {"type": "content_block_start", "index": 0, "content_block": {"type": "text"}},
    {"type": "content_block_stop", "index": 0},
    {"type": "message_stop"},
    {"type": "result", "result": "ok", "usage": {"input_tokens": 10, "output_tokens": 0}},
]


# ----------------------------------------------------------------------------
# Claude Code stream-json shapes derived from the recorded run
# ----------------------------------------------------------------------------
#
# The recorded ``claude-code/ok`` run reads one file. Tests that need another
# shape (a failed tool, a read outside the checkout, sub-agents, both event
# forms) use the builders below: they take the recorded envelopes (``system``
# init, the ``assistant`` answer snapshot, the ``result``) and replace only the
# content blocks, so the envelope is never invented. A test of the plain tool
# run replays ``recorded_stream("claude-code", "ok")`` itself.

CLAUDE_CODE_TOOL_ID = "toolu-placeholder-read-1"
CLAUDE_CODE_TOOL_MESSAGE_ID = "msg-placeholder-tool-turn"
#: The sanitiser rewrites the capture's working directory to ``<WORKDIR>`` and
#: keeps the rest of the path; a recorded Read of the note file names this path.
CLAUDE_CODE_READ_PATH = "<WORKDIR>/capture-note.txt"


def _recorded_claude_code_events() -> dict[str, dict[str, Any]]:
    from tests.support.recorded import recorded_stream

    events: dict[str, dict[str, Any]] = {}
    for line in recorded_stream("claude-code", "ok"):
        event = json.loads(line)
        kind = str(event.get("type"))
        if kind == "assistant" and _calls_a_tool(event):
            # The builders below supply their own tool turns; the envelope they
            # reuse is the recorded answer snapshot, which calls no tool.
            continue
        events.setdefault(kind, event)
    return events


def _calls_a_tool(event: dict[str, Any]) -> bool:
    blocks = event.get("message", {}).get("content")
    return isinstance(blocks, list) and any(
        isinstance(block, dict) and block.get("type") == "tool_use" for block in blocks
    )


def claude_code_assistant(
    blocks: list[dict[str, Any]],
    *,
    message_id: str,
    parent_tool_use_id: str | None = None,
) -> dict[str, Any]:
    """The recorded ``assistant`` snapshot with its content blocks replaced."""
    event = copy.deepcopy(_recorded_claude_code_events()["assistant"])
    event["message"]["id"] = message_id
    event["message"]["content"] = blocks
    event["parent_tool_use_id"] = parent_tool_use_id
    return event


def claude_code_tool_result(
    tool_use_id: str,
    content: str,
    *,
    is_error: bool = False,
    parent_tool_use_id: str | None = None,
) -> dict[str, Any]:
    """A ``user`` message carrying one ``tool_result`` block, in the recorded envelope."""
    envelope = _recorded_claude_code_events()["assistant"]
    return {
        "type": "user",
        "message": {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": tool_use_id,
                    "content": content,
                    "is_error": is_error,
                }
            ],
        },
        "parent_tool_use_id": parent_tool_use_id,
        "session_id": envelope["session_id"],
        "uuid": "00000000-0000-4000-8000-0000000000aa",
    }


def claude_code_read_use(tool_id: str, file_path: str) -> dict[str, Any]:
    return {"type": "tool_use", "id": tool_id, "name": "Read", "input": {"file_path": file_path}}


def claude_code_tool_stream(
    *, read_path: str = CLAUDE_CODE_READ_PATH, is_error: bool = False
) -> list[dict[str, Any]]:
    """A run that reads one file: the recorded run with a tool turn in front of its answer.

    The tool turn is one API message delivered as two ``assistant`` snapshots
    (a text block, then the ``tool_use`` block) with the same ``message.id``
    and the same ``usage``, the way Claude Code sends a multi-block message.
    """
    events = _recorded_claude_code_events()
    text = {"type": "text", "text": "Reading the note."}
    return [
        events["system"],
        claude_code_assistant([text], message_id=CLAUDE_CODE_TOOL_MESSAGE_ID),
        claude_code_assistant(
            [claude_code_read_use(CLAUDE_CODE_TOOL_ID, read_path)],
            message_id=CLAUDE_CODE_TOOL_MESSAGE_ID,
        ),
        claude_code_tool_result(
            CLAUDE_CODE_TOOL_ID,
            "File does not exist." if is_error else "     1\tmergeCraft capture note\n",
            is_error=is_error,
        ),
        events["assistant"],
        events["result"],
    ]


def claude_code_parallel_subagent_stream() -> list[dict[str, Any]]:
    """One message starts two ``Task`` calls whose sub-agents run interleaved.

    Each message's ``usage.input_tokens`` is distinct (11 main, 12 and 14 the
    first sub-agent, 13 the second, 15 the answer) so a test can tell the
    ``llm.call`` spans apart. The sub-agent of ``task-1`` reads a file.
    """
    events = _recorded_claude_code_events()

    def message(
        blocks: list[dict[str, Any]], message_id: str, tokens: int, parent: str | None = None
    ) -> dict[str, Any]:
        event = claude_code_assistant(blocks, message_id=message_id, parent_tool_use_id=parent)
        event["message"]["usage"] = {**event["message"]["usage"], "input_tokens": tokens}
        return event

    def task(tool_id: str, description: str) -> dict[str, Any]:
        return {
            "type": "tool_use",
            "id": tool_id,
            "name": "Task",
            "input": {"description": description, "prompt": description},
        }

    return [
        events["system"],
        message([task("task-1", "first"), task("task-2", "second")], "msg-main-1", 11),
        message([claude_code_read_use("read-1", CLAUDE_CODE_READ_PATH)], "msg-sub-1", 12, "task-1"),
        message([{"type": "text", "text": "second done"}], "msg-sub-2", 13, "task-2"),
        claude_code_tool_result("read-1", "     1\tnote\n", parent_tool_use_id="task-1"),
        message([{"type": "text", "text": "first done"}], "msg-sub-1b", 14, "task-1"),
        claude_code_tool_result("task-1", "first done"),
        claude_code_tool_result("task-2", "second done"),
        message([{"type": "text", "text": "OK"}], "msg-main-2", 15),
        events["result"],
    ]


def claude_code_partial_messages_stream() -> list[dict[str, Any]]:
    """The tool run as ``--include-partial-messages`` sends it: both forms of each message.

    Each streaming-API event is wrapped in a ``stream_event`` envelope (as the
    pinned CLI's bundle builds it: ``event``, ``session_id``,
    ``parent_tool_use_id``, ``uuid``), and the full ``assistant`` snapshots
    still follow. The ``content_block_start`` of a ``tool_use`` carries an empty
    ``input``, as the streaming API sends it; the input arrives in deltas and in
    the snapshot.
    """
    events = _recorded_claude_code_events()
    session_id = events["assistant"]["session_id"]
    usage = events["assistant"]["message"]["usage"]

    def wrap(inner: dict[str, Any]) -> dict[str, Any]:
        return {
            "type": "stream_event",
            "event": inner,
            "session_id": session_id,
            "parent_tool_use_id": None,
            "uuid": "00000000-0000-4000-8000-0000000000bb",
        }

    tool_turn = claude_code_tool_stream()
    answer_id = str(events["assistant"]["message"]["id"])
    tool_block_start = {"type": "tool_use", "id": CLAUDE_CODE_TOOL_ID, "name": "Read", "input": {}}
    return [
        events["system"],
        wrap(
            {
                "type": "message_start",
                "message": {"id": CLAUDE_CODE_TOOL_MESSAGE_ID, "role": "assistant", "usage": usage},
            }
        ),
        wrap({"type": "content_block_start", "index": 0, "content_block": tool_block_start}),
        wrap(
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {
                    "type": "input_json_delta",
                    "partial_json": json.dumps({"file_path": CLAUDE_CODE_READ_PATH}),
                },
            }
        ),
        wrap({"type": "content_block_stop", "index": 0}),
        tool_turn[2],
        wrap(
            {
                "type": "message_delta",
                "delta": {"stop_reason": "tool_use"},
                "usage": {"output_tokens": usage["output_tokens"]},
            }
        ),
        wrap({"type": "message_stop"}),
        tool_turn[3],
        wrap(
            {
                "type": "message_start",
                "message": {"id": answer_id, "role": "assistant", "usage": usage},
            }
        ),
        events["assistant"],
        wrap({"type": "message_stop"}),
        events["result"],
    ]


def claude_code_partial_subagent_stream(*, envelope_parent: bool = False) -> list[dict[str, Any]]:
    """A ``Task`` whose sub-agent message also arrives as ``stream_event`` events.

    The pinned CLI writes ``parent_tool_use_id: null`` on every ``stream_event``
    envelope; only the sub-agent's ``assistant`` snapshot names its ``Task``.
    ``envelope_parent`` moves the id to the envelope alone (the snapshot then
    names none), so the forwarding of the envelope's id is tested on its own. Usage ``input_tokens`` is 21 for the
    main message, 22 for the sub-agent's, 23 for the answer.
    """
    events = _recorded_claude_code_events()
    session_id = events["assistant"]["session_id"]
    usage = events["assistant"]["message"]["usage"]

    def message(
        blocks: list[dict[str, Any]], message_id: str, tokens: int, parent: str | None = None
    ) -> dict[str, Any]:
        event = claude_code_assistant(blocks, message_id=message_id, parent_tool_use_id=parent)
        event["message"]["usage"] = {**usage, "input_tokens": tokens}
        return event

    def wrap(inner: dict[str, Any]) -> dict[str, Any]:
        return {
            "type": "stream_event",
            "event": inner,
            "session_id": session_id,
            "parent_tool_use_id": "task-1" if envelope_parent else None,
            "uuid": "00000000-0000-4000-8000-0000000000cc",
        }

    task = {"type": "tool_use", "id": "task-1", "name": "Task", "input": {"prompt": "first"}}
    return [
        events["system"],
        message([task], "msg-main-1", 21),
        wrap(
            {
                "type": "message_start",
                "message": {
                    "id": "msg-sub-1",
                    "role": "assistant",
                    "usage": {**usage, "input_tokens": 22},
                },
            }
        ),
        message(
            [{"type": "text", "text": "first done"}],
            "msg-sub-1",
            22,
            None if envelope_parent else "task-1",
        ),
        wrap({"type": "message_stop"}),
        claude_code_tool_result("task-1", "first done"),
        message([{"type": "text", "text": "OK"}], "msg-main-2", 23),
        events["result"],
    ]


def serialize_stream(stream: Sequence[dict[str, Any] | str]) -> str:
    """Render a recorded stream as a newline-delimited JSON string."""
    out: list[str] = []
    for item in stream:
        if isinstance(item, str):
            out.append(item)
        else:
            out.append(json.dumps(item))
    return "\n".join(out) + "\n"


def stream_lines(stream: Sequence[dict[str, Any] | str]) -> Iterator[str]:
    """Yield one line per stream entry, mirroring ``stdout`` byte-for-byte."""
    for item in stream:
        if isinstance(item, str):
            yield item
        else:
            yield json.dumps(item)


# ----------------------------------------------------------------------------
# Drive harness support
# ----------------------------------------------------------------------------


@dataclass(slots=True)
class CapturedSink:
    """Wrap a ``MemorySink`` and surface the events by ``kind``."""

    memory: Any = None
    events: list[Any] = field(default_factory=list)
    by_kind: dict[str, list[Any]] = field(default_factory=dict)

    def record(self) -> None:
        """Refresh the caches from the underlying ``MemorySink``."""
        self.events = list(self.memory.events)
        self.by_kind = {}
        for event in self.events:
            kind = getattr(event, "kind", None)
            if not isinstance(kind, str):
                continue
            self.by_kind.setdefault(kind, []).append(event)

    @property
    def kinds(self) -> list[str]:
        kinds: list[str] = []
        for event in self.events:
            kind = getattr(event, "kind", None)
            if isinstance(kind, str):
                kinds.append(kind)
        return kinds


def _build_memory_tracing_settings() -> Any:
    """Build ``RepoSettings`` carrying a single ``memory`` tracing sink."""
    from mergecraft.config import RepoSettings

    return RepoSettings.model_validate(
        {
            "tracing": {
                "enabled": True,
                "sinks": [{"type": "memory"}],
            },
        }
    )


@pytest.fixture
def captured_streaming_sink() -> CapturedSink:
    """Resolve ``RepoSettings.tracing`` to a live ``MemorySink``.

    W6 must route the per-event spans (``tool.call`` / ``llm.call``) through
    the standard tracer pathway so the assertions below see them. The
    fixture's ``by_kind`` helper makes the assertion shape stable across
    the W6 implementation.

    Resets the process-wide ``Tracer`` cache (#292 / W4) so each test gets
    a fresh ``Tracer`` bound to *its* ``MemorySink`` rather than a cached one
    from a sibling test.
    """
    from mergecraft.tracing import sink_factory
    from mergecraft.tracing.tracer import reset_process_tracer_cache

    reset_process_tracer_cache()
    settings = _build_memory_tracing_settings()
    sink = sink_factory(settings.tracing)
    memory = sink.inner.sinks[0]
    return CapturedSink(memory=memory)


@pytest.fixture
def disabled_streaming_sink() -> Any:
    """A ``NullSink`` resolved for the disabled-path tracing case.

    Used by W5.4 to verify that ``mark_activity`` behaviour is unaffected
    by tracing state (convention 9).
    """
    from mergecraft.config import RepoSettings
    from mergecraft.tracing import NullSink, sink_factory

    sink = sink_factory(RepoSettings.model_validate({}).tracing)
    assert isinstance(sink, NullSink)
    return sink


def _build_agent_run_context(
    tmp_path: Any,
    *,
    resolved_model: str | None = "anthropic/claude-sonnet-5",
) -> Any:
    """Build a minimal ``AgentRunContext`` for a recorded-stream driver call."""
    from mergecraft.agents.shared import AgentRunContext, ResolvedInstructions
    from mergecraft.mcp.context import PayloadEvent, ResolvedPayload
    from mergecraft.mcp.tool_state import init_tool_state

    return AgentRunContext(
        payload=ResolvedPayload(event=PayloadEvent(trigger="pull_request")),
        mcp_server_url="http://127.0.0.1:0/mcp",
        tmpdir=str(tmp_path),
        subagent_denied_tools=(),
        instructions=ResolvedInstructions(user="review this diff"),
        tool_state=init_tool_state(owner="acme", name="demo", dir=str(tmp_path)),
        resolved_model=resolved_model,
    )


@pytest.fixture
def make_agent_run_context(tmp_path: Any) -> Callable[..., Any]:
    """Return a factory for ``AgentRunContext`` rooted in ``tmp_path``."""

    def _factory(**kwargs: Any) -> Any:
        return _build_agent_run_context(tmp_path, **kwargs)

    return _factory


# ----------------------------------------------------------------------------
# Subprocess monkeypatching
# ----------------------------------------------------------------------------
#
# W6 will likely switch from ``subprocess.run(..., capture_output=True)`` to
# ``subprocess.Popen`` for line-by-line consumption. The helpers below patch
# both surfaces so the test stays agnostic to which path W6 picks.


class _FakePopen:
    """Minimal ``subprocess.Popen`` look-alike that delivers a recorded stream.

    Exposes ``stdout`` / ``stderr`` as ``io.BytesIO`` so a streaming consumer
    can iterate; a ``communicate`` shim returns the full bytes for the
    non-streaming call site. ``returncode`` honours the call site contract.
    """

    def __init__(
        self,
        args: Any,
        *,
        stdout_blob: bytes,
        stderr_blob: bytes,
        returncode: int,
        **kwargs: Any,
    ) -> None:
        self.args = args
        self._stdout = io.BytesIO(stdout_blob)
        self._stderr = io.BytesIO(stderr_blob)
        self.stdout: Any = self._stdout
        self.stderr: Any = self._stderr
        self.returncode = returncode
        self._closed = False

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode

    def poll(self) -> int | None:
        return self.returncode

    def communicate(
        self, input: bytes | None = None, timeout: float | None = None
    ) -> tuple[bytes, bytes]:
        del input, timeout
        out = self._stdout.getvalue()
        err = self._stderr.getvalue()
        self._closed = True
        return out, err

    def __enter__(self) -> _FakePopen:
        return self

    def __exit__(self, *args: Any) -> None:
        self._closed = True


@pytest.fixture
def patch_driver_subprocess(
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., list[dict[str, Any]]]:
    """Return a callable that patches a driver module's subprocess to a fake.

    Returns the live ``invocations`` list so tests can assert on the recorded
    argv / stdout after the driver runs::

        def test_xxx(patch_driver_subprocess):
            recorded = patch_driver_subprocess(
                "mergecraft.agents.shared",
                stdout="<recorded stream>",
                stderr="",
                returncode=0,
            )
            # ... driver invocation ...
            assert recorded[-1]["cmd"]  # the argv it was invoked with
    """

    invocations: list[dict[str, Any]] = []

    def _patch(
        module_name: str,
        *,
        stdout: str,
        stderr: str = "",
        returncode: int = 0,
    ) -> list[dict[str, Any]]:
        stdout_blob = stdout.encode("utf-8")
        stderr_blob = stderr.encode("utf-8")

        def _recording_run(cmd: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
            invocations.append(
                {
                    "cmd": list(cmd),
                    "stdout": stdout,
                    "stderr": stderr,
                    "returncode": returncode,
                }
            )
            return subprocess.CompletedProcess(
                args=cmd,
                returncode=returncode,
                stdout=stdout,
                stderr=stderr,
            )

        def _recording_popen(args: Any, **kwargs: Any) -> _FakePopen:
            invocations.append({"cmd": list(args) if args else [], "stdout": stdout})
            return _FakePopen(
                args,
                stdout_blob=stdout_blob,
                stderr_blob=stderr_blob,
                returncode=returncode,
                **kwargs,
            )

        module = importlib.import_module(module_name)
        monkeypatch.setattr(module.subprocess, "run", _recording_run)
        monkeypatch.setattr(module.subprocess, "Popen", _recording_popen)
        return invocations

    return _patch
