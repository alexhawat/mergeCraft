"""Recorded Codex and OpenCode streams drive the real CLI drivers.

The corpus under ``tests/fixtures/recorded`` holds the operator's captures for
both providers.  These tests replay them through the production streaming
entry points, so the parser is checked against shapes the CLIs actually send.
Cases with no recording are labelled "unrecorded" in their test name or
docstring and use the recorded shape only as a carrier.
"""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING, Any

import pytest
from tests.agents.conftest import make_agent_run_context
from tests.support.recorded import load_capture

from mergecraft.agents import codex, opencode
from mergecraft.agents.post_run import finalize_agent_result
from mergecraft.agents.resolution.chain import (
    classify_skip_reason,
    is_retryable_failure,
    may_advance_chain,
)
from mergecraft.mcp.tool_state import TerminalSubmission

if TYPE_CHECKING:
    from pathlib import Path


def _write_stream_cli(root: Path, name: str, lines: tuple[str, ...], code: int) -> str:
    """Write a fake CLI that prints the recorded lines and exits ``code``."""
    path = root / name
    payload = "".join(line + "\n" for line in lines)
    path.write_text(
        f"#!{sys.executable}\nimport sys\nsys.stdout.write({payload!r})\nsys.exit({code})\n",
        encoding="utf-8",
    )
    path.chmod(0o700)
    return str(path)


def _recorded_exit(source: str, scenario: str) -> int:
    code = load_capture(source, scenario).manifest["exit_code"]
    # A truncated capture is cut from the ok run and has no exit code of its
    # own; replay it at the clean exit that made the cut read as success.
    return code if isinstance(code, int) else 0


def _run_recorded_codex(tmp_path: Path, scenario: str, code: int | None = None) -> tuple[Any, Any]:
    capture = load_capture("codex", scenario)
    exit_code = _recorded_exit("codex", scenario) if code is None else code
    cli = _write_stream_cli(
        tmp_path, f"fake-codex-{scenario}-{exit_code}", capture.stdout_lines, exit_code
    )
    ctx = make_agent_run_context(tmp_path, resolved_model="openai/gpt-5.6-sol")
    result = codex._run_codex_streaming(cmd=[cli], ctx=ctx, model="gpt-5.6-sol", prompt="p")
    return result, ctx


def _run_recorded_opencode(
    tmp_path: Path, scenario: str, code: int | None = None
) -> tuple[Any, Any, dict[str, str]]:
    capture = load_capture("opencode", scenario)
    exit_code = _recorded_exit("opencode", scenario) if code is None else code
    cli = _write_stream_cli(
        tmp_path, f"fake-opencode-{scenario}-{exit_code}", capture.stdout_lines, exit_code
    )
    ctx = make_agent_run_context(tmp_path, resolved_model="opencode/big-pickle")
    session: dict[str, str] = {}
    result = opencode._run_opencode_cli_streaming(
        cmd=[cli],
        ctx=ctx,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
        session=session,
    )
    return result, ctx, session


def _accepted_submission() -> TerminalSubmission:
    return TerminalSubmission(
        id="sub-accepted",
        verdict="request_changes",
        summary="The changed path has a blocker.",
        findings=[{"body": "A blocker"}],
        payload_hash="abc",
        submitted_at="2026-11-04T00:00:00+00:00",
        attempt_id=1,
    )


# ── Codex ────────────────────────────────────────────────────────────────────


def test_codex_recorded_ok_surfaces_the_agent_message_output(tmp_path: Path) -> None:
    result, _ = _run_recorded_codex(tmp_path, "ok")

    assert result.success is True
    assert result.error is None
    assert result.output == "OK"


def test_codex_recorded_ok_reports_cached_input_tokens_without_inflating_input(
    tmp_path: Path,
) -> None:
    """``cached_input_tokens`` is a subset of ``input_tokens`` in Codex's usage."""
    events = [json.loads(line) for line in load_capture("codex", "ok").stdout_lines]
    usage = next(event for event in events if event.get("type") == "turn.completed")["usage"]

    result, _ = _run_recorded_codex(tmp_path, "ok")

    assert result.usage is not None
    assert result.usage.input_tokens == usage["input_tokens"]
    assert result.usage.output_tokens == usage["output_tokens"]
    assert result.usage.cache_read_tokens == usage["cached_input_tokens"]


def test_codex_recorded_auth_error_reports_the_final_error(tmp_path: Path) -> None:
    capture = load_capture("codex", "auth_error")
    events = [json.loads(line) for line in capture.stdout_lines]
    final = next(event for event in reversed(events) if event.get("type") == "turn.failed")
    final_message = final["error"]["message"]

    result, _ = _run_recorded_codex(tmp_path, "auth_error")

    assert result.success is False
    assert result.error is not None
    assert final_message in result.error
    assert "Reconnecting... 2/5" not in result.error
    assert result.metadata.get("retryable") is False
    assert result.metadata.get("failover_eligible") is True
    assert is_retryable_failure(result) is False
    assert may_advance_chain(result) is True


def test_codex_recorded_truncated_stream_fails_at_exit_zero(tmp_path: Path) -> None:
    result, _ = _run_recorded_codex(tmp_path, "truncated", code=0)

    assert result.success is False
    assert result.error is not None
    assert "turn.completed" in result.error
    assert result.metadata.get("retryable") is True
    assert may_advance_chain(result) is True


@pytest.mark.asyncio
async def test_codex_truncated_stream_keeps_an_accepted_verdict(tmp_path: Path) -> None:
    ctx = make_agent_run_context(tmp_path, resolved_model="openai/gpt-5.6-sol")
    ctx.tool_state.selected_mode = "Review"
    ctx.tool_state.attempt_id = 1
    ctx.tool_state.terminal_submission = _accepted_submission()
    capture = load_capture("codex", "truncated")
    cli = _write_stream_cli(tmp_path, "fake-codex-accepted", capture.stdout_lines, 0)

    result = codex._run_codex_streaming(cmd=[cli], ctx=ctx, model="gpt-5.6-sol", prompt="p")
    finalized = await finalize_agent_result(ctx, result)

    assert finalized.success is False
    assert finalized.terminal_submission_received is True
    assert finalized.terminal_submission_id == "sub-accepted"
    assert classify_skip_reason(finalized, chain_index=1) is None


# ── OpenCode ─────────────────────────────────────────────────────────────────


def test_opencode_recorded_ok_reports_the_text_and_usage(tmp_path: Path) -> None:
    result, _, _ = _run_recorded_opencode(tmp_path, "ok")

    assert result.success is True
    assert result.error is None
    assert result.output == "OK"
    assert result.usage is not None
    assert result.usage.input_tokens == 3811 + 2560
    assert result.usage.output_tokens == 2 + 8
    assert result.usage.cache_read_tokens == 2560


def test_opencode_recorded_auth_error_status_is_auth_and_failover_eligible(
    tmp_path: Path,
) -> None:
    result, _, _ = _run_recorded_opencode(tmp_path, "auth_error")

    assert result.success is False
    assert result.error is not None
    assert "Invalid credential" in result.error
    assert result.metadata.get("retryable") is False
    assert result.metadata.get("failover_eligible") is True
    assert is_retryable_failure(result) is False
    assert may_advance_chain(result) is True


def test_opencode_recorded_truncated_stream_fails_at_exit_zero(tmp_path: Path) -> None:
    result, _, _ = _run_recorded_opencode(tmp_path, "truncated", code=0)

    assert result.success is False
    assert result.error is not None
    assert "step_finish" in result.error
    assert result.metadata.get("retryable") is True
    assert may_advance_chain(result) is True


@pytest.mark.parametrize("status", [429, 500, 503], ids=["429", "500", "503"])
def test_opencode_unrecorded_error_status_shape_classifies_by_status(
    status: int, tmp_path: Path
) -> None:
    """Unrecorded: no capture holds a 429/5xx in OpenCode's ``error.status`` shape.

    The shape is the recorded 401 carrier with only the status and message
    changed, so the driver must decide from ``error.status`` for the whole
    class, not just the captured 401.
    """
    capture = load_capture("opencode", "auth_error")
    events = [json.loads(line) for line in capture.stdout_lines]
    error = next(event for event in events if event.get("type") == "error")
    error["error"] = {
        "type": error["error"]["type"],
        "message": "request failed",
        "status": status,
    }
    lines = tuple(json.dumps(event) for event in events)
    cli = _write_stream_cli(tmp_path, f"fake-opencode-status-{status}", lines, 1)
    ctx = make_agent_run_context(tmp_path, resolved_model="opencode/big-pickle")

    result = opencode._run_opencode_cli_streaming(
        cmd=[cli],
        ctx=ctx,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
        session={},
    )

    assert result.success is False
    assert result.metadata.get("retryable") is True
    assert is_retryable_failure(result) is True
    assert may_advance_chain(result) is True


def test_opencode_legacy_error_data_string_stays_the_message(tmp_path: Path) -> None:
    """Legacy OpenCode ``error.data`` may be the message string itself."""
    capture = load_capture("opencode", "auth_error")
    events = [json.loads(line) for line in capture.stdout_lines]
    error = next(event for event in events if event.get("type") == "error")
    error["error"] = {"name": "APIError", "data": "rate limited"}
    lines = tuple(json.dumps(event) for event in events)
    cli = _write_stream_cli(tmp_path, "fake-opencode-legacy-data", lines, 1)
    ctx = make_agent_run_context(tmp_path, resolved_model="opencode/big-pickle")

    result = opencode._run_opencode_cli_streaming(
        cmd=[cli],
        ctx=ctx,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
        session={},
    )

    assert result.success is False
    assert result.error == "opencode reported an error: rate limited"
    assert result.metadata.get("retryable") is True


@pytest.mark.asyncio
async def test_opencode_truncated_stream_keeps_an_accepted_verdict(tmp_path: Path) -> None:
    ctx = make_agent_run_context(tmp_path, resolved_model="opencode/big-pickle")
    ctx.tool_state.selected_mode = "Review"
    ctx.tool_state.attempt_id = 1
    ctx.tool_state.terminal_submission = _accepted_submission()
    capture = load_capture("opencode", "truncated")
    cli = _write_stream_cli(tmp_path, "fake-opencode-accepted", capture.stdout_lines, 0)

    result = opencode._run_opencode_cli_streaming(
        cmd=[cli],
        ctx=ctx,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
        session={},
    )
    finalized = await finalize_agent_result(ctx, result)

    assert finalized.success is False
    assert finalized.terminal_submission_received is True
    assert finalized.terminal_submission_id == "sub-accepted"
    assert classify_skip_reason(finalized, chain_index=1) is None
