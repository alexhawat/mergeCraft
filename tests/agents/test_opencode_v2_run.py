"""OpenCode 2.x runs through ``opencode run``, because its server API moved.

2.x answers the 1.x ``POST /session`` with 405 (its routes live under
``/api/session``). Its ``run`` command keeps the JSON event stream and resumes
a session by id, so the driver detects the major version and, on 2.x, runs
each turn through ``opencode run --standalone``.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import replace
from datetime import datetime
from io import StringIO
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import Mock

import httpx
import pytest
from tests.agents.conftest import make_agent_run_context

from mergecraft.agents import cli_runner
from mergecraft.agents import opencode as oc
from mergecraft.agents._stream_consumer import StreamSpanAccumulator
from mergecraft.agents.curated_model_catalog import cost_summary_from_usage_entries
from mergecraft.agents.shared import AgentResult, ResolvedInstructions, merge_agent_usage
from mergecraft.mcp.tool_state import TerminalSubmission
from mergecraft.utils.agent_resolve import FallbackReason, _classify_skip_reason

if TYPE_CHECKING:
    from _pytest.monkeypatch import MonkeyPatch

    from mergecraft.utils.run_bounds import BudgetTracker


@pytest.fixture(autouse=True)
def _fresh_version_cache(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setattr(oc, "_OPENCODE_MAJOR_CACHE", {})


# ── version detection ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("printed", "expected"),
    [("opencode v2.0.29\n", 2), ("1.18.30\n", 1), ("no version here", None)],
)
def test_major_version_is_read_from_the_cli(
    monkeypatch: MonkeyPatch, printed: str, expected: int | None
) -> None:
    calls: list[list[str]] = []

    def _spawn(cmd: list[str], **kwargs: Any) -> Any:
        calls.append(cmd)
        process = Mock()
        process.communicate.return_value = (printed, "")
        return process

    monkeypatch.setattr(oc, "spawn_agent_cli", _spawn)

    assert oc._opencode_major_version("/bin/opencode") == expected
    assert oc._opencode_major_version("/bin/opencode") == expected
    assert calls == [["/bin/opencode", "--version"]], "the version is read once per binary"


def test_an_unrunnable_cli_reads_as_no_version(monkeypatch: MonkeyPatch) -> None:
    def _run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise OSError("no such file")

    monkeypatch.setattr(oc, "spawn_agent_cli", _run)

    assert oc._opencode_major_version("/missing/opencode") is None


# ── routing ───────────────────────────────────────────────────────────────────


async def test_run_takes_the_run_path_on_2x_and_never_boots_a_server(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: "/usr/bin/opencode")
    monkeypatch.setattr(oc, "_opencode_major_version", lambda _cli: 2)

    def _boot(**kwargs: object) -> Any:
        raise AssertionError("2.x must not boot the 1.x server")

    monkeypatch.setattr(oc, "_boot_opencode_server", _boot)

    async def _v2(*, cli: str, ctx: Any, env: dict[str, str], model: str | None) -> AgentResult:
        return AgentResult(success=True, output="v2 output")

    monkeypatch.setattr(oc, "_run_v2", _v2)

    result = await oc._run(make_agent_run_context(tmp_path, resolved_model=None))

    assert result.success is True
    assert result.output == "v2 output"


# ── the 2.x run path ──────────────────────────────────────────────────────────


def _streaming_recorder(calls: list[list[str]], *, session_id: str = "ses_1") -> Any:
    def _fake(
        *, cmd: list[str], ctx: Any, env: dict[str, str], session: dict[str, str]
    ) -> AgentResult:
        calls.append(cmd)
        session.setdefault("id", session_id)
        return AgentResult(success=True, output="ok")

    return _fake


async def test_v2_runs_standalone_with_json_output_and_the_model(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(oc, "_run_opencode_cli_streaming", _streaming_recorder(calls))

    async def _no_retry(ctx: Any, *, initial: AgentResult, resume: Any) -> AgentResult:
        return initial

    monkeypatch.setattr(oc, "run_post_run_retry_loop", _no_retry)

    async def _finalize(ctx: Any, result: AgentResult) -> AgentResult:
        return result

    monkeypatch.setattr(oc, "finalize_agent_result", _finalize)
    ctx = replace(
        make_agent_run_context(tmp_path, resolved_model="nous/tencent/hy3"),
        instructions=ResolvedInstructions(system="SYSTEM", user="USER"),
    )

    await oc._run_v2(cli="/bin/opencode", ctx=ctx, env={}, model="nous/tencent/hy3")

    (cmd,) = calls
    assert cmd[:7] == [
        "/bin/opencode",
        "run",
        "--standalone",
        "--format",
        "json",
        "--title",
        "mergecraft",
    ]
    assert cmd[cmd.index("--model") + 1] == "nous/tencent/hy3"
    assert cmd[-1] == "SYSTEM\n\nUSER"
    assert "--session" not in cmd


async def test_v2_follow_ups_resume_the_same_session(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(oc, "_run_opencode_cli_streaming", _streaming_recorder(calls))

    async def _one_retry(ctx: Any, *, initial: AgentResult, resume: Any) -> AgentResult:
        return await resume("submit your verdict")

    monkeypatch.setattr(oc, "run_post_run_retry_loop", _one_retry)

    async def _finalize(ctx: Any, result: AgentResult) -> AgentResult:
        return result

    monkeypatch.setattr(oc, "finalize_agent_result", _finalize)

    await oc._run_v2(
        cli="/bin/opencode",
        ctx=make_agent_run_context(tmp_path, resolved_model=None),
        env={},
        model=None,
    )

    assert len(calls) == 2
    follow_up = calls[1]
    assert follow_up[follow_up.index("--session") + 1] == "ses_1"
    assert follow_up[-1] == "submit your verdict"


def _read(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")


async def test_v2_sends_a_prompt_longer_than_one_argv_string_as_a_file(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(oc, "_run_opencode_cli_streaming", _streaming_recorder(calls))
    monkeypatch.setattr(oc, "_OPENCODE_ARGV_PROMPT_LIMIT", 10)

    async def _no_retry(ctx: Any, *, initial: AgentResult, resume: Any) -> AgentResult:
        return initial

    monkeypatch.setattr(oc, "run_post_run_retry_loop", _no_retry)

    async def _finalize(ctx: Any, result: AgentResult) -> AgentResult:
        return result

    monkeypatch.setattr(oc, "finalize_agent_result", _finalize)

    await oc._run_v2(
        cli="/bin/opencode",
        ctx=make_agent_run_context(tmp_path, resolved_model=None),
        env={},
        model=None,
    )

    (cmd,) = calls
    attached = cmd[cmd.index("--file") + 1]
    assert _read(attached) == "review this diff"
    assert "review this diff" not in cmd


async def test_v2_initial_failure_is_returned_without_a_follow_up(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    def _fail(**kwargs: Any) -> AgentResult:
        return AgentResult(success=False, error="provider down")

    monkeypatch.setattr(oc, "_run_opencode_cli_streaming", _fail)

    result = await oc._run_v2(
        cli="/bin/opencode",
        ctx=make_agent_run_context(tmp_path, resolved_model=None),
        env={},
        model=None,
    )

    assert result.success is False
    assert result.error == "provider down"


# ── the 2.x event stream ─────────────────────────────────────────────────────


def test_the_handler_records_the_session_text_and_error() -> None:
    session: dict[str, str] = {}
    handle = oc._session_event_handler(session)
    accumulator = StreamSpanAccumulator(agent_name="opencode")

    handle(accumulator, {"type": "step_start", "sessionID": "ses_9", "part": {}})
    handle(accumulator, {"type": "text", "sessionID": "ses_9", "part": {"text": "pi"}})
    handle(accumulator, {"type": "text", "sessionID": "ses_9", "part": {"text": "ng"}})
    handle(
        accumulator, {"type": "error", "sessionID": "ses_9", "error": {"message": "rate limited"}}
    )

    assert session == {"id": "ses_9", "error": "rate limited"}
    assert accumulator.final_output == "ping"


class _Proc:
    def __init__(self, stdout: str, returncode: int) -> None:
        self.stdout = stdout.splitlines(keepends=True)
        self.stderr: Any = _Text("")
        self.returncode = returncode
        self.pid = 777_123

    def poll(self) -> int:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode


class _Text:
    def __init__(self, text: str) -> None:
        self._text = text

    def read(self) -> str:
        return self._text

    def __iter__(self) -> Any:
        return iter(self._text.splitlines(keepends=True))

    def readline(self) -> str:
        return ""


@pytest.mark.parametrize("major", [1, 2], ids=["cli-fallback", "v2"])
@pytest.mark.parametrize(
    "submission_state", ["accepted", "missing", "stale", "conflicting", "invalid"]
)
async def test_failed_cli_finalizes_the_recorded_verdict(
    tmp_path: Path, monkeypatch: MonkeyPatch, major: int, submission_state: str
) -> None:
    """A non-zero CLI exit retains only a valid verdict from this attempt."""
    ctx = make_agent_run_context(tmp_path, resolved_model=None)
    ctx.tool_state.selected_mode = "Review"
    ctx.tool_state.attempt_id = 1
    monkeypatch.setattr(shutil, "which", lambda _name: "/usr/bin/opencode")
    monkeypatch.setattr(oc, "_opencode_major_version", lambda _cli: major)

    def _boot(**kwargs: Any) -> Any:
        raise OSError("serve unavailable")

    monkeypatch.setattr(oc, "_boot_opencode_server", _boot)
    calls: list[list[str]] = []

    def _spawn(cmd: list[str], **kwargs: Any) -> _Proc:
        calls.append(cmd)
        if submission_state != "missing":
            ctx.tool_state.terminal_submission = TerminalSubmission(
                id="sub-before-exit",
                verdict="request_changes",
                summary="The changed path has a blocker.",
                findings=[] if submission_state == "invalid" else [{"body": "A blocker"}],
                payload_hash="abc",
                submitted_at="2026-11-04T00:00:00+00:00",
                attempt_id=0 if submission_state == "stale" else 1,
            )
        ctx.tool_state.terminal_submission_conflict = submission_state == "conflicting"
        process = _Proc(
            json.dumps({"type": "step_finish", "part": {"tokens": {"input": 90, "output": 12}}}),
            1,
        )
        process.stderr = StringIO("rate limit exceeded")
        return process

    monkeypatch.setattr(cli_runner, "spawn_agent_cli", _spawn)

    result = await oc._run(ctx)

    assert len(calls) == 1, "a failed CLI turn must not resume the review"
    assert ("--standalone" in calls[0]) is (major == 2)
    assert result.success is False
    assert result.error == "rate limit exceeded"
    assert result.metadata["retryable"] is True
    assert result.usage is not None
    assert result.usage.input_tokens == 90
    assert result.usage.output_tokens == 12
    accepted = submission_state == "accepted"
    assert result.terminal_submission_received is accepted
    assert result.terminal_submission_id == ("sub-before-exit" if accepted else None)
    expected_attempt = {"missing": None, "stale": 0}.get(submission_state, 1)
    assert result.diagnostics.get("attempt_id") == expected_attempt
    expected_reason = (
        None
        if accepted
        else (
            FallbackReason.stale_attempt
            if submission_state == "stale"
            else FallbackReason.provider_error
        )
    )
    assert _classify_skip_reason(result, chain_index=1) is expected_reason


async def _run_with_http_timeout(
    tmp_path: Path, monkeypatch: MonkeyPatch, submission_state: str
) -> AgentResult:
    """Run one server turn that records ``submission_state`` and then times out."""
    ctx = make_agent_run_context(tmp_path, resolved_model=None)
    ctx.tool_state.selected_mode = "Review"
    ctx.tool_state.attempt_id = 1
    tracked = tmp_path / "README.md"
    tracked.write_text("clean\n", encoding="utf-8")
    monkeypatch.setattr(shutil, "which", lambda _name: "/usr/bin/opencode")
    monkeypatch.setattr(oc, "_opencode_major_version", lambda _cli: 1)
    handle = Mock(spec=oc._ServerHandle, base_url="http://127.0.0.1:9999")
    handle.recent_output.return_value = "provider response stalled"
    monkeypatch.setattr(oc, "_boot_opencode_server", lambda **kwargs: handle)
    requests: list[str] = []

    def _respond(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        if request.url.path == "/session":
            return httpx.Response(200, json={"id": "ses_timeout"})
        assert request.url.path == "/session/ses_timeout/message"
        if submission_state != "missing":
            ctx.tool_state.terminal_submission = TerminalSubmission(
                id="sub-before-timeout",
                verdict="request_changes",
                summary="The changed path has a blocker.",
                findings=[{"body": "A blocker"}],
                payload_hash="abc",
                submitted_at="2026-11-04T00:00:00+00:00",
                attempt_id=0 if submission_state == "stale" else 1,
            )
        if submission_state == "tampered":
            tracked.write_text("changed during review\n", encoding="utf-8")
        raise httpx.ReadTimeout("timed out reading response", request=request)

    client_type = httpx.AsyncClient
    transport = httpx.MockTransport(_respond)
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kwargs: client_type(transport=transport, **kwargs)
    )

    result = await oc._run(ctx)

    assert requests == ["/session", "/session/ses_timeout/message"]
    handle.close.assert_called_once_with()
    assert result.success is False
    return result


async def test_http_timeout_keeps_no_verdict_when_integrity_fails(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    result = await _run_with_http_timeout(tmp_path, monkeypatch, "tampered")

    assert "checkout integrity failure" in (result.error or "")
    assert result.terminal_submission_received is False
    assert result.terminal_submission_id is None
    assert _classify_skip_reason(result, chain_index=1) is not None


@pytest.mark.parametrize("submission_state", ["accepted", "missing", "stale"])
async def test_http_timeout_finalizes_the_recorded_verdict(
    tmp_path: Path, monkeypatch: MonkeyPatch, submission_state: str
) -> None:
    """A timeout after submission preserves a valid verdict from this attempt."""
    result = await _run_with_http_timeout(tmp_path, monkeypatch, submission_state)

    accepted = submission_state == "accepted"
    assert result.terminal_submission_received is accepted
    assert result.terminal_submission_id == ("sub-before-timeout" if accepted else None)
    assert result.error == (
        "opencode provider request timed out: timed out reading response\n\n"
        "recent opencode serve output:\nprovider response stalled"
    )
    assert result.metadata["retryable"] is True
    expected_attempt = {"missing": None, "stale": 0}.get(submission_state, 1)
    assert result.diagnostics.get("attempt_id") == expected_attempt
    expected_reason = (
        None
        if accepted
        else (
            FallbackReason.stale_attempt if submission_state == "stale" else FallbackReason.timeout
        )
    )
    assert _classify_skip_reason(result, chain_index=1) is expected_reason


def test_a_2x_turn_records_token_usage_from_step_finish(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """#801: the 2.x stream reports tokens per step; the run record must show them.

    Without this the review record had no ``Tokens:`` or ``Cost:`` line for an
    OpenCode Go run, because the CLI result carried no usage at all.
    """
    stdout = (
        json.dumps({"type": "text", "sessionID": "ses_9", "part": {"text": "ok"}})
        + "\n"
        + json.dumps(
            {
                "type": "step_finish",
                "sessionID": "ses_9",
                "part": {
                    "type": "step-finish",
                    "reason": "stop",
                    "cost": 0.0021,
                    "tokens": {
                        "input": 1200,
                        "output": 34,
                        "reasoning": 7,
                        "cache": {"read": 300, "write": 10},
                    },
                },
            }
        )
        + "\n"
    )
    monkeypatch.setattr(cli_runner, "spawn_agent_cli", lambda cmd, **kwargs: _Proc(stdout, 0))

    result = oc._run_opencode_cli_streaming(
        cmd=["opencode"],
        ctx=make_agent_run_context(tmp_path, resolved_model=None),
        env={},
        session={},
    )

    assert result.success is True
    usage = result.usage
    assert usage is not None, "a stream that reports tokens must carry usage"
    # Disjoint counters: prompt = input + cache.read + cache.write; completion =
    # output + reasoning, which is how the pinned CLI totals and bills them.
    assert usage.input_tokens == 1200 + 300 + 10
    assert usage.output_tokens == 34 + 7
    assert usage.cache_read_tokens == 300
    assert usage.cache_write_tokens == 10
    assert usage.cost_usd == pytest.approx(0.0021)


def test_a_2x_turn_sums_the_tokens_of_every_step(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    def _step(tokens_in: int, tokens_out: int) -> str:
        return json.dumps(
            {
                "type": "step_finish",
                "sessionID": "ses_9",
                "part": {"tokens": {"input": tokens_in, "output": tokens_out}},
            }
        )

    stdout = "\n".join([_step(100, 5), _step(250, 8)]) + "\n"
    monkeypatch.setattr(cli_runner, "spawn_agent_cli", lambda cmd, **kwargs: _Proc(stdout, 0))

    result = oc._run_opencode_cli_streaming(
        cmd=["opencode"],
        ctx=make_agent_run_context(tmp_path, resolved_model=None),
        env={},
        session={},
    )

    assert result.usage is not None
    assert result.usage.input_tokens == 350
    assert result.usage.output_tokens == 13


def test_a_2x_turn_without_reported_tokens_carries_no_usage(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    stdout = (
        json.dumps({"type": "text", "sessionID": "ses_9", "part": {"text": "ok"}})
        + "\n"
        + json.dumps({"type": "step_finish", "sessionID": "ses_9", "part": {}})
        + "\n"
    )
    monkeypatch.setattr(cli_runner, "spawn_agent_cli", lambda cmd, **kwargs: _Proc(stdout, 0))

    result = oc._run_opencode_cli_streaming(
        cmd=["opencode"],
        ctx=make_agent_run_context(tmp_path, resolved_model=None),
        env={},
        session={},
    )

    assert result.success is True
    assert result.usage is None, "no reported tokens must not invent a usage row"


def test_a_zero_cost_step_is_priced_from_the_catalog(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """OpenCode emits ``cost: 0`` when it cannot price a model — that is unknown, not free."""
    stdout = (
        json.dumps(
            {
                "type": "step_finish",
                "sessionID": "ses_9",
                "part": {
                    "cost": 0,
                    "tokens": {"input": 500_000, "output": 2_000, "cache": {}},
                },
            }
        )
        + "\n"
    )
    monkeypatch.setattr(cli_runner, "spawn_agent_cli", lambda cmd, **kwargs: _Proc(stdout, 0))

    result = oc._run_opencode_cli_streaming(
        cmd=["opencode"],
        ctx=make_agent_run_context(tmp_path, resolved_model="paperinstruments/ultramarine-1-flash"),
        env={},
        session={},
    )

    assert result.usage is not None
    assert result.usage.cost_usd is not None
    assert result.usage.cost_usd > 0, "a zero cost must fall back to the catalog price"


@pytest.mark.parametrize("session", [None, {}])
@pytest.mark.parametrize("returncode", [0, 1])
def test_go_fills_each_missing_step_cost_and_preserves_reported_cost(
    tmp_path: Path, monkeypatch: MonkeyPatch, session: Any, returncode: int
) -> None:
    """A mixed-cost stream crosses a price boundary and can finish in failure."""
    steps = []
    for hour, cost in [(0, None), (1, 0), (2, 0.11)]:
        steps.append(
            json.dumps(
                {
                    "type": "step_finish",
                    "timestamp": datetime.fromisoformat(
                        f"2026-11-02T0{hour}:00:00+00:00"
                    ).timestamp()
                    * 1000,
                    "part": {
                        "cost": cost,
                        "tokens": {
                            "input": 1_000_000,
                            "output": 500_000,
                            "reasoning": 500_000,
                            "cache": {"read": 1_000_000, "write": 0},
                        },
                    },
                }
            )
        )
    monkeypatch.setattr(
        cli_runner, "spawn_agent_cli", lambda cmd, **kwargs: _Proc("\n".join(steps), returncode)
    )
    result = oc._run_opencode_cli_streaming(
        cmd=["opencode"],
        ctx=make_agent_run_context(tmp_path, resolved_model="opencode-go/deepseek-v4.1-flash"),
        env={},
        session=session,
    )
    assert result.success is (returncode == 0)
    assert result.usage is not None
    assert result.usage.input_tokens == 6_000_000
    assert result.usage.output_tokens == 3_000_000
    assert result.usage.cost_usd == pytest.approx(0.753 + 1.506 + 0.11)
    # Follow-up turns and publication must not erase the estimate qualification.
    copied = merge_agent_usage(None, result.usage)
    combined = merge_agent_usage(copied, result.usage)
    assert combined is not None
    assert cost_summary_from_usage_entries([combined]) == (
        "$4.7380 (includes estimated OpenCode Go usage value; subscription billed separately)"
    )


def test_reported_go_cost_is_not_recomputed() -> None:
    """The working #1013 case stays provider-reported, with no estimate label."""
    accumulator = StreamSpanAccumulator(agent_name="opencode")
    handler = oc._session_event_handler({}, model="opencode-go/deepseek-v4.1-flash")
    handler(
        accumulator,
        {
            "type": "step_finish",
            "part": {"cost": 0.11, "tokens": {"input": 11_870_631, "output": 61_422}},
        },
    )
    usage = accumulator.to_usage()
    assert usage is not None
    assert usage.cost_usd == 0.11
    assert cost_summary_from_usage_entries([usage]) == (
        "$0.1100 (includes OpenCode Go usage value; subscription billed separately)"
    )


def test_the_no_session_handler_also_records_usage() -> None:
    """A run without a session id still reports tokens; the handler must keep them."""
    handle = oc._bash_only_handler(None)
    accumulator = StreamSpanAccumulator(agent_name="opencode")

    handle(
        accumulator,
        {
            "type": "step_finish",
            "part": {"tokens": {"input": 40, "output": 2, "cache": {"read": 5}}},
        },
    )

    usage = accumulator.to_usage()
    assert usage is not None
    assert usage.input_tokens == 45
    assert usage.output_tokens == 2


def test_a_failed_2x_turn_still_reports_the_tokens_it_burned(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """The attempt that escalates to the next model still spent tokens."""
    stdout = (
        json.dumps(
            {
                "type": "step_finish",
                "part": {"tokens": {"input": 900, "output": 12, "cache": {"read": 100}}},
            }
        )
        + "\n"
    )
    monkeypatch.setattr(cli_runner, "spawn_agent_cli", lambda cmd, **kwargs: _Proc(stdout, 1))

    result = oc._run_opencode_cli_streaming(
        cmd=["opencode"],
        ctx=make_agent_run_context(tmp_path, resolved_model=None),
        env={},
        session={},
    )

    assert result.success is False
    assert result.usage is not None, "a failed attempt must still report what it spent"
    assert result.usage.input_tokens == 1000
    assert result.usage.output_tokens == 12


def _ceiling_tracker(token_budget: int = 100) -> BudgetTracker:
    from mergecraft.utils.run_bounds import BudgetTracker, RunBounds

    bounds = RunBounds(
        token_budget=token_budget,
        cost_budget_usd=1.0,
        tool_call_budget=10,
        run_timeout_s=60.0,
        context_retrieval_timeout_s=5.0,
        max_diff_lines=10_000,
        external_operation_timeout_s=30.0,
        token_budget_tolerance=0.0,
    )
    return BudgetTracker(bounds)


def _step(input_tokens: int, output_tokens: int, cost: float) -> str:
    part = {"tokens": {"input": input_tokens, "output": output_tokens}, "cost": cost}
    return json.dumps({"type": "step_finish", "part": part}) + "\n"


@pytest.mark.parametrize(
    ("steps", "stops"),
    [
        # 65 + 55 crosses the 100-token ceiling on the second completed step.
        pytest.param([(60, 5, 0.01), (50, 5, 0.02)], True, id="second-step-crosses"),
        pytest.param([(110, 10, 0.03)], True, id="first-step-crosses"),
        pytest.param([(60, 5, 0.01), (30, 5, 0.02)], False, id="exactly-the-ceiling"),
    ],
)
def test_opencode_stream_keeps_every_completed_step_when_a_ceiling_stops_it(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    steps: list[tuple[int, int, float]],
    stops: bool,
) -> None:
    """#1587 — the step that trips the ceiling already ran: it is the attempt's usage too.

    The stop decision is kept: no step after it is read, and the attempt is a
    non-retryable budget stop, so no later dispatch starts. Every completed step's
    tokens and cost count exactly once, also after the aggregate reconciliation.
    """
    from dataclasses import replace

    from mergecraft.agents.token_budget import bind_run_budget
    from mergecraft.jev.cost import TokenBudget
    from mergecraft.utils.run_bounds import StreamCharges, record_agent_usage

    tracker = _ceiling_tracker()
    # When the stream stops, a step after the stop must never be read, let alone charged.
    trailer = _step(500, 0, 0.5) if stops else ""
    stdout = "".join(_step(*step) for step in steps) + trailer
    monkeypatch.setattr(cli_runner, "spawn_agent_cli", lambda cmd, **kwargs: _Proc(stdout, 0))
    charges = StreamCharges()
    ctx = replace(
        make_agent_run_context(tmp_path, resolved_model=None),
        budget_tracker=tracker,
        stream_charges=charges,
    )
    provider = TokenBudget(max_tokens=tracker.bounds.token_budget, advisory=False)
    with bind_run_budget(provider):
        result = oc._run_opencode_cli_streaming(cmd=["opencode"], ctx=ctx, env={}, session={})

    tokens = sum(step_in + step_out for step_in, step_out, _cost in steps)
    cost = sum(step_cost for _in, _out, step_cost in steps)
    assert result.usage is not None
    assert result.usage.input_tokens + result.usage.output_tokens == tokens
    assert result.usage.cost_usd == pytest.approx(cost)
    assert tracker.tokens_used == tokens
    assert tracker.cost_used == pytest.approx(cost)
    # A crossing step is a non-retryable budget stop, so no later attempt dispatches.
    assert result.success is not stops
    assert (result.metadata.get("budget_exhausted") is True) is stops
    assert (result.metadata.get("retryable") is False) is stops
    assert ("token budget" in (result.error or "").lower()) is stops
    exhausted = tracker.last_exhausted
    assert (exhausted.kind if exhausted is not None else None) == ("token" if stops else None)

    # The final aggregate charge pays only what the stream did not already charge.
    record_agent_usage(tracker, result.usage, phase="reviewer_dispatch", streamed=charges)
    assert tracker.tokens_used == tokens
    assert tracker.cost_used == pytest.approx(cost)


def test_a_failed_2x_turn_without_stderr_names_the_exit_code(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """An empty stderr must not hide why the turn failed."""
    monkeypatch.setattr(cli_runner, "spawn_agent_cli", lambda cmd, **kwargs: _Proc("", 3))

    result = oc._run_opencode_cli_streaming(
        cmd=["opencode"],
        ctx=make_agent_run_context(tmp_path, resolved_model=None),
        env={},
        session={},
    )

    assert result.success is False
    assert result.error == "opencode failed (exit 3)"


def test_a_failed_2x_turn_names_its_stream_error(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """2.x reports the failure on stdout; with empty stderr it is the error.

    The message is prefixed with the harness that reported it, so a reader can
    tell a provider refusal from the driver's own diagnostic.
    """
    stdout = json.dumps(
        {"type": "error", "sessionID": "ses_9", "error": {"message": "model overloaded"}}
    )
    monkeypatch.setattr(cli_runner, "spawn_agent_cli", lambda cmd, **kwargs: _Proc(stdout, 1))
    session: dict[str, str] = {}

    result = oc._run_opencode_cli_streaming(
        cmd=["opencode"],
        ctx=make_agent_run_context(tmp_path, resolved_model=None),
        env={},
        session=session,
    )

    assert result.success is False
    assert result.error == "opencode reported an error: model overloaded"


def _split_payload() -> dict[str, Any]:
    return {
        "event": {"trigger": "workflow_dispatch", "issue_number": 42, "is_pr": True},
        "prompt": "Review part 2 of 2 of pull request #42. First call the mergecraft MCP tool mergecraft_checkout_pr. Read lines 13-22.",
    }


@pytest.mark.parametrize("submits", [True, False])
async def test_v2_resumes_a_split_review_that_never_started_once(
    tmp_path: Path, monkeypatch: MonkeyPatch, submits: bool
) -> None:
    from mergecraft.agents.resolution.chain import is_incomplete_review_success
    from mergecraft.agents.shared import AgentUsage

    ctx = make_agent_run_context(tmp_path, resolved_model="opencode-go/deepseek-v4.1-flash")
    ctx.payload = _split_payload()
    ctx.tool_state.pr_number = 42
    ctx.instructions = ResolvedInstructions(user=ctx.payload["prompt"])
    calls: list[list[str]] = []

    def turn(*, cmd: list[str], session: dict[str, str], **kwargs: Any) -> AgentResult:
        calls.append(cmd)
        session.setdefault("id", "ses_split")
        if len(calls) == 2 and submits:
            ctx.tool_state.selected_mode = "Review"
            ctx.tool_state.terminal_submission = TerminalSubmission(
                id="sub-42",
                verdict="approve",
                summary="No blockers in this part.",
                findings=[],
                payload_hash="abc",
                submitted_at="2026-12-24T18:00:00+00:00",
                attempt_id=ctx.tool_state.attempt_id,
            )
        return AgentResult(
            success=True,
            output="done",
            usage=AgentUsage(
                agent="opencode",
                input_tokens=4912,
                output_tokens=120,
            ),
        )

    monkeypatch.setattr(oc, "_run_opencode_cli_streaming", turn)
    result = await oc._run_v2(cli="/bin/opencode", ctx=ctx, env={}, model=ctx.resolved_model)
    assert len(calls) == 2
    assert calls[1][calls[1].index("--session") + 1] == "ses_split"
    assert calls[1][calls[1].index("--model") + 1] == ctx.resolved_model
    assert "checkout_pr" in calls[1][-1]
    assert "submit_review_verdict" in calls[1][-1]
    assert result.usage is not None
    assert (result.usage.input_tokens, result.usage.output_tokens) == (9824, 240)
    assert result.terminal_submission_received is submits
    assert is_incomplete_review_success(result, ctx.tool_state) is not submits


@pytest.mark.parametrize(
    "reason",
    [
        "integration",
        "wrong_pr",
        "no_session",
        "non_pr",
        "other_trigger",
        "tools",
        "rejection",
        "conflict",
        "token_limit",
        "tool_limit",
        "cost_limit",
        "build",
    ],
)
async def test_v2_does_not_restart_other_tasks_or_spent_split_attempts(
    tmp_path: Path, monkeypatch: MonkeyPatch, reason: str
) -> None:
    ctx = make_agent_run_context(tmp_path, resolved_model=None)
    payload = _split_payload()
    ctx.payload = payload
    state = ctx.tool_state
    state.pr_number = 42
    tracker = _ceiling_tracker()
    ctx.budget_tracker = tracker
    if reason == "integration":
        payload["prompt"] = "Integrate the two part reports."
    elif reason == "wrong_pr":
        state.pr_number = 7
    elif reason == "non_pr":
        payload["event"]["is_pr"] = False
    elif reason == "other_trigger":
        payload["event"]["trigger"] = "issue_comment"
    elif reason == "tools":
        state.tool_calls.append(object())
    elif reason == "rejection":
        state.last_terminal_rejection = "scope_unavailable"
    elif reason == "conflict":
        state.terminal_submission_conflict = True
    elif reason == "token_limit":
        tracker.tokens_used = tracker.bounds.token_ceiling
    elif reason == "tool_limit":
        tracker.tool_calls = tracker.bounds.tool_call_budget
    elif reason == "cost_limit":
        tracker.cost_used = tracker.bounds.cost_budget_usd
    elif reason == "build":
        state.selected_mode = "Build"

    calls: list[list[str]] = []
    recorder = _streaming_recorder(calls, session_id="" if reason == "no_session" else "ses_split")
    monkeypatch.setattr(oc, "_run_opencode_cli_streaming", recorder)
    result = await oc._run_v2(cli="/bin/opencode", ctx=ctx, env={}, model=None)
    assert len(calls) == 1
    assert not result.terminal_submission_received


def _review_payload(
    monkeypatch: MonkeyPatch, tmp_path: Path, *, event_name: str = "pull_request_target"
) -> dict[str, Any]:
    """The payload of an ordinary review, with the event mergeCraft builds from GitHub's file."""
    from mergecraft.utils.payload import resolve_native_event

    event_file = tmp_path / "event.json"
    event_file.write_text(
        json.dumps(
            {
                "action": "synchronize",
                "number": 42,
                "pull_request": {"number": 42, "head": {"ref": "topic"}, "title": "t", "body": "b"},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("GITHUB_EVENT_NAME", event_name)
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_file))
    event = resolve_native_event()
    assert event is not None
    return {
        "event": event,
        "prompt": "Review pull request #42. First call the mergecraft MCP tool mergecraft_checkout_pr.",
    }


@pytest.mark.parametrize(
    ("event_name", "prompt"),
    [
        ("pull_request_target", None),
        ("pull_request", "Review this pull request."),
        ("pull_request_target", "Review the current pull request."),
        ("workflow_dispatch", None),
    ],
)
@pytest.mark.parametrize("submits", [True, False])
async def test_v2_resumes_a_review_that_never_started_once(
    tmp_path: Path, monkeypatch: MonkeyPatch, event_name: str, prompt: str | None, submits: bool
) -> None:
    from mergecraft.agents.resolution.chain import is_incomplete_review_success
    from mergecraft.agents.shared import AgentUsage

    ctx = make_agent_run_context(tmp_path, resolved_model="opencode-go/deepseek-v4.1-flash")
    payload = _review_payload(monkeypatch, tmp_path, event_name=event_name)
    payload["prompt"] = prompt or payload["prompt"]
    ctx.payload = payload
    ctx.tool_state.pr_number = 42
    ctx.instructions = ResolvedInstructions(user=payload["prompt"])
    calls: list[list[str]] = []

    def turn(*, cmd: list[str], session: dict[str, str], **kwargs: Any) -> AgentResult:
        calls.append(cmd)
        session.setdefault("id", "ses_review")
        if len(calls) == 2 and submits:
            ctx.tool_state.selected_mode = "Review"
            ctx.tool_state.terminal_submission = TerminalSubmission(
                id="sub-42",
                verdict="approve",
                summary="No blockers.",
                findings=[],
                payload_hash="abc",
                submitted_at="2026-12-30T03:00:00+00:00",
                attempt_id=ctx.tool_state.attempt_id,
            )
        return AgentResult(
            success=True,
            output="done",
            usage=AgentUsage(agent="opencode", input_tokens=100, output_tokens=10),
        )

    monkeypatch.setattr(oc, "_run_opencode_cli_streaming", turn)
    result = await oc._run_v2(cli="/bin/opencode", ctx=ctx, env={}, model=ctx.resolved_model)

    assert len(calls) == 2
    assert calls[1][calls[1].index("--session") + 1] == "ses_review"
    assert "checkout_pr" in calls[1][-1]
    assert "submit_review_verdict" in calls[1][-1]
    assert result.usage is not None
    assert (result.usage.input_tokens, result.usage.output_tokens) == (200, 20)
    assert result.terminal_submission_received is submits
    # A second empty turn stays inconclusive: the restart never stands in for a verdict.
    assert is_incomplete_review_success(result, ctx.tool_state) is not submits


async def test_v2_restarted_review_still_gets_the_verdict_reminder(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """A restarted review that forgets its verdict is reminded like any other review."""
    ctx = make_agent_run_context(tmp_path, resolved_model=None)
    ctx.payload = _review_payload(monkeypatch, tmp_path)
    ctx.tool_state.pr_number = 42
    calls: list[list[str]] = []

    def turn(*, cmd: list[str], session: dict[str, str], **kwargs: Any) -> AgentResult:
        calls.append(cmd)
        session.setdefault("id", "ses_review")
        if len(calls) == 2:
            ctx.tool_state.selected_mode = "Review"
        return AgentResult(success=True, output="done")

    monkeypatch.setattr(oc, "_run_opencode_cli_streaming", turn)
    await oc._run_v2(cli="/bin/opencode", ctx=ctx, env={}, model=None)

    assert len(calls) == 3
    assert "stopped before starting" in calls[1][-1]
    assert "stopped before starting" not in calls[2][-1]


@pytest.mark.parametrize(
    "reason",
    [
        "comment",
        "wrong_pr",
        "no_pr",
        "other_prompt",
        "other_number",
        "dispatch_without_number",
        "no_session",
        "tools",
        "mode",
        "rejection",
        "token_limit",
        "failed",
    ],
)
async def test_v2_does_not_restart_other_requests_or_started_reviews(
    tmp_path: Path, monkeypatch: MonkeyPatch, reason: str
) -> None:
    ctx = make_agent_run_context(tmp_path, resolved_model=None)
    payload = _review_payload(monkeypatch, tmp_path)
    ctx.payload = payload
    state = ctx.tool_state
    state.pr_number = 42
    tracker = _ceiling_tracker()
    ctx.budget_tracker = tracker
    if reason == "comment":
        payload["event"]["trigger"] = "issue_comment_created"
    elif reason == "wrong_pr":
        state.pr_number = 7
    elif reason == "no_pr":
        state.pr_number = None
    elif reason == "other_prompt":
        payload["prompt"] = "Summarize the release notes. Review pull request #42."
    elif reason == "other_number":
        payload["prompt"] = "Review pull request #421."
    elif reason == "dispatch_without_number":
        payload["event"] = {"trigger": "workflow_dispatch", "authorPermission": "write"}
        payload["prompt"] = "Review the current pull request."
    elif reason == "tools":
        state.tool_calls.append(object())
    elif reason == "mode":
        state.selected_mode = "Build"
    elif reason == "rejection":
        state.last_terminal_rejection = "scope_unavailable"
    elif reason == "token_limit":
        tracker.tokens_used = tracker.bounds.token_ceiling

    calls: list[list[str]] = []

    def turn(*, cmd: list[str], session: dict[str, str], **kwargs: Any) -> AgentResult:
        calls.append(cmd)
        session.setdefault("id", "" if reason == "no_session" else "ses_review")
        return AgentResult(success=reason != "failed", output="ok")

    monkeypatch.setattr(oc, "_run_opencode_cli_streaming", turn)
    result = await oc._run_v2(cli="/bin/opencode", ctx=ctx, env={}, model=None)

    assert len(calls) == 1
    assert not result.terminal_submission_received
