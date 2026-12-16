"""A provider error classifies the same way at exit 0 and exit 1, from recordings.

Every input here comes from the recorded corpus under ``tests/fixtures/recorded``
(no inline provider event). The Claude Code ``auth_error`` capture is replayed at
both exit codes through the real driver entry point: the chain decision for one
error kind must not depend on the exit code (D3), and an authentication failure
must be failover-eligible at either exit.

The Gemini CLI ``error_exit0`` capture is a successful turn whose ``tool_result``
carries ``status: "error"`` (a failed tool call, not a provider error). It stays a
success, unmarked, as the K-SAFE guard for a tool-level error in an exit-0 run.
"""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING

import pytest
from tests.agents.conftest import make_agent_run_context
from tests.support.recorded import load_capture

from mergecraft.agents import claude, gemini
from mergecraft.agents.resolution.chain import is_retryable_failure, may_advance_chain
from mergecraft.agents.shared import AgentResult

if TYPE_CHECKING:
    from pathlib import Path


def _write_stream_cli(root: Path, name: str, lines: tuple[str, ...], code: int) -> str:
    """Write a fake CLI that prints the recorded stream lines and exits ``code``."""
    path = root / name
    payload = "".join(line + "\n" for line in lines)
    path.write_text(
        f"#!{sys.executable}\nimport sys\nsys.stdout.write({payload!r})\nsys.exit({code})\n",
        encoding="utf-8",
    )
    path.chmod(0o700)
    return str(path)


def _run_recorded_claude(tmp_path: Path, scenario: str, code: int) -> AgentResult:
    capture = load_capture("claude-code", scenario)
    cli = _write_stream_cli(tmp_path, f"fake-claude-{code}", capture.stdout_lines, code)
    ctx = make_agent_run_context(tmp_path, resolved_model="anthropic/claude-opus-4-8")
    return claude._run_claude_once(
        cli=cli,
        prompt="review this diff",
        ctx=ctx,
        mcp_config=str(tmp_path / "mcp.json"),
        session={},
    )


def _run_recorded_gemini(tmp_path: Path, scenario: str, code: int) -> AgentResult:
    capture = load_capture("gemini-cli", scenario)
    cli = _write_stream_cli(tmp_path, f"fake-gemini-{code}", capture.stdout_lines, code)
    ctx = make_agent_run_context(tmp_path, resolved_model="google/gemini-2.5-pro")
    return gemini._run_gemini_streaming(
        cmd=[cli], ctx=ctx, model="gemini-2.5-pro", prompt="p", stdin_text="p"
    )


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_claude_auth_error_chain_decision_does_not_depend_on_exit_code(tmp_path: Path) -> None:
    at_zero = _run_recorded_claude(tmp_path, "auth_error", 0)
    at_one = _run_recorded_claude(tmp_path, "auth_error", 1)

    assert at_zero.success is False
    assert at_one.success is False
    assert at_zero.metadata.get("retryable") is not True
    assert at_one.metadata.get("retryable") is not True
    assert may_advance_chain(at_zero) is may_advance_chain(at_one)
    assert may_advance_chain(at_zero) is True


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_gemini_auth_error_chain_decision_does_not_depend_on_exit_code(tmp_path: Path) -> None:
    at_zero = _run_recorded_gemini(tmp_path, "auth_error", 0)
    at_one = _run_recorded_gemini(tmp_path, "auth_error", 1)

    assert at_zero.success is False
    assert at_one.success is False
    assert is_retryable_failure(at_zero) is False
    assert is_retryable_failure(at_one) is False
    assert may_advance_chain(at_zero) is may_advance_chain(at_one)
    assert may_advance_chain(at_zero) is True


def test_gemini_recorded_error_exit0_tool_failure_stays_successful(tmp_path: Path) -> None:
    """K-SAFE: the recorded ``error_exit0`` stream has no provider error event."""
    scenario = "error_exit0"
    events = [json.loads(line) for line in load_capture("gemini-cli", scenario).stdout_lines]
    assert any(
        event.get("type") == "tool_result" and event.get("status") == "error" for event in events
    ), "the recorded error_exit0 stream must hold the failed tool_result this guards"
    assert not any(event.get("type") == "error" for event in events), (
        "a provider error event would make this a failed turn"
    )

    result = _run_recorded_gemini(tmp_path, scenario, 0)

    assert result.success is True
    assert result.error is None
    output = next(
        event["content"]
        for event in events
        if event.get("type") == "message" and event.get("role") == "assistant"
    )
    assert result.output == output


def test_recorded_claude_clean_result_still_succeeds(tmp_path: Path) -> None:
    result = _run_recorded_claude(tmp_path, "ok", 0)

    assert result.success is True
    assert result.error is None
