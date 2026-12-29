"""Regression cases for Sonnet #1821 and equivalent Gemini read receipts."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from mergecraft.agents._stream_consumer import StreamSpanAccumulator
from mergecraft.agents.gemini import _gemini_stream_event_handler
from mergecraft.evidence.coverage import coverage_section_for_state
from mergecraft.run_outcome import RunOutcome
from tests.agents.test_driver_exec_recording import (
    _claude_tool_result,
    _claude_tool_use,
    _drive_claude,
)
from tests.review.test_coverage_gate_finalize import _diff_path, _opencode_ctx, _set_delivered_diff
from tests.support.finalize_harness import run_finalize
from tests.support.publication import run_ctx_for, submit_verdict, unified_diff

if TYPE_CHECKING:
    from pathlib import Path


async def test_sonnet_1821_reads_66_hunks_without_tracing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reconstruct run 50689531509's 0/66 shape using the recorded Claude CLI format."""
    ctx = _opencode_ctx(tmp_path)
    diff = "".join(unified_diff(f"src/{i}.py", start=1, count=1) for i in range(66))
    _set_delivered_diff(ctx, diff)
    initial = coverage_section_for_state(ctx.tool_state)
    assert initial is not None
    assert (initial.hunks_covered, initial.hunks_total) == (0, 66)
    content = "\n".join(f"{n}\t{line}" for n, line in enumerate(diff.splitlines(), 1))
    use = _claude_tool_use("r", "Read", {"file_path": _diff_path(ctx)})
    result = _claude_tool_result("r", content, is_error=False)
    _drive_claude([use, use, result, use, result], run_ctx_for(ctx))
    assert len(ctx.tool_state.tool_calls) == 1
    await submit_verdict(ctx, "approve", [])
    record = await run_finalize(ctx, monkeypatch=monkeypatch, real_publish=True)
    assert record.outcome is RunOutcome.passed
    assert record.publish_calls[-1]["packet"].coverage.hunks_covered == 66


def _source_context(tmp_path: Path, *, driver: str):
    """Provide the actual reviewed file, or a local uncommitted scope for display-only Gemini."""
    from mergecraft.mcp.tool_state import primary_repo_state
    from tests.evidence.test_revision_read_credit import _git

    ctx = _opencode_ctx(tmp_path)
    _set_delivered_diff(ctx, unified_diff(_GEMINI_PATH, start=135, count=36))
    repo = primary_repo_state(ctx.tool_state)
    source = tmp_path / _GEMINI_PATH
    source.parent.mkdir()
    source.write_text("".join(f"added {i}\n" for i in range(1, 1423)))
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", _GEMINI_PATH)
    _git(tmp_path, "commit", "-qm", "fixture")
    repo.checkout_sha = None if driver == "gemini" else _git(tmp_path, "rev-parse", "HEAD")
    return ctx


@pytest.mark.parametrize("driver", ["claude", "gemini"])
@pytest.mark.parametrize("status", ["ok", "error", "truncated", "missing", "search"])
def test_only_completed_ranges_count(tmp_path: Path, driver: str, status: str) -> None:
    ctx = _source_context(tmp_path, driver=driver)
    path = _GEMINI_PATH
    if driver == "claude":
        tool = "Grep" if status == "search" else "Read"
        events = [_claude_tool_use("r", tool, {"file_path": path, "limit": 999})]
        end = 169 if status == "truncated" else 170
        text = "\n".join(f"{i}→added {i}" for i in range(135, end + 1))
        if status != "missing":
            events.append(_claude_tool_result("r", text, is_error=status == "error"))
        _drive_claude(events, run_ctx_for(ctx))
    else:
        handle, close = _gemini_stream_event_handler(
            tracer=None, model_id="gemini", tool_state=ctx.tool_state
        )
        acc = StreamSpanAccumulator(agent_name="gemini")
        handle(
            acc,
            {
                "type": "tool_use",
                "tool_id": "r",
                "tool_name": "grep_search" if status == "search" else "read_file",
                "parameters": {"file_path": path},
            },
        )
        end = 169 if status == "truncated" else 170
        if status != "missing":
            handle(
                acc,
                {
                    "type": "tool_result",
                    "tool_id": "r",
                    "status": "error" if status == "error" else "success",
                    "output": f"Read lines 135-{end} of 1422 from {path}",
                },
            )
        close()
    section = coverage_section_for_state(ctx.tool_state)
    assert section is not None
    assert section.complete is (status == "ok")
    assert section.added_lines_read == {"ok": 36, "truncated": 35}.get(status)
    assert bool(ctx.tool_state.tool_calls) is (status in {"ok", "truncated"})


_GEMINI_PATH = "scripts/capture_external_shapes.py"
_GEMINI_RANGE = f"Read lines 135-170 of 1422 from {_GEMINI_PATH}"


@pytest.mark.parametrize(
    ("absolute", "result", "covered"),
    [
        # Gemini CLI 0.70.0 displays nothing for a text file it returned in full.
        (False, {"output": ""}, True),
        (True, {"output": ""}, True),
        # A part of a file is displayed with its path relative to the workspace,
        # whatever spelling the request used.
        (True, {"output": _GEMINI_RANGE}, True),
        # No display at all is not the empty display.
        (False, {}, False),
        (False, {"output": None}, False),
        # A shortened line was not shown in full.
        (False, {"output": f"{_GEMINI_RANGE} (some lines were shortened)"}, False),
        (
            False,
            {"output": f"Read all 1422 lines from {_GEMINI_PATH} (some lines were shortened)"},
            False,
        ),
        # A range of another file, and a path that only ends in the same letters.
        (False, {"output": "Read lines 135-170 of 1422 from scripts/other.py"}, False),
        (False, {"output": "Read lines 135-170 of 1422 from external_shapes.py"}, False),
        (False, {"output": f"Skipped binary file: {_GEMINI_PATH}"}, False),
    ],
)
def test_gemini_display_text_is_read_as_the_cli_writes_it(
    tmp_path: Path, absolute: bool, result: dict[str, object], covered: bool
) -> None:
    from mergecraft.mcp.tool_state import primary_repo_state

    ctx = _source_context(tmp_path, driver="gemini")
    root = primary_repo_state(ctx.tool_state).dir
    requested = f"{root}/{_GEMINI_PATH}" if absolute else _GEMINI_PATH
    handle, close = _gemini_stream_event_handler(
        tracer=None, model_id="gemini", tool_state=ctx.tool_state
    )
    acc = StreamSpanAccumulator(agent_name="gemini")
    handle(
        acc,
        {
            "type": "tool_use",
            "tool_id": "r",
            "tool_name": "read_file",
            "parameters": {"file_path": requested},
        },
    )
    handle(acc, {"type": "tool_result", "tool_id": "r", "status": "success", **result})
    close()

    section = coverage_section_for_state(ctx.tool_state)
    assert section is not None
    assert section.complete is covered
    assert bool(ctx.tool_state.tool_calls) is covered


@pytest.mark.parametrize("transport", ["codex-exec", "opencode", "mcp"])
@pytest.mark.parametrize("end", [169, 170])
def test_other_transports_cover_the_same_returned_lines(
    tmp_path: Path, transport: str, end: int
) -> None:
    """Compare the same boundary against Codex, OpenCode and cloud-accessible MCP."""
    from mergecraft.agents.opencode_tool_parts import record_opencode_part
    from mergecraft.evidence.trajectory import record_driver_exec, record_tool_call
    from tests.review.test_coverage_gate_finalize import _native_read

    ctx = _source_context(tmp_path, driver=transport)
    path = _GEMINI_PATH
    command = f"sed -n '135,{end}p' {path}"
    state = ctx.tool_state
    if transport == "codex-exec":
        record_driver_exec(
            state,
            command=command,
            exit_code=0,
            output="\n".join(f"added {i}" for i in range(135, end + 1)),
        )
    elif transport == "opencode":
        record_opencode_part(state, _native_read(str(tmp_path / path), start=135, end=end)["part"])
    else:
        record_tool_call(
            state,
            tool="shell",
            arguments={"command": command},
            ok=True,
            output="\n".join(f"added {i}" for i in range(135, end + 1)),
        )
    section = coverage_section_for_state(state)
    assert section is not None
    assert section.complete is (end == 170)
    assert section.added_lines_read == end - 134
