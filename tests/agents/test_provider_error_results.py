"""A provider result that reports an error is a failed attempt, at any exit code.

Claude's ``result`` event carries ``is_error: true`` and the provider's message;
Gemini ends a failed turn with a ``result`` whose ``status`` is ``error``;
OpenCode puts an ``error`` event on stdout. All three were read as success
whenever the CLI exited 0, and on a non-zero exit the retry decision was made
from stderr alone, so a documented 429 body neither failed the attempt nor
advanced the chain (audit §H3, §H4).

The invalid-key and clean runs of Claude Code, the Gemini CLI, Codex and
OpenCode are the recorded captures under ``tests/fixtures/recorded`` (replayed
at their recorded exit code, and at the other one where the test is about "any
exit code"). Rate-limited runs, error results at exit 0, Gemini's ``error``
event and the legacy OpenCode ``error.data`` shape are not recorded yet: those
streams are written here, in the shapes the drivers assume, until a capture
replaces them. Each harness is driven through its real streaming entry point
with a fake CLI.
"""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING, Any

import pytest
from tests.agents.support_claude_stream import write_claude_cli
from tests.support.recorded import load_capture

from mergecraft.agents import claude, codex, gemini, opencode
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


def _write_json_cli(
    root: Path, name: str, events: list[dict[str, Any]], code: int, stderr: str = ""
) -> str:
    """Write a fake CLI that prints *events* as NDJSON and exits *code*."""
    return _write_lines_cli(root, name, [json.dumps(event) for event in events], code, stderr)


def _write_lines_cli(
    root: Path, name: str, lines: list[str] | tuple[str, ...], code: int, stderr: str = ""
) -> str:
    """Write a fake CLI that prints *lines* (one NDJSON event each) and exits *code*."""
    path = root / name
    payload = "".join(line + "\n" for line in lines)
    path.write_text(
        f"#!{sys.executable}\nimport sys\nsys.stdout.write({payload!r})\n"
        f"sys.stderr.write({stderr!r})\nsys.exit({code})\n",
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


def _run_recorded_opencode(tmp_path: Path, scenario: str, code: int | None = None) -> AgentResult:
    """Replay the recorded OpenCode stream, at its recorded exit code by default."""
    capture = load_capture("opencode", scenario)
    exit_code = _recorded_exit("opencode", scenario) if code is None else code
    cli = _write_lines_cli(tmp_path, "fake-opencode", capture.stdout_lines, exit_code)
    ctx = _ctx(tmp_path, "opencode/big-pickle")
    return opencode._run_opencode_cli_streaming(
        cmd=[cli],
        ctx=ctx,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
        session={},
    )


def _run_claude(tmp_path: Path, body: str, code: int, stderr: str = "") -> AgentResult:
    events = _claude_events(body)
    cli = _write_json_cli(tmp_path, "fake-claude", events, code, stderr)
    ctx = _ctx(tmp_path, "anthropic/claude-opus-4-8")
    return claude._run_claude_once(
        cli=cli,
        prompt="review this diff",
        ctx=ctx,
        mcp_config=str(tmp_path / "mcp.json"),
        session={},
    )


def _run_gemini(
    tmp_path: Path, events: list[dict[str, Any]], code: int, stderr: str = ""
) -> AgentResult:
    cli = _write_json_cli(tmp_path, "fake-gemini", events, code, stderr)
    ctx = _ctx(tmp_path, "google/gemini-2.5-pro")
    return gemini._run_gemini_streaming(
        cmd=[cli], ctx=ctx, model="gemini-2.5-pro", prompt="p", stdin_text="p"
    )


def _run_codex(
    tmp_path: Path, events: list[dict[str, Any]], code: int, stderr: str = ""
) -> AgentResult:
    cli = _write_json_cli(tmp_path, "fake-codex", events, code, stderr)
    ctx = _ctx(tmp_path, "openai/gpt-5.6-sol")
    return codex._run_codex_streaming(cmd=[cli], ctx=ctx, model="gpt-5.6-sol", prompt="p")


def _run_opencode(
    tmp_path: Path, events: list[dict[str, Any]], code: int, stderr: str = ""
) -> AgentResult:
    cli = _write_json_cli(tmp_path, "fake-opencode", events, code, stderr)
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
def test_unclassified_other_error_at_non_zero_does_not_advance(
    harness: str, tmp_path: Path
) -> None:
    """D3 guard: an ``other`` provider error keeps today's non-zero chain rule."""
    message = "unexpected provider failure"
    if harness == "claude":
        result = _run_claude(tmp_path, message, 1)
    elif harness == "gemini":
        result = _run_gemini(
            tmp_path,
            [{"type": "init", "session_id": "g1"}, {"type": "error", "message": message}],
            1,
        )
    else:
        result = _run_opencode(
            tmp_path,
            [
                {"type": "step_start", "sessionID": "o1"},
                {
                    "type": "error",
                    "sessionID": "o1",
                    "error": {"name": "ProviderError", "data": {"message": message}},
                },
            ],
            1,
        )

    assert result.success is False
    assert is_retryable_failure(result) is False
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
        result = _run_recorded_opencode(tmp_path, "ok")

    expected_output = {
        "claude": _recorded_result("claude-code", "ok")["result"],
        "gemini": next(
            event["content"]
            for event in map(json.loads, load_capture("gemini-cli", "ok").stdout_lines)
            if event.get("type") == "message" and event.get("role") == "assistant"
        ),
        "opencode": "OK",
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


# --- W1.2: D1-D4, a provider error at any exit code and by error kind ----------------


def test_codex_turn_failed_at_exit_zero_fails(tmp_path: Path) -> None:
    """D1: Codex's recorded-shape ``turn.failed`` event fails the attempt at exit 0."""
    result = _run_codex(
        tmp_path,
        [
            {"type": "thread.started", "thread_id": "019a2b3c-4d5e-7f60-8a9b-0c1d2e3f4a5b"},
            {"type": "turn.failed", "error": {"message": "Invalid API key"}},
        ],
        0,
    )

    assert result.success is False
    assert "Invalid API key" in (result.error or "")
    assert is_retryable_failure(result) is False
    assert may_advance_chain(result) is True


_CODEX_RETRY_NOTICE = {"type": "error", "message": "Reconnecting... 1/5"}


def test_codex_recovering_from_a_dropped_stream_succeeds(tmp_path: Path) -> None:
    """Codex reports a retry as ``error``; ``turn.completed`` says the retry worked.

    Unrecorded: the operator's captures hold a failed Codex run, not a recovery.
    """
    result = _run_codex(
        tmp_path,
        [
            {"type": "thread.started", "thread_id": "t1"},
            _CODEX_RETRY_NOTICE,
            {"type": "message.completed", "message": {"content": "verdict"}},
            {"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}},
        ],
        0,
    )

    assert result.error is None
    assert result.success is True
    assert result.output == "verdict"


@pytest.mark.parametrize(
    ("events", "code"),
    [
        ([_CODEX_RETRY_NOTICE], 0),
        ([_CODEX_RETRY_NOTICE, {"type": "turn.failed", "error": {"message": "gave up"}}], 0),
        ([{"type": "turn.failed", "error": {"message": "x"}}, {"type": "turn.completed"}], 0),
        ([{"type": "turn.completed"}, _CODEX_RETRY_NOTICE], 0),
        ([_CODEX_RETRY_NOTICE, {"type": "turn.completed"}], 1),
    ],
    ids=["never-completed", "gave-up", "failed-turn-is-final", "error-after-turn", "exit-1"],
)
def test_codex_stays_failed_without_a_completed_recovery(
    tmp_path: Path, events: list[dict[str, Any]], code: int
) -> None:
    result = _run_codex(tmp_path, events, code)

    assert result.success is False
    assert result.error


def test_claude_error_subtype_with_is_error_false_fails(tmp_path: Path) -> None:
    """D4: a ``result`` whose subtype starts with ``error`` fails whatever ``is_error`` says."""
    cli = _write_json_cli(
        tmp_path,
        "fake-claude",
        [
            {"type": "system", "subtype": "init", "session_id": "s1"},
            {
                "type": "result",
                "is_error": False,
                "subtype": "error_during_execution",
                "result": "the turn was stopped",
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        ],
        0,
    )
    ctx = _ctx(tmp_path, "anthropic/claude-opus-4-8")

    result = claude._run_claude_once(
        cli=cli,
        prompt="review this diff",
        ctx=ctx,
        mcp_config=str(tmp_path / "mcp.json"),
        session={},
    )

    assert result.success is False
    assert "the turn was stopped" in (result.error or "")


def test_claude_error_subtype_without_result_text_names_the_subtype(tmp_path: Path) -> None:
    """D4: the subtype is the message when the result text is empty."""
    cli = _write_json_cli(
        tmp_path,
        "fake-claude",
        [
            {"type": "system", "subtype": "init", "session_id": "s1"},
            {
                "type": "result",
                "is_error": False,
                "subtype": "error_max_turns",
                "result": "",
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        ],
        0,
    )
    ctx = _ctx(tmp_path, "anthropic/claude-opus-4-8")

    result = claude._run_claude_once(
        cli=cli,
        prompt="review this diff",
        ctx=ctx,
        mcp_config=str(tmp_path / "mcp.json"),
        session={},
    )

    assert result.success is False
    assert "error_max_turns" in (result.error or "")


_KIND_CASES: dict[str, tuple[str, int | None]] = {
    "auth": ("Invalid API key", 401),
    "rate_limit": ("Too Many Requests", 429),
    "quota": ("You've hit your usage limit.", None),
    "server": ("Internal server error", 503),
    "other": ("unexpected provider failure", None),
}


def _kind_message(kind: str) -> str:
    return _KIND_CASES[kind][0]


def _claude_kind_result(tmp_path: Path, kind: str, code: int) -> AgentResult:
    return _run_claude(tmp_path, _kind_message(kind), code)


def _gemini_kind_result(tmp_path: Path, kind: str, code: int) -> AgentResult:
    return _run_gemini(
        tmp_path,
        [
            {"type": "init", "session_id": "g1"},
            {"type": "error", "message": _kind_message(kind)},
        ],
        code,
    )


def _opencode_kind_result(tmp_path: Path, kind: str, code: int) -> AgentResult:
    _message, status_code = _KIND_CASES[kind]
    data: dict[str, Any] = {"message": _message}
    if status_code is not None:
        data["statusCode"] = status_code
    return _run_opencode(
        tmp_path,
        [
            {"type": "step_start", "sessionID": "o1"},
            {"type": "error", "sessionID": "o1", "error": {"name": "APIError", "data": data}},
        ],
        code,
    )


_HARNESSES = {
    "claude": _claude_kind_result,
    "gemini": _gemini_kind_result,
    "opencode": _opencode_kind_result,
}


@pytest.mark.parametrize("harness", sorted(_HARNESSES))
@pytest.mark.parametrize(
    "code",
    [
        pytest.param(0),
        pytest.param(1),
    ],
)
def test_auth_kind_is_not_retryable_but_failover_eligible_at_either_exit(
    harness: str, code: int, tmp_path: Path
) -> None:
    result = _HARNESSES[harness](tmp_path, "auth", code)

    assert result.success is False
    assert is_retryable_failure(result) is False
    assert result.metadata.get("failover_eligible") is True
    assert may_advance_chain(result) is True


@pytest.mark.parametrize("kind", ["rate_limit", "server"])
@pytest.mark.parametrize("harness", sorted(_HARNESSES))
@pytest.mark.parametrize("code", [0, 1])
def test_rate_limit_and_server_kinds_are_retryable_at_either_exit(
    kind: str, harness: str, code: int, tmp_path: Path
) -> None:
    result = _HARNESSES[harness](tmp_path, kind, code)

    assert result.success is False
    assert result.metadata.get("retryable") is True
    assert is_retryable_failure(result) is True
    assert may_advance_chain(result) is True


@pytest.mark.parametrize("harness", sorted(_HARNESSES))
@pytest.mark.parametrize("code", [0, 1])
def test_quota_kind_is_failover_eligible_not_retryable_at_either_exit(
    harness: str, code: int, tmp_path: Path
) -> None:
    result = _HARNESSES[harness](tmp_path, "quota", code)

    assert result.success is False
    assert result.metadata.get("retryable") is False
    assert result.metadata.get("failover_eligible") is True
    assert is_retryable_failure(result) is False
    assert may_advance_chain(result) is True


@pytest.mark.parametrize("harness", sorted(_HARNESSES))
def test_other_kind_keeps_todays_exit_zero_rule(harness: str, tmp_path: Path) -> None:
    """D3: ``other`` keeps today's ``provider_error_metadata`` rule."""
    at_zero = _HARNESSES[harness](tmp_path, "other", 0)
    at_one = _HARNESSES[harness](tmp_path, "other", 1)

    assert at_zero.success is False
    assert at_one.success is False
    assert may_advance_chain(at_zero) is True
    assert may_advance_chain(at_one) is False


# --- review finding: a nonzero structured provider 404 stays retryable --------------


_STRUCTURED_GENERIC_404 = json.dumps(
    {
        "name": "APIError",
        "data": {"message": "Not Found", "statusCode": 404, "isRetryable": False},
    }
)
_STRUCTURED_UNKNOWN_MODEL_404 = json.dumps(
    {
        "name": "APIError",
        "data": {
            "message": "Not Found: Model 'totally/not-a-real' does not exist",
            "statusCode": 404,
            "isRetryable": False,
        },
    }
)


def _message_error_result(
    harness: str, tmp_path: Path, message: str, code: int, stderr: str = ""
) -> AgentResult:
    if harness == "claude":
        return _run_claude(tmp_path, message, code, stderr)
    if harness == "gemini":
        return _run_gemini(
            tmp_path,
            [{"type": "init", "session_id": "g1"}, {"type": "error", "message": message}],
            code,
            stderr,
        )
    if harness == "opencode":
        return _run_opencode(
            tmp_path,
            [
                {"type": "step_start", "sessionID": "o1"},
                {
                    "type": "error",
                    "sessionID": "o1",
                    "error": {"name": "APIError", "data": {"message": message}},
                },
            ],
            code,
            stderr,
        )
    return _run_codex(
        tmp_path,
        [
            {"type": "thread.started", "thread_id": "019a2b3c-4d5e-7f60-8a9b-0c1d2e3f4a5b"},
            {"type": "turn.failed", "error": {"message": message}},
        ],
        code,
        stderr,
    )


_ALL_MESSAGE_HARNESSES = ("claude", "gemini", "opencode", "codex")


@pytest.mark.parametrize("harness", _ALL_MESSAGE_HARNESSES)
@pytest.mark.parametrize("code", [1, 2])
def test_structured_provider_404_on_nonzero_exit_stays_retryable(
    harness: str, code: int, tmp_path: Path
) -> None:
    """#466 guard: a parsed non-unknown-model HTTP 404 advances the model chain."""
    result = _message_error_result(harness, tmp_path, _STRUCTURED_GENERIC_404, code)

    assert result.success is False
    assert is_retryable_failure(result) is True
    assert may_advance_chain(result) is True


@pytest.mark.parametrize("harness", _ALL_MESSAGE_HARNESSES)
@pytest.mark.parametrize(
    ("body", "advances"),
    [
        ({"statusCode": 429, "message": "try later"}, True),
        ({"statusCode": 503, "message": "try later"}, True),
        ({"name": "APIError", "data": {"statusCode": 500, "message": "try later"}}, True),
        ({"statusCode": 400, "message": "bad request"}, False),
    ],
    ids=["429", "503", "nested-500", "400"],
)
def test_the_status_of_a_json_error_on_stderr_decides_failover(
    harness: str, body: dict[str, Any], advances: bool, tmp_path: Path
) -> None:
    """The reported message is vague, so only the JSON ``statusCode`` on stderr decides."""
    result = _message_error_result(harness, tmp_path, "request failed", 1, json.dumps(body))

    assert result.success is False
    assert is_retryable_failure(result) is advances
    assert may_advance_chain(result) is advances


@pytest.mark.parametrize("harness", _ALL_MESSAGE_HARNESSES)
def test_structured_unknown_model_404_on_nonzero_exit_does_not_advance(
    harness: str, tmp_path: Path
) -> None:
    """Guard the other side: an unknown-model 404 is not retryable."""
    result = _message_error_result(harness, tmp_path, _STRUCTURED_UNKNOWN_MODEL_404, 1)

    assert result.success is False
    assert is_retryable_failure(result) is False
    assert may_advance_chain(result) is False


@pytest.mark.parametrize("code", [1, 2])
def test_opencode_actual_plain_message_404_event_stays_retryable(code: int, tmp_path: Path) -> None:
    """The real OpenCode error shape: plain message + statusCode 404 separately."""
    result = _run_opencode(
        tmp_path,
        [
            {"type": "step_start", "sessionID": "o1"},
            {
                "type": "error",
                "sessionID": "o1",
                "error": {
                    "name": "APIError",
                    "data": {"message": "Not Found", "statusCode": 404, "isRetryable": False},
                },
            },
        ],
        code,
    )

    assert result.success is False
    assert is_retryable_failure(result) is True
    assert may_advance_chain(result) is True


def test_opencode_actual_unknown_model_404_event_does_not_advance(tmp_path: Path) -> None:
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
                        "message": "Not Found: Model 'totally/not-a-real' does not exist",
                        "statusCode": 404,
                        "isRetryable": False,
                    },
                },
            },
        ],
        1,
    )

    assert result.success is False
    assert is_retryable_failure(result) is False
    assert may_advance_chain(result) is False


@pytest.mark.parametrize("code", [1, 2])
def test_opencode_actual_unknown_model_404_billing_words_does_not_advance(
    code: int, tmp_path: Path
) -> None:
    """Plain data.message plus separate statusCode 404 keeps the unknown-model guard."""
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
                        "message": (
                            "Not Found: Model 'totally/not-a-real' does not exist; "
                            "add credits at the portal"
                        ),
                        "statusCode": 404,
                        "isRetryable": False,
                    },
                },
            },
        ],
        code,
    )

    assert result.success is False
    assert result.metadata.get("retryable") is False
    assert is_retryable_failure(result) is False
    assert may_advance_chain(result) is False


_UNKNOWN_MODEL_WITH_BILLING_404 = json.dumps(
    {
        "name": "APIError",
        "data": {
            "message": (
                "Not Found: Model 'totally/not-a-real' does not exist; add credits at the portal"
            ),
            "statusCode": 404,
            "isRetryable": False,
        },
    }
)


@pytest.mark.parametrize("harness", _ALL_MESSAGE_HARNESSES)
def test_unknown_model_404_with_billing_words_does_not_advance(
    harness: str, tmp_path: Path
) -> None:
    """AD466e guard: ``does not exist`` wins over credits/billing prose."""
    result = _message_error_result(harness, tmp_path, _UNKNOWN_MODEL_WITH_BILLING_404, 1)

    assert result.success is False
    assert is_retryable_failure(result) is False
    assert may_advance_chain(result) is False
