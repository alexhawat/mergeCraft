"""Each driver records its native exec calls on the run's trajectory (#858).

The shared choke is pinned in ``tests/evidence/test_driver_exec_recording.py``.
These tests drive the three drivers' real stream consumers with a fixture stream
that runs a command, sees it fail, and runs it again. They assert on the run's
``ToolState`` — the thing the evidence packet is built from — not on a helper, so
a driver that parses the event but never calls the recorder stays red.

Recording is evidence only: every test also asserts the review result is the same
as it would have been without a recorder.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from tests.agents.conftest import make_agent_run_context
from tests.support.recorded import recorded_stream
from tests.tracing.streaming.conftest import (
    claude_code_assistant,
    claude_code_tool_result,
)

from mergecraft.agents import cli_runner
from mergecraft.agents._stream_consumer import StreamSpanAccumulator
from mergecraft.evidence.trajectory import build_trajectory_record

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.agents.shared import AgentRunContext


def _lines(*events: dict[str, Any]) -> str:
    return "".join(json.dumps(event) + "\n" for event in events)


def _shell_rows(ctx: AgentRunContext) -> list[Any]:
    return [call for call in ctx.tool_state.tool_calls if call.tool == "shell"]


class _Text:
    def __init__(self, text: str = "") -> None:
        self._text = text

    def read(self) -> str:
        return self._text

    def __iter__(self) -> Any:
        return iter(self._text.splitlines(keepends=True))

    def readline(self) -> str:
        return ""


class _Proc:
    def __init__(self, stdout: str, returncode: int = 0) -> None:
        self.stdout = stdout.splitlines(keepends=True)
        self.stderr: Any = _Text()
        self.returncode = returncode
        self.pid = 777_001

    def poll(self) -> int:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode


class _NoopGroup:
    def __init__(self, *_a: object, **_k: object) -> None: ...

    def __enter__(self) -> None: ...

    def __exit__(self, *_a: object) -> bool:
        return False


def _patch_process(monkeypatch: pytest.MonkeyPatch, module: Any, proc: _Proc) -> None:
    monkeypatch.setattr(cli_runner, "spawn_agent_cli", lambda *_a, **_k: proc)
    monkeypatch.setattr(cli_runner, "track_process_group", _NoopGroup)
    monkeypatch.setattr(cli_runner, "wait_or_kill_process_group", lambda p, timeout: p.wait())


# ── Codex ────────────────────────────────────────────────────────────────────


def _codex_exec(command: str, exit_code: int, output: str, *, status: str = "completed") -> dict:
    return {
        "type": "item.completed",
        "item": {
            "id": f"item_{abs(hash((command, exit_code))) % 10_000}",
            "type": "command_execution",
            "command": command,
            "aggregated_output": output,
            "exit_code": exit_code,
            "status": status,
        },
    }


def _run_codex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *events: dict[str, Any]) -> tuple:
    from mergecraft.agents import codex as codex_module

    ctx = make_agent_run_context(tmp_path, resolved_model=None)
    _patch_process(monkeypatch, codex_module, _Proc(_lines(*events)))
    result = codex_module._run_codex_once(
        cli="/usr/bin/codex", prompt="", ctx=ctx, mcp_config="unused"
    )
    return ctx, result


def test_codex_records_a_failing_then_passing_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, result = _run_codex(
        tmp_path,
        monkeypatch,
        _codex_exec("pytest -q", 1, "1 failed"),
        _codex_exec("pytest -q", 0, "1 passed"),
        {"type": "message.completed", "message": {"content": "done"}},
        {"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}},
    )

    rows = _shell_rows(ctx)
    assert [row.outcome_ok for row in rows] == [False, True]
    assert rows[0].signature == rows[1].signature
    assert build_trajectory_record(ctx.tool_state).unresolved_errors == []
    assert result.success is True
    assert result.output == "done"


def test_codex_records_an_environment_failure_with_its_class(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, _ = _run_codex(
        tmp_path,
        monkeypatch,
        _codex_exec("git fetch origin", 128, "bwrap: No permissions to create a new namespace"),
    )

    (row,) = _shell_rows(ctx)
    assert row.ok is False
    assert row.failure_class == "environment"


def test_codex_records_a_declined_command_as_a_policy_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    event = _codex_exec("rm -rf build", 0, "", status="declined")
    del event["item"]["exit_code"]
    ctx, _ = _run_codex(tmp_path, monkeypatch, event)

    (row,) = _shell_rows(ctx)
    assert row.ok is False
    assert row.failure_class == "policy"


def test_codex_recording_failure_never_changes_the_review_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.evidence import trajectory

    def _explode(*_a: object, **_k: object) -> None:
        raise RuntimeError("recorder bug")

    monkeypatch.setattr(trajectory, "record_tool_call", _explode)
    ctx, result = _run_codex(
        tmp_path,
        monkeypatch,
        _codex_exec("pytest -q", 1, "1 failed"),
        {"type": "message.completed", "message": {"content": "still reviewed"}},
        {"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}},
    )

    assert result.success is True
    assert result.output == "still reviewed"
    assert _shell_rows(ctx) == []


# ── Claude ───────────────────────────────────────────────────────────────────


# ``claude --output-format stream-json`` carries a tool call as a ``tool_use``
# block in an ``assistant`` message and its answer as a ``tool_result`` block
# in a ``user`` message, never the streaming-API ``content_block_start`` or a
# top-level ``tool_result`` (those come only with ``--include-partial-messages``,
# wrapped in ``stream_event``). No recorded run calls a tool yet, so the events
# below are the recorded run's envelopes with their content blocks replaced.


def _claude_tool_use(
    tool_id: str,
    name: str,
    tool_input: dict[str, Any],
    *,
    parent_tool_use_id: str | None = None,
) -> dict[str, Any]:
    block = {"type": "tool_use", "id": tool_id, "name": name, "input": tool_input}
    return claude_code_assistant(
        [block], message_id=f"msg-placeholder-{tool_id}", parent_tool_use_id=parent_tool_use_id
    )


def _claude_bash_use(tool_id: str, command: str) -> dict[str, Any]:
    return _claude_tool_use(tool_id, "Bash", {"command": command})


def _claude_tool_result(tool_id: str, content: str, *, is_error: bool) -> dict[str, Any]:
    return claude_code_tool_result(tool_id, content, is_error=is_error)


def _drive_claude(events: list[dict[str, Any]], ctx: AgentRunContext) -> None:
    from mergecraft.agents.claude import _claude_stream_event_handler

    handler, close_all = _claude_stream_event_handler(
        tracer=None,
        parent_span_id=None,
        model_id="claude-sonnet-5",
        tool_state=ctx.tool_state,
    )
    accumulator = StreamSpanAccumulator(agent_name="claude")
    for event in events:
        handler(accumulator, event)
    close_all()


def test_claude_records_a_failing_then_passing_bash_command(tmp_path: Path) -> None:
    ctx = make_agent_run_context(tmp_path, resolved_model=None)

    _drive_claude(
        [
            _claude_bash_use("t1", "pytest -q"),
            _claude_tool_result("t1", "Exit code 1\n1 failed", is_error=True),
            _claude_bash_use("t2", "pytest -q"),
            _claude_tool_result("t2", "1 passed", is_error=False),
        ],
        ctx,
    )

    rows = _shell_rows(ctx)
    assert [row.outcome_ok for row in rows] == [False, True]
    assert rows[0].command == "pytest -q"
    assert rows[0].signature == rows[1].signature
    assert build_trajectory_record(ctx.tool_state).unresolved_errors == []


def test_claude_read_in_an_assistant_message_reaches_the_read_audit() -> None:
    from mergecraft.agents.claude import _claude_stream_event_handler

    records: list[Any] = []
    handler, close_all = _claude_stream_event_handler(
        tracer=None, parent_span_id=None, model_id="claude-sonnet-5", read_records=records
    )

    handler(
        StreamSpanAccumulator(agent_name="claude"),
        _claude_tool_use("r1", "Read", {"file_path": "/outside/the/checkout.txt"}),
    )
    close_all()

    assert [record.paths for record in records] == [["/outside/the/checkout.txt"]]


def _claude_read_records(events: list[dict[str, Any]]) -> list[Any]:
    from mergecraft.agents.claude import _claude_stream_event_handler

    records: list[Any] = []
    handler, close_all = _claude_stream_event_handler(
        tracer=None, parent_span_id=None, model_id="placeholder-model", read_records=records
    )
    accumulator = StreamSpanAccumulator(agent_name="claude")
    for event in events:
        handler(accumulator, event)
    close_all()
    return records


def test_claude_subagent_read_reaches_the_read_audit() -> None:
    """A sub-agent's ``Read`` (``parent_tool_use_id`` set) is audited like the reviewer's own."""
    records = _claude_read_records(
        [
            _claude_tool_use(
                "r2", "Grep", {"pattern": "token", "path": "/outside"}, parent_tool_use_id="task-1"
            )
        ]
    )

    assert [(record.tool, record.paths) for record in records] == [("Grep", ["/outside"])]


def _stream_event(inner: dict[str, Any]) -> dict[str, Any]:
    return {"type": "stream_event", "event": inner, "parent_tool_use_id": None}


def test_claude_read_seen_in_both_forms_is_audited_once_with_its_path() -> None:
    """``--include-partial-messages`` announces a tool with an empty input before its snapshot.

    The audit must hold the snapshot's path (an empty input cannot hide it) and
    hold it once, whichever form arrives first.
    """
    path = "/outside/the/checkout.txt"
    announced = _stream_event(
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "tool_use", "id": "r1", "name": "Read", "input": {}},
        }
    )
    snapshot = _claude_tool_use("r1", "Read", {"file_path": path})

    for events in ([announced, snapshot], [snapshot, announced]):
        records = _claude_read_records(events)
        assert [(record.tool, record.paths) for record in records] == [("Read", [path])]


def _claude_audit_run(
    tmp_path: Path, stream: str, *, home: Path | None = None
) -> tuple[list[list[str]], list[str]]:
    """Run ``_run_claude_once`` on ``stream``; return the audited paths and the violations.

    The checkout is ``tmp_path/repo`` and the run tmpdir ``tmp_path/run``, two
    separate roots, so a path in neither is outside the boundary. ``home`` is
    the ``HOME`` the driver hands the CLI (default ``tmp_path/home``).
    """
    import mergecraft.agents.claude as claude_module
    from mergecraft.mcp.tool_state import init_tool_state

    audited: list[list[str]] = []
    violations: list[str] = []
    real_audit = claude_module.audit_read_boundary

    def _spy(records: Any, *, checkout: Path, tmpdir: Path, **kwargs: Any) -> list[str]:
        audited.extend(list(record.paths) for record in records)
        found = real_audit(records, checkout=checkout, tmpdir=tmpdir, **kwargs)
        violations.extend(found)
        return found

    checkout, run_dir = tmp_path / "repo", tmp_path / "run"
    checkout.mkdir(exist_ok=True)
    run_dir.mkdir(exist_ok=True)
    ctx = make_agent_run_context(run_dir, resolved_model="anthropic/placeholder-model")
    ctx.tool_state = init_tool_state(owner="acme", name="demo", dir=str(checkout))
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("HOME", str(home if home is not None else tmp_path / "home"))
        patch.delenv("CLAUDE_CONFIG_DIR", raising=False)
        patch.setattr(claude_module, "audit_read_boundary", _spy)
        _patch_process(patch, claude_module, _Proc(stream))
        result = claude_module._run_claude_once(
            cli="/usr/bin/claude", prompt="review", ctx=ctx, mcp_config=str(run_dir / "mcp.json")
        )
    assert result.success is True
    return audited, violations


def test_claude_read_outside_the_checkout_is_reported_in_both_stream_shapes(
    tmp_path: Path,
) -> None:
    """The HS4 detection reports an outside read from a real-shape run as from the old shape."""
    outside = "/etc/passwd"
    recorded = recorded_stream("claude-code", "ok")
    old_shape = _lines(
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {
                "type": "tool_use",
                "id": "r1",
                "name": "Read",
                "input": {"file_path": outside},
            },
        },
        {"type": "tool_result", "tool_use_id": "r1", "content": "denied"},
    )
    real_shape = _lines(
        _claude_tool_use("r1", "Read", {"file_path": outside}),
        _claude_tool_result("r1", "denied", is_error=True),
    )

    outcomes = [
        _claude_audit_run(
            # The recorded init and result around the read under test; the
            # recorded run's own read of its note file is left out.
            tmp_path,
            recorded[0] + "\n" + body + recorded[-1] + "\n",
        )
        for body in (old_shape, real_shape)
    ]

    # ``audit_read_boundary`` logs each violation as the run-record warning
    # (pinned in ``test_claude_read_log_check.py``); the violations are the same.
    assert outcomes[0] == outcomes[1] == ([[outside]], [outside])


def _claude_tool_stream_lines() -> list[str]:
    """A Claude Code run that reads a file in its working directory: the recorded ``ok`` run."""
    return recorded_stream("claude-code", "ok")


def _recorded_reads(lines: list[str]) -> list[str]:
    return [
        block["input"]["file_path"]
        for event in map(json.loads, lines)
        if event.get("type") == "assistant"
        for block in event["message"]["content"]
        if block.get("type") == "tool_use" and block.get("name") == "Read"
    ]


@pytest.mark.parametrize("inside", [True, False], ids=["inside", "outside"])
def test_claude_tool_run_read_is_audited_against_the_real_checkout(
    tmp_path: Path, inside: bool
) -> None:
    """The run's ``Read`` reaches the audit; mapped into the checkout it is clean, outside reported.

    The capture records the working directory as ``<WORKDIR>``. It is mapped to
    the real checkout (no violation) and to a directory beside it (one
    violation per read), so the audit's verdict, not the placeholder, decides.
    """
    lines = _claude_tool_stream_lines()
    reads = _recorded_reads(lines)
    assert reads, "the run must read a file"
    assert all(path.startswith("<WORKDIR>/") for path in reads)
    root = tmp_path / "repo" if inside else tmp_path / "elsewhere"
    mapped = [line.replace("<WORKDIR>", str(root)) for line in lines]
    expected = [path.replace("<WORKDIR>", str(root)) for path in reads]

    audited, violations = _claude_audit_run(tmp_path, "".join(line + "\n" for line in mapped))

    assert audited == [[path] for path in expected]
    assert violations == ([] if inside else expected)


# The CLI saves a tool result too large to show inline under
# ``<config dir>/projects/<project>/<session id>/tool-results/`` and the model
# Reads it back. That one directory, for this run's own session, is not a
# boundary violation; nothing else under the config dir is exempt.


def _spill_layout(tmp_path: Path) -> dict[str, Path]:
    recorded = json.loads(recorded_stream("claude-code", "ok")[0])
    session_id = recorded["session_id"]
    project = tmp_path / "home" / ".claude" / "projects" / "-placeholder-project"
    own = project / session_id / "tool-results"
    other = project / "00000000-0000-4000-8000-0000000000ff" / "tool-results"
    outside = tmp_path / "outside.txt"
    beside = project / session_id / "subagents"
    for directory in (own, other, beside):
        directory.mkdir(parents=True)
    for path in (
        own / "spill.txt",
        other / "spill.txt",
        beside / "x.txt",
        project / f"{session_id}.jsonl",
        outside,
    ):
        path.write_text("x\n", encoding="utf-8")
    (own / "link.txt").symlink_to(outside)
    return {
        "own": own / "spill.txt",
        "other_session": other / "spill.txt",
        "transcript": project / f"{session_id}.jsonl",
        "beside_tool_results": beside / "x.txt",
        "symlink_out": own / "link.txt",
        "dot_dot": own / ".." / f"{session_id}.jsonl",
        "dot_dot_session": own / ".." / ".." / f"{session_id}.jsonl",
    }


def _read_stream(path: str, *, old_shape: bool = False, init: dict[str, Any] | None = None) -> str:
    recorded = recorded_stream("claude-code", "ok")
    first = json.dumps(init) if init is not None else recorded[0]
    if old_shape:
        body = _lines(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {
                    "type": "tool_use",
                    "id": "spill-1",
                    "name": "Read",
                    "input": {"file_path": path},
                },
            },
            {"type": "tool_result", "tool_use_id": "spill-1", "content": "x"},
        )
    else:
        body = _lines(
            _claude_tool_use("spill-1", "Read", {"file_path": path}),
            _claude_tool_result("spill-1", "x", is_error=False),
        )
    return first + "\n" + body + recorded[-1] + "\n"


@pytest.mark.parametrize("old_shape", [False, True], ids=["real-shape", "old-shape"])
def test_claude_read_of_its_own_tool_result_spill_is_recorded_but_no_violation(
    tmp_path: Path, old_shape: bool
) -> None:
    path = str(_spill_layout(tmp_path)["own"])

    audited, violations = _claude_audit_run(tmp_path, _read_stream(path, old_shape=old_shape))

    assert audited == [[path]], "the read is still in what the audit saw"
    assert violations == []


@pytest.mark.parametrize(
    "case",
    [
        "other_session",
        "transcript",
        "beside_tool_results",
        "symlink_out",
        "dot_dot",
        "dot_dot_session",
    ],
)
def test_claude_read_beside_or_out_of_its_spill_is_a_violation(tmp_path: Path, case: str) -> None:
    path = str(_spill_layout(tmp_path)[case])

    audited, violations = _claude_audit_run(tmp_path, _read_stream(path))

    assert audited == [[path]]
    assert violations == [path]


def test_claude_spill_is_not_exempt_without_a_session_id_in_the_init_event(
    tmp_path: Path,
) -> None:
    path = str(_spill_layout(tmp_path)["own"])
    init = json.loads(recorded_stream("claude-code", "ok")[0])
    del init["session_id"]

    _, violations = _claude_audit_run(tmp_path, _read_stream(path, init=init))

    assert violations == [path]


def test_claude_spill_follows_the_first_init_event_only(tmp_path: Path) -> None:
    """A second ``system`` init announcing another session id exempts nothing of its own."""
    layout = _spill_layout(tmp_path)
    recorded = recorded_stream("claude-code", "ok")
    second_init = json.loads(recorded[0])
    second_init["session_id"] = "00000000-0000-4000-8000-0000000000ff"
    own, other = str(layout["own"]), str(layout["other_session"])
    body = _lines(
        second_init,
        _claude_tool_use("spill-1", "Read", {"file_path": own}),
        _claude_tool_result("spill-1", "x", is_error=False),
        _claude_tool_use("spill-2", "Read", {"file_path": other}),
        _claude_tool_result("spill-2", "x", is_error=False),
    )

    audited, violations = _claude_audit_run(
        tmp_path, recorded[0] + "\n" + body + recorded[-1] + "\n"
    )

    assert audited == [[own], [other]]
    assert violations == [other]


def test_claude_config_dir_is_the_absolute_one_the_cli_would_use() -> None:
    from pathlib import Path

    from mergecraft.agents.claude import claude_config_dir

    assert claude_config_dir({"HOME": "/home/agent"}) == Path("/home/agent/.claude")
    assert claude_config_dir({"HOME": "/home/agent", "CLAUDE_CONFIG_DIR": "/srv/cc"}) == Path(
        "/srv/cc"
    )
    assert claude_config_dir({"HOME": "/home/agent", "CLAUDE_CONFIG_DIR": "relative/cc"}) is None
    assert claude_config_dir({"HOME": "relative"}) is None
    assert claude_config_dir({}) is None


@pytest.mark.parametrize("session_id", ["..", ".", "", "a/b"])
def test_claude_spill_exempts_nothing_for_a_session_id_that_is_not_one_segment(
    tmp_path: Path, session_id: str
) -> None:
    """``<project>/<session id>/tool-results/…`` with such an id is never inside the spill."""
    from mergecraft.agents.claude import ToolResultSpill, audit_read_boundary
    from mergecraft.evidence.trajectory import ToolCallRecord

    config = tmp_path / "home" / ".claude"
    project = config / "projects" / "-placeholder-project"
    (project / "a" / "b" / "tool-results").mkdir(parents=True)
    (project / "tool-results").mkdir(parents=True)
    (config / "projects" / "tool-results").mkdir(parents=True)
    read = f"{project}/{session_id}/tool-results/y.txt"
    record = ToolCallRecord(
        sequence=1, tool="Read", signature="Read:s", intent="read", ok=True, paths=[read]
    )

    violations = audit_read_boundary(
        [record],
        checkout=tmp_path / "repo",
        tmpdir=tmp_path / "run",
        tool_result_spill=ToolResultSpill(config_dir=config, session_id=session_id),
    )

    assert violations == [read]


def test_claude_spill_is_judged_against_the_home_the_driver_passes(tmp_path: Path) -> None:
    """Under another ``HOME`` the same directory is just a path outside the boundary."""
    path = str(_spill_layout(tmp_path)["own"])

    _, violations = _claude_audit_run(tmp_path, _read_stream(path), home=tmp_path / "elsewhere")

    assert violations == [path]


def test_claude_grep_pattern_is_not_audited_as_a_path() -> None:
    """A Grep regex is not a path; its ``path`` and ``glob`` are, and a Glob ``pattern`` is."""
    records = _claude_read_records(
        [
            _claude_tool_use(
                "g1", "Grep", {"pattern": "/api/v1/users", "path": ".", "glob": "*.py"}
            ),
            _claude_tool_use("g2", "Glob", {"pattern": "/etc/*.conf"}),
        ]
    )

    assert [(record.tool, record.paths) for record in records] == [
        ("Grep", [".", "*.py"]),
        ("Glob", ["/etc/*.conf"]),
    ]


def test_claude_unrepresentable_usage_loses_neither_the_read_nor_the_exec_record(
    tmp_path: Path,
) -> None:
    """``Infinity`` in a snapshot's usage is ignored; its tool calls are still recorded."""
    from mergecraft.agents.claude import _claude_stream_event_handler

    ctx = make_agent_run_context(tmp_path, resolved_model=None)
    records: list[Any] = []
    handler, close_all = _claude_stream_event_handler(
        tracer=None,
        parent_span_id=None,
        model_id="placeholder-model",
        read_records=records,
        tool_state=ctx.tool_state,
    )
    accumulator = StreamSpanAccumulator(agent_name="claude")
    read = _claude_tool_use("r1", "Read", {"file_path": "/outside/file.txt"})
    bash = _claude_bash_use("b1", "pytest -q")
    for event in (read, bash):
        event["message"]["usage"] = {"input_tokens": float("inf"), "output_tokens": 3}
        handler(accumulator, event)
    handler(accumulator, _claude_tool_result("b1", "1 passed", is_error=False))
    close_all()

    assert [record.paths for record in records] == [["/outside/file.txt"]]
    assert [row.command for row in _shell_rows(ctx)] == ["pytest -q"]
    assert accumulator.tokens_out == 6


def _usage_after(events: list[dict[str, Any]]) -> Any:
    from mergecraft.agents.claude import _claude_stream_event_handler

    handler, close_all = _claude_stream_event_handler(
        tracer=None, parent_span_id=None, model_id="placeholder-model"
    )
    accumulator = StreamSpanAccumulator(agent_name="claude")
    for event in events:
        handler(accumulator, event)
    close_all()
    return accumulator


def _snapshot(message_id: str | None, input_tokens: int, output_tokens: int) -> dict[str, Any]:
    event = claude_code_assistant([{"type": "text", "text": "x"}], message_id=message_id or "")
    event["message"]["usage"] = {"input_tokens": input_tokens, "output_tokens": output_tokens}
    if message_id is None:
        del event["message"]["id"]
    return event


def test_claude_id_less_snapshots_are_never_counted_twice() -> None:
    """Snapshots without an id cannot be told apart, so they count as one message.

    A ``user`` message between them closes the first, so the second arrives
    while no message is open.
    """
    accumulator = _usage_after(
        [
            _snapshot(None, 100, 1),
            claude_code_tool_result("unmatched", "x"),
            _snapshot(None, 100, 1),
        ]
    )

    assert (accumulator.tokens_in, accumulator.tokens_out) == (100, 1)


def test_claude_snapshot_usage_after_the_result_is_ignored() -> None:
    final = json.loads(recorded_stream("claude-code", "ok")[-1])
    accumulator = _usage_after([_snapshot("m1", 50, 50), final, _snapshot("m2", 50, 50)])

    assert (accumulator.tokens_in, accumulator.tokens_out) == (
        final["usage"]["input_tokens"],
        final["usage"]["output_tokens"],
    )


def test_claude_result_without_usage_keeps_the_summed_usage() -> None:
    """An error ``result`` with no ``usage`` does not wipe what the messages reported."""
    final = json.loads(recorded_stream("claude-code", "ok")[-1])
    final = {key: value for key, value in final.items() if key != "usage"}
    final.update(is_error=True, subtype="error_during_execution")

    accumulator = _usage_after([_snapshot("m1", 10, 2), final])

    assert (accumulator.tokens_in, accumulator.tokens_out) == (10, 2)


def test_claude_ignores_non_exec_tools_and_unmatched_results(tmp_path: Path) -> None:
    ctx = make_agent_run_context(tmp_path, resolved_model=None)

    _drive_claude(
        [
            _claude_tool_use("r1", "Read", {"file_path": "src/a.py"}),
            _claude_tool_result("r1", "text", is_error=False),
            _claude_tool_result("never-started", "orphan", is_error=True),
        ],
        ctx,
    )

    assert _shell_rows(ctx) == []


def test_claude_environment_failure_carries_its_class(tmp_path: Path) -> None:
    ctx = make_agent_run_context(tmp_path, resolved_model=None)

    _drive_claude(
        [
            _claude_bash_use("t1", "git push"),
            _claude_tool_result(
                "t1", "Exit code 128\nfatal: Authentication failed for 'x'", is_error=True
            ),
        ],
        ctx,
    )

    (row,) = _shell_rows(ctx)
    assert row.ok is False
    assert row.failure_class == "environment"


def test_claude_full_run_wires_the_recorder_into_the_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The seam: ``_run_claude_once`` hands the run's state to its stream handler."""
    import mergecraft.agents.claude as claude_module

    ctx = make_agent_run_context(tmp_path, resolved_model="anthropic/claude-sonnet-5")
    recorded = recorded_stream("claude-code", "ok")
    stream = (
        recorded[0]
        + "\n"
        + _lines(
            _claude_bash_use("t1", "pytest -q"),
            _claude_tool_result("t1", "Exit code 1\n1 failed", is_error=True),
        )
        + "".join(line + "\n" for line in recorded[1:])
    )
    _patch_process(monkeypatch, claude_module, _Proc(stream))

    result = claude_module._run_claude_once(
        cli="/usr/bin/claude", prompt="review", ctx=ctx, mcp_config=str(tmp_path / "mcp.json")
    )

    assert result.success is True
    (row,) = _shell_rows(ctx)
    assert row.outcome_ok is False


# ── OpenCode ─────────────────────────────────────────────────────────────────


def _opencode_bash(command: str, *, exit_code: int | None, status: str, output: str) -> dict:
    state: dict[str, Any] = {
        "status": status,
        "input": {"command": command},
        "output": output,
        "metadata": {} if exit_code is None else {"exit": exit_code},
    }
    return {
        "type": "tool_use",
        "sessionID": "ses_1",
        "part": {"type": "tool", "tool": "bash", "callID": "c1", "state": state},
    }


def test_opencode_cli_stream_records_a_failing_then_passing_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.agents import opencode as oc

    ctx = make_agent_run_context(tmp_path, resolved_model=None)
    stream = _lines(
        _opencode_bash("pytest -q", exit_code=1, status="completed", output="1 failed"),
        _opencode_bash("pytest -q", exit_code=0, status="completed", output="1 passed"),
        {"type": "text", "sessionID": "ses_1", "part": {"text": "done"}},
        {"type": "step_finish", "sessionID": "ses_1", "part": {}},
    )
    monkeypatch.setattr(cli_runner, "spawn_agent_cli", lambda *_a, **_k: _Proc(stream))
    monkeypatch.setattr(cli_runner, "track_process_group", _NoopGroup)
    monkeypatch.setattr(cli_runner, "wait_or_kill_process_group", lambda p, timeout: p.wait())

    result = oc._run_opencode_cli_streaming(cmd=["opencode"], ctx=ctx, env={})

    assert result.success is True
    assert [row.outcome_ok for row in _shell_rows(ctx)] == [False, True]
    assert build_trajectory_record(ctx.tool_state).unresolved_errors == []


def test_opencode_cli_stream_records_a_tool_error_without_an_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.agents import opencode as oc

    ctx = make_agent_run_context(tmp_path, resolved_model=None)
    stream = _lines(
        _opencode_bash("cargo test", exit_code=None, status="error", output="spawn failed"),
    )
    monkeypatch.setattr(cli_runner, "spawn_agent_cli", lambda *_a, **_k: _Proc(stream))
    monkeypatch.setattr(cli_runner, "track_process_group", _NoopGroup)
    monkeypatch.setattr(cli_runner, "wait_or_kill_process_group", lambda p, timeout: p.wait())

    oc._run_opencode_cli_streaming(cmd=["opencode"], ctx=ctx, env={})

    (row,) = _shell_rows(ctx)
    assert row.outcome_ok is False


def test_opencode_session_handler_ignores_tools_with_no_trajectory_door(tmp_path: Path) -> None:
    from mergecraft.agents import opencode as oc

    ctx = make_agent_run_context(tmp_path, resolved_model=None)
    handle = oc._session_event_handler({}, tool_state=ctx.tool_state)
    accumulator = StreamSpanAccumulator(agent_name="opencode")

    handle(
        accumulator,
        {
            "type": "tool_use",
            "part": {"tool": "glob", "state": {"status": "completed", "input": {"pattern": "a"}}},
        },
    )

    assert ctx.tool_state.tool_calls == []


def _opencode_read_part(
    path: str,
    *,
    status: str = "completed",
    key: str = "path",
    output: str = "",
    metadata: dict[str, Any] | None = None,
    **tool_input: Any,
) -> dict[str, Any]:
    state: dict[str, Any] = {
        "status": status,
        "input": {key: path, **tool_input},
        "output": output,
        "metadata": metadata or {},
    }
    return {"type": "tool", "tool": "read", "state": state}


def _read_rows(ctx: AgentRunContext) -> list[Any]:
    return [call for call in ctx.tool_state.tool_calls if call.tool == "read"]


def _diff_ctx(tmp_path: Path) -> tuple[AgentRunContext, str]:
    from mergecraft.mcp.tool_state import primary_repo_state

    ctx = make_agent_run_context(tmp_path, resolved_model=None)
    diff_path = str(tmp_path / "pr-7.diff")
    primary_repo_state(ctx.tool_state).diff_path = diff_path
    return ctx, diff_path


def _record_read(ctx: AgentRunContext, part: dict[str, Any]) -> Any:
    from mergecraft.agents import opencode as oc

    oc._record_opencode_part(ctx.tool_state, part)
    (row,) = _read_rows(ctx)
    return row


def test_opencode_read_of_the_diff_records_the_span_its_header_names(tmp_path: Path) -> None:
    """A byte cap stops a read short of its ``limit``: what it showed is what counts."""
    ctx, diff_path = _diff_ctx(tmp_path)

    row = _record_read(
        ctx,
        _opencode_read_part(
            diff_path,
            output=f"Read file {diff_path}, lines 1-1137\n1: x\n"
            "[Output truncated. Continue reading with offset: 1138]",
            metadata={"metadata": {"truncated": True}},
            limit=2000,
        ),
    )

    assert row.intent == "read"
    assert row.ok is True
    assert row.diff_read_path == diff_path
    assert row.diff_read == (1, 1137)
    assert row.paths == []
    assert row.command is None


def test_opencode_read_of_the_diff_through_a_symlinked_path_still_names_the_diff(
    tmp_path: Path,
) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (real / "pr-7.diff").write_text("x\n", encoding="utf-8")
    (tmp_path / "link").symlink_to(real)
    ctx, _ = _diff_ctx(tmp_path)
    from mergecraft.mcp.tool_state import primary_repo_state

    primary_repo_state(ctx.tool_state).diff_path = str(real / "pr-7.diff")

    row = _record_read(ctx, _opencode_read_part(str(tmp_path / "link" / "pr-7.diff")))

    assert row.diff_read_path == str(real / "pr-7.diff")
    assert row.diff_read == (0, 0)


def test_opencode_1x_read_uses_file_path_and_a_clean_read_is_the_whole_file(
    tmp_path: Path,
) -> None:
    ctx, diff_path = _diff_ctx(tmp_path)

    row = _record_read(
        ctx,
        _opencode_read_part(
            diff_path, key="filePath", output="<content>", metadata={"truncated": False}
        ),
    )

    assert row.diff_read_path == diff_path
    assert row.diff_read == (0, 0)


@pytest.mark.parametrize(
    "shape",
    [
        pytest.param({"metadata": {"truncated": True}}, id="1.x-truncated"),
        pytest.param({"metadata": {"metadata": {"truncated": True}}}, id="2.x-truncated"),
        pytest.param({"offset": 10}, id="offset"),
        pytest.param({"limit": 10}, id="limit"),
    ],
)
def test_opencode_read_with_no_header_that_showed_part_of_the_diff_credits_no_line(
    tmp_path: Path, shape: dict[str, Any]
) -> None:
    from mergecraft.evidence.trajectory import UNKNOWN_READ_SPAN

    ctx, diff_path = _diff_ctx(tmp_path)

    row = _record_read(ctx, _opencode_read_part(diff_path, output="<content>", **shape))

    assert row.diff_read_path == diff_path
    assert row.diff_read == UNKNOWN_READ_SPAN
    assert build_trajectory_record(ctx.tool_state).read_coverage is False


def test_opencode_read_of_a_checkout_file_records_its_repo_path_and_span(tmp_path: Path) -> None:
    from mergecraft.evidence.diff_coverage import compute_diff_coverage
    from mergecraft.mcp.tool_state import primary_repo_state

    ctx, _ = _diff_ctx(tmp_path)
    checkout = primary_repo_state(ctx.tool_state).dir

    row = _record_read(
        ctx,
        _opencode_read_part(
            f"{checkout}/src/app.py",
            output=f"Read file {checkout}/src/app.py, lines 2-3\n2: x\n3: y",
            offset=2,
            limit=2,
        ),
    )

    assert row.paths == ["src/app.py"]
    assert row.diff_read_path is None
    record = build_trajectory_record(ctx.tool_state)
    assert record.files_read == ["src/app.py"]
    assert record.read_coverage is True
    diff = (
        "diff --git a/src/app.py b/src/app.py\n--- a/src/app.py\n+++ b/src/app.py\n"
        "@@ -1,0 +2,4 @@\n+a\n+b\n+c\n+d\n"
    )
    (file,) = compute_diff_coverage(diff, ctx.tool_state.tool_calls).files
    assert [str(item) for item in file.covered] == ["2-3"]
    assert [str(item) for item in file.unread] == ["4-5"]


def test_opencode_read_outside_the_checkout_and_the_diff_is_not_read_evidence(
    tmp_path: Path,
) -> None:
    from mergecraft.evidence.diff_coverage import compute_diff_coverage

    ctx, _ = _diff_ctx(tmp_path)

    row = _record_read(ctx, _opencode_read_part("/etc/hostname"))

    assert row.paths == []
    assert row.diff_read_path is None
    diff = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,0 +1 @@\n+x\n"
    assert compute_diff_coverage(diff, ctx.tool_state.tool_calls).observed is False


@pytest.mark.parametrize(
    "part",
    [
        pytest.param(_opencode_read_part("/x/pr.diff", status="error"), id="failed"),
        pytest.param(_opencode_read_part("/x/pr.diff", status="running"), id="unfinished"),
        pytest.param({"tool": "read", "state": {"status": "completed"}}, id="no-input"),
        pytest.param({"tool": "read", "state": {"status": "completed", "input": {}}}, id="no-path"),
        pytest.param({"tool": "read", "state": "completed"}, id="bad-state"),
        pytest.param("read", id="bad-part"),
    ],
)
def test_opencode_read_part_that_showed_nothing_records_nothing(
    tmp_path: Path, part: object
) -> None:
    from mergecraft.agents import opencode as oc

    ctx = make_agent_run_context(tmp_path, resolved_model=None)

    oc._record_opencode_part(ctx.tool_state, part)

    assert ctx.tool_state.tool_calls == []


def test_opencode_read_recording_tolerates_a_run_with_no_state() -> None:
    from mergecraft.agents import opencode as oc

    assert oc._record_opencode_part(None, _opencode_read_part("/x/pr.diff")) is None


def test_driver_read_recorder_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    from mergecraft.evidence import trajectory

    def _explode(*_a: object, **_k: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(trajectory, "record_tool_call", _explode)

    class _State:
        def __init__(self) -> None:
            self.tool_calls: list[Any] = []

    assert trajectory.record_driver_read(_State(), path="a.py") is None
    assert trajectory.record_driver_read(_State(), path=7) is None


def test_opencode_read_of_the_diff_attests_read_coverage(tmp_path: Path) -> None:
    """It has no repo path, and it is the read the reviewer is told to make."""
    ctx, diff_path = _diff_ctx(tmp_path)

    _record_read(
        ctx,
        _opencode_read_part(diff_path, output=f"Read file {diff_path}, lines 1-9\n1: x"),
    )

    record = build_trajectory_record(ctx.tool_state)
    assert record.read_coverage is True
    assert record.files_read == []


def test_opencode_cli_stream_reports_its_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.agents import opencode as oc

    ctx = make_agent_run_context(tmp_path, resolved_model=None)
    stream = _lines(
        {"type": "tool_use", "part": _opencode_read_part("/etc/hostname")},
        {"type": "text", "sessionID": "ses_1", "part": {"text": "done"}},
    )
    monkeypatch.setattr(cli_runner, "spawn_agent_cli", lambda *_a, **_k: _Proc(stream))
    monkeypatch.setattr(cli_runner, "track_process_group", _NoopGroup)
    monkeypatch.setattr(cli_runner, "wait_or_kill_process_group", lambda p, timeout: p.wait())
    assert ctx.tool_state.driver_reports_reads is False

    oc._run_opencode_cli_streaming(cmd=["opencode"], ctx=ctx, env={})

    assert ctx.tool_state.driver_reports_reads is True
    assert len(_read_rows(ctx)) == 1


async def test_opencode_http_turn_records_the_bash_parts_of_the_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    import mergecraft.agents.opencode_serve as opencode_serve
    from mergecraft.agents import opencode as oc

    ctx = make_agent_run_context(tmp_path, resolved_model=None)
    body = {
        "info": {},
        "text": "done",
        "parts": [
            {"type": "text", "text": "running"},
            {
                "type": "tool",
                "tool": "bash",
                "state": {
                    "status": "completed",
                    "input": {"command": "make test"},
                    "output": "boom",
                    "metadata": {"exit": 2},
                },
            },
            _opencode_read_part("src/app.py", key="filePath"),
        ],
    }

    class _Resp:
        status_code = 200
        text = ""
        content = b"{}"

        def json(self) -> dict[str, Any]:
            return body

    class _Client:
        def __init__(self, *_a: object, **_k: object) -> None: ...

        async def __aenter__(self) -> _Client:
            return self

        async def __aexit__(self, *_a: object) -> bool:
            return False

        async def post(self, *_a: object, **_k: object) -> _Resp:
            return _Resp()

    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    monkeypatch.setattr(opencode_serve, "instrument_httpx", lambda _client, tracer=None: None)

    result = await oc._prompt_session_http(
        base_url="http://127.0.0.1:1",
        session_id="s1",
        text="hi",
        model=None,
        tool_state=ctx.tool_state,
    )

    assert result.success is True
    (row,) = _shell_rows(ctx)
    assert row.command == "make test"
    assert row.outcome_ok is False
    (read,) = _read_rows(ctx)
    assert read.paths == ["src/app.py"]
    # This path sees what a response returns and does not claim to see every read.
    assert ctx.tool_state.driver_reports_reads is False
