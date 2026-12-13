"""A provider result that reports an error is a failed attempt, at any exit code.

Claude's ``result`` event carries ``is_error: true`` and the provider's message;
Gemini ends a failed turn with a ``result`` whose ``status`` is ``error``;
OpenCode puts an ``error`` event on stdout. All three were read as success
whenever the CLI exited 0, and on a non-zero exit the retry decision was made
from stderr alone, so a documented 429 body neither failed the attempt nor
advanced the chain (audit §H3, §H4).

The invalid-key and clean runs of Claude Code and the Gemini CLI are the
recorded captures under ``tests/fixtures/recorded`` (replayed at their recorded
exit code, and at the other one where the test is about "any exit code").
Rate-limited runs, error results at exit 0, Gemini's ``error`` event and every
OpenCode stream are not recorded yet: those streams are written here, in the
shapes the drivers assume, until a capture replaces them. Each harness is
driven through its real streaming entry point with a fake CLI.
"""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING, Any

import pytest
from tests.agents.support_claude_stream import write_claude_cli
from tests.support.recorded import load_capture

from mergecraft.agents import claude, gemini, opencode
from mergecraft.agents.resolution.chain import is_retryable_failure, may_advance_chain
from mergecraft.agents.shared import AgentResult

if TYPE_CHECKING:
    from pathlib import Path

ANTHROPIC_429 = json.dumps(
    {
        "type": "error",
        "error": {
            "type": "rate_limit_error",
            "message": "Number of request tokens has exceeded your per-minute rate limit",
        },
    }
)
ANTHROPIC_529 = json.dumps(
    {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}
)
GEMINI_RATE_LIMIT = "429 RESOURCE_EXHAUSTED: quota exceeded"


def _ctx(tmp_path: Path, model: str) -> Any:
    from tests.agents.conftest import make_agent_run_context

    return make_agent_run_context(tmp_path, resolved_model=model)


def _write_json_cli(root: Path, name: str, events: list[dict[str, Any]], code: int) -> str:
    """Write a fake CLI that prints *events* as NDJSON and exits *code*."""
    return _write_lines_cli(root, name, [json.dumps(event) for event in events], code)


def _write_lines_cli(root: Path, name: str, lines: list[str] | tuple[str, ...], code: int) -> str:
    """Write a fake CLI that prints *lines* (one NDJSON event each) and exits *code*."""
    path = root / name
    payload = "".join(line + "\n" for line in lines)
    path.write_text(
        f"#!{sys.executable}\nimport sys\nsys.stdout.write({payload!r})\nsys.exit({code})\n",
        encoding="utf-8",
    )
    path.chmod(0o700)
    return str(path)


def _claude_events(result_text: str) -> list[dict[str, Any]]:
    return [
        {"type": "system", "subtype": "init", "session_id": "s1"},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "working"}]}},
        {
            "type": "result",
            "is_error": True,
            "result": result_text,
            "usage": {"input_tokens": 10, "output_tokens": 2},
        },
    ]


def _recorded_exit(source: str, scenario: str) -> int:
    code = load_capture(source, scenario).manifest["exit_code"]
    assert isinstance(code, int)
    return code


def _recorded_result(source: str, scenario: str) -> dict[str, Any]:
    """Return the recorded terminal ``result`` event of ``source``/``scenario``."""
    events = [json.loads(line) for line in load_capture(source, scenario).stdout_lines]
    return next(event for event in events if event.get("type") == "result")


def _run_recorded_claude(tmp_path: Path, scenario: str, code: int | None = None) -> AgentResult:
    """Replay the recorded Claude Code stream, at its recorded exit code by default."""
    capture = load_capture("claude-code", scenario)
    exit_code = _recorded_exit("claude-code", scenario) if code is None else code
    cli = _write_lines_cli(tmp_path, "fake-claude", capture.stdout_lines, exit_code)
    ctx = _ctx(tmp_path, "anthropic/claude-opus-4-8")
    return claude._run_claude_once(
        cli=cli,
        prompt="review this diff",
        ctx=ctx,
        mcp_config=str(tmp_path / "mcp.json"),
        session={},
    )


def _run_recorded_gemini(tmp_path: Path, scenario: str, code: int | None = None) -> AgentResult:
    """Replay the recorded Gemini CLI stream, at its recorded exit code by default."""
    capture = load_capture("gemini-cli", scenario)
    exit_code = _recorded_exit("gemini-cli", scenario) if code is None else code
    cli = _write_lines_cli(tmp_path, "fake-gemini", capture.stdout_lines, exit_code)
    ctx = _ctx(tmp_path, "google/gemini-2.5-pro")
    return gemini._run_gemini_streaming(
        cmd=[cli], ctx=ctx, model="gemini-2.5-pro", prompt="p", stdin_text="p"
    )


def _run_claude(tmp_path: Path, body: str, code: int) -> AgentResult:
    events = _claude_events(body)
    cli = _write_json_cli(tmp_path, "fake-claude", events, code)
    ctx = _ctx(tmp_path, "anthropic/claude-opus-4-8")
    return claude._run_claude_once(
        cli=cli,
        prompt="review this diff",
        ctx=ctx,
        mcp_config=str(tmp_path / "mcp.json"),
        session={},
    )


def _run_gemini(tmp_path: Path, events: list[dict[str, Any]], code: int) -> AgentResult:
    cli = _write_json_cli(tmp_path, "fake-gemini", events, code)
    ctx = _ctx(tmp_path, "google/gemini-2.5-pro")
    return gemini._run_gemini_streaming(
        cmd=[cli], ctx=ctx, model="gemini-2.5-pro", prompt="p", stdin_text="p"
    )


def _run_opencode(tmp_path: Path, events: list[dict[str, Any]], code: int) -> AgentResult:
    cli = _write_json_cli(tmp_path, "fake-opencode", events, code)
    ctx = _ctx(tmp_path, "opencode/big-pickle")
    return opencode._run_opencode_cli_streaming(
        cmd=[cli],
        ctx=ctx,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
        session={},
    )


def _error_result(harness: str, tmp_path: Path, code: int) -> AgentResult:
    if harness == "claude":
        return _run_claude(tmp_path, ANTHROPIC_429, code)
    if harness == "gemini":
        return _run_gemini(
            tmp_path,
            [{"type": "init", "session_id": "g1"}, {"type": "error", "message": GEMINI_RATE_LIMIT}],
            code,
        )
    return _run_opencode(
        tmp_path,
        [
            {"type": "step_start", "sessionID": "o1"},
            {
                "type": "error",
                "sessionID": "o1",
                "error": {
                    "name": "APIError",
                    "data": {
                        "message": "Rate limit exceeded",
                        "statusCode": 429,
                        "isRetryable": True,
                    },
                },
            },
        ],
        code,
    )


@pytest.mark.parametrize("harness", ["claude", "gemini", "opencode"])
@pytest.mark.parametrize("code", [0, 1])
def test_error_result_is_a_failed_attempt(harness: str, code: int, tmp_path: Path) -> None:
    """A stream error fails the attempt whatever the exit code."""
    result = _error_result(harness, tmp_path, code)

    assert result.success is False, f"{harness} exit {code} reported success on an error stream"
    assert result.error is not None
    assert result.error.startswith(f"{harness} reported an error:"), result.error


def test_claude_error_result_keeps_the_provider_message_and_usage(tmp_path: Path) -> None:
    """The provider's own message is the error, and the attempt's tokens are kept."""
    recorded = _recorded_result("claude-code", "auth_error")

    result = _run_recorded_claude(tmp_path, "auth_error")

    assert result.success is False
    assert recorded["result"] in (result.error or "")
    assert result.usage is not None
    assert result.usage.input_tokens == recorded["usage"]["input_tokens"]
    assert result.usage.output_tokens == recorded["usage"]["output_tokens"]


@pytest.mark.parametrize("harness", ["claude", "gemini", "opencode"])
def test_exit_zero_error_result_still_falls_back(harness: str, tmp_path: Path) -> None:
    """An error the CLI reported while exiting 0 hands the review to the next entry.

    The CLI finished its turn without a usable review, so re-running this entry
    cannot help; before the error result was a failure this path advanced. The
    chain must keep advancing, or a turn-budget error ends the run instead of
    trying the next model.
    """
    result = _error_result(harness, tmp_path, 0)

    assert result.success is False
    assert may_advance_chain(result) is True


@pytest.mark.parametrize("harness", ["claude", "gemini", "opencode"])
def test_non_zero_terminal_error_does_not_advance(harness: str, tmp_path: Path) -> None:
    """Guard: a non-retryable failure at a non-zero exit keeps the old chain rule."""
    if harness == "claude":
        result = _run_recorded_claude(tmp_path, "auth_error")
    elif harness == "gemini":
        result = _run_recorded_gemini(tmp_path, "auth_error")
    else:
        result = _run_opencode(
            tmp_path,
            [
                {"type": "step_start", "sessionID": "o1"},
                {
                    "type": "error",
                    "sessionID": "o1",
                    "error": {
                        "name": "ProviderAuthError",
                        "data": {
                            "message": "Unauthorized",
                            "statusCode": 401,
                            "isRetryable": False,
                        },
                    },
                },
            ],
            1,
        )

    assert result.success is False
    assert may_advance_chain(result) is False


@pytest.mark.parametrize(
    ("body", "harness"),
    [
        (ANTHROPIC_429, "claude"),
        (ANTHROPIC_529, "claude"),
        (GEMINI_RATE_LIMIT, "gemini"),
    ],
)
@pytest.mark.parametrize("code", [0, 1])
def test_rate_limit_error_is_retryable(body: str, harness: str, code: int, tmp_path: Path) -> None:
    """A 429 or 529 in the provider's message advances the model chain."""
    if harness == "claude":
        result = _run_claude(tmp_path, body, code)
    else:
        result = _run_gemini(
            tmp_path,
            [{"type": "init", "session_id": "g1"}, {"type": "error", "message": body}],
            code,
        )

    assert result.success is False
    assert is_retryable_failure(result) is True
    assert may_advance_chain(result) is True


@pytest.mark.parametrize(
    "code",
    [
        pytest.param(0),
        pytest.param(1),
    ],
)
def test_opencode_rate_limit_is_retryable(code: int, tmp_path: Path) -> None:
    """OpenCode's ``statusCode``/``isRetryable`` decide, and its message is the error."""
    result = _error_result("opencode", tmp_path, code)

    assert result.success is False
    assert "Rate limit exceeded" in (result.error or "")
    assert is_retryable_failure(result) is True
    assert may_advance_chain(result) is True


def test_opencode_503_with_is_retryable_is_retryable(tmp_path: Path) -> None:
    """A 503 the CLI marks retryable is retried even when the prose lacks a needle."""
    result = _run_opencode(
        tmp_path,
        [
            {"type": "step_start", "sessionID": "o1"},
            {
                "type": "error",
                "sessionID": "o1",
                "error": {
                    "name": "APIError",
                    "data": {
                        "message": "upstream went away",
                        "statusCode": 503,
                        "isRetryable": True,
                    },
                },
            },
        ],
        1,
    )

    assert result.success is False
    assert is_retryable_failure(result) is True


@pytest.mark.parametrize(
    ("harness", "code"),
    [
        # The recorded invalid-key streams, replayed at exit 0 and at exit 1:
        # at exit 0 the error result was read as success; at a non-zero exit
        # the refusal already reached the chain, so that half is
        # characterisation.
        pytest.param("claude", 0),
        pytest.param("gemini", 0),
        pytest.param("opencode", 0),
        pytest.param("claude", 1),
        pytest.param("gemini", 1),
        pytest.param("opencode", 1),
    ],
)
def test_auth_error_is_not_retryable(harness: str, code: int, tmp_path: Path) -> None:
    """An auth refusal is the answer, not a reason to try the next rung."""
    if harness == "claude":
        result = _run_recorded_claude(tmp_path, "auth_error", code)
    elif harness == "gemini":
        result = _run_recorded_gemini(tmp_path, "auth_error", code)
    else:
        result = _run_opencode(
            tmp_path,
            [
                {"type": "step_start", "sessionID": "o1"},
                {
                    "type": "error",
                    "sessionID": "o1",
                    "error": {
                        "name": "ProviderAuthError",
                        "data": {
                            "message": "Unauthorized",
                            "statusCode": 401,
                            "isRetryable": False,
                        },
                    },
                },
            ],
            code,
        )

    assert result.success is False
    assert result.metadata.get("retryable") is not True


@pytest.mark.parametrize("harness", ["claude", "gemini", "opencode"])
def test_clean_result_still_succeeds(harness: str, tmp_path: Path) -> None:
    """Characterisation: a stream with no error event is still a success at exit 0."""
    if harness == "claude":
        result = _run_recorded_claude(tmp_path, "ok")
    elif harness == "gemini":
        result = _run_recorded_gemini(tmp_path, "ok")
    else:
        result = _run_opencode(
            tmp_path,
            [
                {"type": "step_start", "sessionID": "o1"},
                {"type": "text", "sessionID": "o1", "part": {"text": "All good."}},
            ],
            0,
        )

    expected_output = {
        "claude": _recorded_result("claude-code", "ok")["result"],
        "gemini": next(
            event["content"]
            for event in map(json.loads, load_capture("gemini-cli", "ok").stdout_lines)
            if event.get("type") == "message" and event.get("role") == "assistant"
        ),
        "opencode": "All good.",
    }
    assert result.success is True
    assert result.error is None
    assert result.output == expected_output[harness]


def test_gemini_warning_severity_is_not_a_failure(tmp_path: Path) -> None:
    """A diagnostic event whose severity is not ``error`` is ignored."""
    result = _run_gemini(
        tmp_path,
        [
            {"type": "init", "session_id": "g1"},
            {
                "type": "error",
                "severity": "warning",
                "message": "the model ignored a tool hint",
            },
            {"type": "message", "role": "assistant", "content": "All good."},
        ],
        0,
    )

    assert result.success is True
    assert result.error is None


def test_claude_zero_event_diagnostics_unchanged(tmp_path: Path) -> None:
    """Characterisation: exit 0 with no events keeps its distinct diagnostic."""
    cli = write_claude_cli(tmp_path, stdout="", returncode=0)
    ctx = _ctx(tmp_path, "anthropic/claude-opus-4-8")

    result = claude._run_claude_once(
        cli=cli,
        prompt="review this diff",
        ctx=ctx,
        mcp_config=str(tmp_path / "mcp.json"),
        session={},
    )

    assert result.success is False
    assert result.error is not None
    assert "exited 0" in result.error
    assert "no stderr output" in result.error
