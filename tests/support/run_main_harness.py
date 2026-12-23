"""Instrumented ``mergecraft.main.main()`` harness for the production-readiness RED suite.

``main()`` is a large orchestrator that touches the network (GitHub REST),
the process table (agent CLIs, the setup script), the filesystem (temp dirs,
learnings, skills) and a uvicorn MCP server. Driving the real function — rather
than a re-implementation — is what makes the ordering / outcome tests honest:
every collaborator boundary is monkeypatched at the ``mergecraft.main`` module
namespace, each patched collaborator appends a marker to ``record.events``, and
the agent itself is a scripted fake. Nothing here sleeps, binds a port, or calls
a network API.

The harness never makes the run green by itself: contracts that W1-W12 have not
landed yet surface as ordinary assertion failures and are marked
``xfail(strict=False)`` at the call site.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

import mergecraft.main as main_mod
from mergecraft.action import review_dispatch, review_finalize, review_prep, review_publish
from mergecraft.agents.shared import AgentResult
from mergecraft.config.settings import RepoSettings, RunContextData
from mergecraft.mcp.context import PayloadEvent
from mergecraft.mcp.tool_state import DependencyInstallationState
from mergecraft.prep import PrepResult

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

    from mergecraft.main import MainResult
    from mergecraft.scm.protocol import ScmProvider


class FakeGitHubClient:
    """Drop-in for ``GitHubClient`` that records calls and answers nothing."""

    def __init__(self, token: str, **_kwargs: Any) -> None:
        self.token = token
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def _record(self, method: str, *args: Any, **kwargs: Any) -> None:
        self.calls.append((method, args, kwargs))

    async def aclose(self) -> None:
        return None

    async def get(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        self._record("get", *args, **kwargs)
        return {}

    async def post(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        self._record("post", *args, **kwargs)
        return {}

    async def patch(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        self._record("patch", *args, **kwargs)
        return {}

    async def put(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        self._record("put", *args, **kwargs)
        return {}

    async def delete(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        self._record("delete", *args, **kwargs)
        return {}


class FakeTokenRef:
    """Drop-in for ``TokenRef`` with an async no-op dispose."""

    def __init__(self) -> None:
        self.git_token = "ghs_fake_git_token"
        self.mcp_token = "ghs_fake_mcp_token"
        self.read_token: str | None = None
        self.refresh_git_token = None
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


class RecordingScm:
    """SCM stand-in that records check-run POST bodies and answers a PR head SHA.

    Used only when :func:`run_main_for_test` is asked to *run* the real
    ``report_status_checks`` (``capture_status_checks=True``) so a test can
    observe the check-runs the orchestrator would actually post — the
    ``mergecraft`` completion check and the ``mergecraft-approval`` gate —
    rather than the kwargs the orchestrator handed the reporting layer.
    """

    def __init__(self) -> None:
        self.check_runs: list[dict[str, Any]] = []
        self.patch_calls: list[tuple[str, dict[str, Any]]] = []

    async def get_pull(self, owner: str, repo: str, pull_number: int) -> dict[str, Any]:
        return {"head": {"sha": "0" * 40}}

    async def post(self, path: str, **kwargs: Any) -> Any:
        body = kwargs.get("json")
        if path.endswith("/check-runs") and isinstance(body, dict):
            self.check_runs.append(dict(body))
        return {}

    async def patch(self, path: str, **kwargs: Any) -> Any:
        body = kwargs.get("json")
        if "/check-runs/" in path and isinstance(body, dict):
            self.patch_calls.append((path, dict(body)))
        return {}


@dataclass(slots=True)
class FakeAgent:
    """Scripted agent: records the run, returns (or raises) as configured."""

    name: str = "claude"
    result: AgentResult | BaseException = field(
        default_factory=lambda: AgentResult(success=True, output="fake-agent-output")
    )
    delay_s: float = 0.0
    calls: list[str] = field(default_factory=list)
    # The mode a real reviewer selects with ``select_mode``. A scripted agent
    # that leaves the run modeless is, by definition, not a usable review.
    selected_mode: str | None = None

    async def install(self, token: str | None = None) -> str:
        return self.name

    async def run(self, ctx: Any) -> AgentResult:
        self.calls.append(self.name)
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        state = getattr(ctx, "tool_state", None)
        if state is not None and self.selected_mode is not None:
            state.selected_mode = self.selected_mode
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


@dataclass
class MainRunRecord:
    """Everything a test needs to observe about one ``main()`` execution."""

    result: MainResult | None
    raised: BaseException | None
    events: list[str]
    setup_script_commands: list[str]
    agent_runs: list[str]
    tmpdir: str | None
    tool_context: Any
    github: FakeGitHubClient | None
    token_ref: FakeTokenRef | None
    report_status_calls: list[dict[str, Any]]
    status_check_runs: list[dict[str, Any]]
    status_check_patches: list[tuple[str, dict[str, Any]]]
    tracer_settings: list[RepoSettings]

    def index(self, event: str) -> int:
        """Position of ``event`` in the lifecycle, or -1 when it never happened."""
        try:
            return self.events.index(event)
        except ValueError:
            return -1


@dataclass(slots=True)
class _FakeShellProc:
    """Async stand-in for the setup-script subprocess.

    The S1.2 bounded-setup code path requires ``proc.pid`` (used for the
    process-group registration / kill) and ``proc.kill()`` (no-op — the
    fake is local, not a real subprocess). Real-process tests
    (``test_setup_script_grandchildren_are_reaped``,
    ``test_hanging_setup_script_is_killed_at_deadline``) drive the
    helper directly without the harness.
    """

    returncode: int = 0
    _pid: int = 0  # synthetic; ``register_process_group`` accepts any int
    _stdout: bytes = b""
    _stderr: bytes = b""
    _delay_s: float = 0.0

    async def communicate(self) -> tuple[bytes, bytes]:
        if self._delay_s > 0:
            await asyncio.sleep(self._delay_s)
        return self._stdout, self._stderr

    @property
    def pid(self) -> int:
        return self._pid

    async def kill(self) -> None:  # pragma: no cover — harness-only
        """No-op — the fake never receives a real signal."""


def _strip_run_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove host ``GITHUB_*`` / ``INPUT_*`` leakage so runs are hermetic."""
    for key in list(os.environ):
        if key.startswith(("GITHUB_", "INPUT_", "MERGECRAFT_", "ACTIONS_")):
            monkeypatch.delenv(key, raising=False)


async def run_main_for_test(
    *,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    settings: RepoSettings | None = None,
    env: dict[str, str] | None = None,
    event_payload: dict[str, Any] | None = None,
    event_name: str | None = None,
    agent: FakeAgent | None = None,
    agents_by_slug: dict[str, FakeAgent] | None = None,
    prep_failure: str | None = None,
    prep_skip: bool = False,
    setup_script_rc: int = 0,
    setup_script_stdout: bytes = b"",
    setup_script_stderr: bytes = b"",
    setup_script_delay_s: float = 0.0,
    packet_path: Path | None = None,
    packet_payload: str | None = None,
    real_packet_emission: bool = False,
    cleanup_tmpdir: bool = True,
    prompt: str = "review the diff",
    real_prompt_input: bool = False,
    capture_status_checks: bool = False,
    stop_mcp_error: bool = False,
) -> MainRunRecord:
    """Run ``mergecraft.main.main()`` against fully scripted collaborators.

    Parameters select the scenario; every collaborator records into the
    returned :class:`MainRunRecord`. ``prep_failure`` (a reason string) makes
    the dependency-installation state land in ``failed`` before the agent runs,
    emulating a broken prep phase. ``prep_skip=True`` injects a Python policy
    skip (``skipped=True``, ``status="completed"``) — ``shell: disabled`` must
    not map that skip to ``RunOutcome.inconclusive``. ``cleanup_tmpdir=False`` leaves the run's
    temp dir alone so cleanup-contract tests can observe what ``main()`` did.
    ``real_packet_emission=True`` keeps the actual packet writer and runner-temp path.
    ``real_prompt_input=True`` leaves the production ``resolve_prompt_input`` in
    place, so a test can exercise the real Action ordering; set ``INPUT_PROMPT``
    (or ``INPUT_PROMPT_FILE``) in ``env`` instead of relying on ``prompt``.
    ``capture_status_checks=True`` runs the real ``report_status_checks`` against
    a recording client and records the check-runs it would post in
    ``record.status_check_runs`` (``name`` / ``conclusion`` / ``summary``),
    instead of only the kwargs the orchestrator handed the reporting layer.
    ``packet_payload`` (with ``packet_path``) makes the fake publisher write that
    text to ``packet_path`` at publication time — the run's own generated
    artifact, as opposed to a file planted during the agent phase.
    ``stop_mcp_error=True`` makes the fake MCP stop callable raise, so a test
    can exercise ``main()``'s best-effort teardown failure handling.
    """
    repo_root = tmp_path / "workspace"
    repo_root.mkdir()
    runner_temp = tmp_path / "runner-temp"
    runner_temp.mkdir()

    events: list[str] = []
    setup_script_commands: list[str] = []
    report_status_calls: list[dict[str, Any]] = []
    status_check_runs: list[dict[str, Any]] = []
    status_check_patches: list[tuple[str, dict[str, Any]]] = []
    tracer_settings: list[RepoSettings] = []
    github_holder: list[FakeGitHubClient] = []
    token_holder: list[FakeTokenRef] = []
    ctx_holder: list[Any] = []

    _strip_run_env(monkeypatch)
    monkeypatch.setenv("GITHUB_WORKSPACE", str(repo_root))
    monkeypatch.setenv("RUNNER_TEMP", str(runner_temp))
    monkeypatch.setenv("MERGECRAFT_TEMP_PARENT", str(tmp_path / "mc-temp"))
    (tmp_path / "mc-temp").mkdir()
    if event_name is not None:
        monkeypatch.setenv("GITHUB_EVENT_NAME", event_name)
    if event_payload is not None:
        event_file = tmp_path / "github-event.json"
        event_file.write_text(json.dumps(event_payload), encoding="utf-8")
        monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_file))
    for key, value in (env or {}).items():
        monkeypatch.setenv(key, value)

    run_settings = settings if settings is not None else RepoSettings()

    run_context = RunContextData.model_validate(
        {
            "repo": {"owner": "acme", "name": "demo", "data": {}},
            "repoSettings": run_settings.model_dump(by_alias=True),
            "apiToken": "",
            "oss": True,
            "plan": "none",
        }
    )

    async def _fake_run_context(_github: Any, **_kwargs: Any) -> RunContextData:
        events.append("resolve_run_context_data")
        return run_context

    monkeypatch.setattr(review_prep, "resolve_run_context_data", _fake_run_context)
    if not real_prompt_input:
        # The default scripts the prompt resolver. ``real_prompt_input=True``
        # leaves the production reader in place so a test can exercise its real
        # ordering (it constructs ``ActionInputEnv``); the prompt then comes from
        # ``INPUT_PROMPT`` / ``INPUT_PROMPT_FILE`` in ``env``.
        monkeypatch.setattr(review_prep, "resolve_prompt_input", lambda: prompt)
    monkeypatch.setattr(review_prep, "get_job_token", lambda: "ghs_fake_job_token")

    real_create_temp = review_prep.create_temp_directory

    def _create_temp() -> str:
        events.append("create_temp_directory")
        return real_create_temp()

    monkeypatch.setattr(review_prep, "create_temp_directory", _create_temp)

    def _fake_setup_git(**kwargs: Any) -> None:
        events.append("setup_git")

    monkeypatch.setattr(review_dispatch, "setup_git", _fake_setup_git)

    def _fake_wipe() -> None:
        events.append("wipe_runner_leak_surface")

    monkeypatch.setattr(review_prep, "wipe_runner_leak_surface", _fake_wipe)

    async def _fake_resolve_tokens(**_kwargs: Any) -> FakeTokenRef:
        events.append("resolve_tokens")
        ref = FakeTokenRef()
        token_holder.append(ref)
        return ref

    monkeypatch.setattr(review_prep, "resolve_tokens", _fake_resolve_tokens)

    def _fake_github(token: str, **kwargs: Any) -> FakeGitHubClient:
        client = FakeGitHubClient(token, **kwargs)
        github_holder.append(client)
        return client

    monkeypatch.setattr(review_prep, "GitHubClient", _fake_github)

    real_derive = main_mod.derive_trust_tier

    def _derive_trust_tier(**kwargs: Any) -> Any:
        events.append("derive_trust_tier")
        return real_derive(**kwargs)

    monkeypatch.setattr(main_mod, "derive_trust_tier", _derive_trust_tier)

    fake_pid_counter = {"n": 0}

    async def _fake_setup_script(_command: str, **_kwargs: Any) -> _FakeShellProc:
        events.append("setup_script")
        setup_script_commands.append(_command)
        # Synthetic PID so the harness's process-group registration
        # doesn't collide across tests (the active-set is global).
        fake_pid_counter["n"] += 1
        return _FakeShellProc(
            returncode=setup_script_rc,
            _pid=10_000_000 + fake_pid_counter["n"],
            _stdout=setup_script_stdout,
            _stderr=setup_script_stderr,
            _delay_s=setup_script_delay_s,
        )

    monkeypatch.setattr(asyncio, "create_subprocess_shell", _fake_setup_script)

    # Model resolution is scripted: slugs pass through verbatim and each slug
    # maps to a fake agent, so no real CLI is ever located or spawned.
    monkeypatch.setattr(review_dispatch, "resolve_model", lambda slug=None, **kwargs: slug)

    agent_map: dict[str, FakeAgent] = dict(agents_by_slug or {})
    default_agent = agent if agent is not None else FakeAgent()

    def _fake_resolve_runtime_agent(model: str | None = None, **_kwargs: object) -> FakeAgent:
        if model is not None and model in agent_map:
            return agent_map[model]
        return default_agent

    monkeypatch.setattr(
        review_dispatch, "_first_runnable_in_chain", lambda chain: chain[0] if chain else None
    )
    # ``review_dispatch`` imports ``resolve_runtime_agent`` by value from
    # ``mergecraft.utils.agent_resolve`` and calls it during dispatch,
    # so rebinding only the helper modules below would leave the real agent
    # resolver live — the run would then drive the real opencode CLI and hang.
    monkeypatch.setattr(review_dispatch, "resolve_runtime_agent", _fake_resolve_runtime_agent)

    def _fake_start_mcp(tool_context: Any, **_kwargs: Any) -> tuple[str, Any]:
        events.append("start_mcp_http_server")
        ctx_holder.append(tool_context)

        def _stop() -> None:
            if stop_mcp_error:
                msg = "stop_mcp failed"
                raise RuntimeError(msg)

        return "http://127.0.0.1:0/mcp", _stop

    monkeypatch.setattr(review_dispatch, "start_mcp_http_server", _fake_start_mcp)

    def _fake_start_installation(tool_context: Any) -> None:
        events.append("start_installation")
        # N2 — also capture the tool_context on the install path so the
        # skip-path tests (which return before ``start_mcp_http_server``)
        # can still inspect ``tool_state.setup_hook_failure`` and the
        # related surfaces via ``rec.tool_context``.
        ctx_holder.append(tool_context)
        if prep_failure is not None:
            tool_context.tool_state.dependency_installation = DependencyInstallationState(
                status="failed",
                promise=None,
                results=[
                    PrepResult(
                        language="python",
                        dependencies_installed=False,
                        issues=[prep_failure],
                    )
                ],
            )
        elif prep_skip:
            # Mirrors ``start_installation``'s done-callback after a Python
            # ``ignore_scripts`` skip: issues may describe the skip, but
            # ``skipped=True`` keeps status ``completed`` (not ``failed``).
            tool_context.tool_state.dependency_installation = DependencyInstallationState(
                status="completed",
                promise=None,
                results=[
                    PrepResult(
                        language="python",
                        dependencies_installed=False,
                        skipped=True,
                        issues=[
                            "skipped: python dependency installation can execute arbitrary code "
                            "(setup.py, build backends, local path references), which is blocked "
                            "when shell is disabled"
                        ],
                    )
                ],
            )

    monkeypatch.setattr(review_dispatch, "start_installation", _fake_start_installation)

    async def _fake_seed_learnings(**_kwargs: Any) -> str:
        return "learnings.md"

    monkeypatch.setattr(review_dispatch, "seed_learnings_file", _fake_seed_learnings)
    monkeypatch.setattr(review_dispatch, "install_bundled_skills", lambda **_kwargs: None)

    async def _fake_finalize(_run_ctx: Any, result: AgentResult) -> AgentResult:
        return result

    monkeypatch.setattr(review_finalize, "finalize_agent_result", _fake_finalize)

    async def _fake_persist_learnings(ctx: Any) -> None:
        # N2 — capture the tool_context on the publish-side call so the
        # skip-path tests (which return before ``start_mcp_http_server``
        # and ``start_installation``) can still inspect ``tool_context``.
        if ctx is not None:
            ctx_holder.append(ctx)

    monkeypatch.setattr(review_publish, "persist_learnings", _fake_persist_learnings)

    # The real reporting layer is captured before the patch so
    # ``capture_status_checks`` can drive it against a recording SCM and
    # observe the check-runs it posts (completion + approval), not just the
    # kwargs the orchestrator handed it.
    real_report_status = review_publish.report_status_checks

    async def _fake_report_status(ctx: Any, **kwargs: Any) -> None:
        # N2 — same rationale as ``_fake_persist_learnings``: capture
        # tool_context from the first publish-side call so the skip path
        # surfaces ``rec.tool_context`` to the test.
        if ctx is not None:
            ctx_holder.append(ctx)
        report_status_calls.append(kwargs)
        if capture_status_checks and ctx is not None:
            recording_scm = RecordingScm()
            original_scm = ctx.scm
            original_status = ctx.payload.status_checks
            original_event = ctx.payload.event
            ctx.scm = cast("ScmProvider", recording_scm)
            ctx.payload.status_checks = True
            ctx.payload.event = PayloadEvent(trigger="pull_request", issue_number=1, is_pr=True)
            try:
                await real_report_status(ctx, **kwargs)
            finally:
                ctx.scm = original_scm
                ctx.payload.status_checks = original_status
                ctx.payload.event = original_event
            status_check_runs.extend(recording_scm.check_runs)
            status_check_patches.extend(recording_scm.patch_calls)

    monkeypatch.setattr(review_publish, "report_status_checks", _fake_report_status)

    async def _fake_sarif(ctx: Any) -> None:
        if ctx is not None:
            ctx_holder.append(ctx)

    monkeypatch.setattr(main_mod, "report_sarif_upload", _fake_sarif)

    def _fake_emit_packet(ctx: Any, **_kwargs: Any) -> Path | None:
        if ctx is not None:
            ctx_holder.append(ctx)
        if packet_payload is not None and packet_path is not None:
            packet_path.parent.mkdir(parents=True, exist_ok=True)
            packet_path.write_text(packet_payload, encoding="utf-8")
        return packet_path

    if not real_packet_emission:
        monkeypatch.setattr(review_publish, "emit_run_packet", _fake_emit_packet)
        monkeypatch.setattr(main_mod, "emit_run_packet", _fake_emit_packet)

    import mergecraft.tracing.tracer as tracer_mod

    real_tracer_factory = tracer_mod.get_tracer_from_settings

    def _tracer_factory(captured: RepoSettings, *, new_run: bool = False) -> Any:
        tracer_settings.append(captured)
        return real_tracer_factory(captured, new_run=new_run)

    monkeypatch.setattr(tracer_mod, "get_tracer_from_settings", _tracer_factory)

    original_cwd = os.getcwd()
    result: MainResult | None = None
    raised: BaseException | None = None
    created_tmpdir: str | None = None
    try:
        try:
            result = await main_mod.main()
        except BaseException as err:
            raised = err
        created_tmpdir = os.environ.get("MERGECRAFT_TEMP_DIR")
    finally:
        os.chdir(original_cwd)
        os.environ.pop("MERGECRAFT_TEMP_DIR", None)

    agent_runs: list[str] = list(default_agent.calls)
    for scripted in agent_map.values():
        agent_runs.extend(scripted.calls)

    record = MainRunRecord(
        result=result,
        raised=raised,
        events=events,
        setup_script_commands=setup_script_commands,
        agent_runs=agent_runs,
        tmpdir=created_tmpdir,
        tool_context=ctx_holder[0] if ctx_holder else None,
        github=github_holder[-1] if github_holder else None,
        token_ref=token_holder[-1] if token_holder else None,
        report_status_calls=report_status_calls,
        status_check_runs=status_check_runs,
        status_check_patches=status_check_patches,
        tracer_settings=tracer_settings,
    )
    if cleanup_tmpdir and created_tmpdir:
        _rmtree_if_exists(created_tmpdir)
    return record


def _rmtree_if_exists(path: str) -> None:
    """Sync helper — keeps blocking FS calls out of the async harness body."""
    if os.path.isdir(path):
        shutil.rmtree(path, ignore_errors=True)


__all__ = [
    "FakeAgent",
    "FakeGitHubClient",
    "FakeTokenRef",
    "MainRunRecord",
    "run_main_for_test",
]
