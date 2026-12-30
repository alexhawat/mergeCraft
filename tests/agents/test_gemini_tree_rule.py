"""The Gemini reviewer does not run on a tree holding the CLI's own context or settings files.

The Gemini CLI loads every ``GEMINI.md`` in its repository as instructions,
``.gemini/`` in its working directory as configuration, and a ``.gemini/.env``
there or above into its environment; nothing switches that off. The driver
applies one rule (``mergecraft.context.cli_context_files``) at three points:
before the CLI starts, inside mergeCraft's tree-changing tools during the run
(``tests/mcp/test_gemini_tree_guard.py``), and after the run, where a result
from a run that ended with such a file on disk is discarded. A refusal at any
point sticks for the rest of the run. None of these tests runs the CLI.
"""

from __future__ import annotations

import asyncio
import stat
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from tests.agents.conftest import make_agent_run_context

import mergecraft.agents.gemini as gemini_mod
from mergecraft.agents.resolution.chain import may_advance_chain
from mergecraft.context import cli_context_files

if TYPE_CHECKING:
    from _pytest.monkeypatch import MonkeyPatch


def _ctx(tmp_path: Path, *, subdir: str = "", git: bool = True) -> Any:
    """A run whose checkout sits apart from its own HOME, as in production."""
    checkout = tmp_path / "work" / "checkout"
    workdir = checkout / subdir if subdir else checkout
    workdir.mkdir(parents=True)
    if git:
        (checkout / ".git").mkdir()
    run_tmp = tmp_path / "run"
    run_tmp.mkdir()
    return replace(make_agent_run_context(workdir, resolved_model=None), tmpdir=str(run_tmp))


def _checkout(tmp_path: Path) -> Path:
    return tmp_path / "work" / "checkout"


def _write(path: Path, text: str = "x\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _attempt(
    ctx: Any, monkeypatch: MonkeyPatch, *, during: Any = None, continue_session: bool = False
) -> tuple[Any, list[list[str]]]:
    """Run one attempt with the CLI replaced; ``during`` runs while it would run."""
    spawned: list[list[str]] = []

    def _fake_streaming(*, cmd: list[str], **_kwargs: Any) -> Any:
        spawned.append(cmd)
        if during is not None:
            during()
        return gemini_mod.AgentResult(success=True, output="LGTM")

    monkeypatch.setattr(gemini_mod, "_run_gemini_streaming", _fake_streaming)
    result = gemini_mod._run_gemini_once(
        cli="/usr/bin/gemini",
        prompt="review this diff",
        ctx=ctx,
        mcp_config="",
        continue_session=continue_session,
    )
    return result, spawned


def _assert_refused(result: Any, needle: str) -> None:
    assert result.success is False
    assert result.error.startswith("gemini run refused:")
    assert needle in result.error
    assert result.metadata.get("retryable") is False
    # The review moves to the next configured reviewer.
    assert may_advance_chain(result) is True


# ---------------------------------------------------------------------------
# Check point 1: before the CLI starts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "planted",
    ["GEMINI.md", "docs/deep/GEMINI.md", "sub/gemini.md", "node_modules/pkg/Gemini.MD"],
    ids=["root", "nested", "lower-case", "dependency-directory"],
)
def test_any_context_file_in_the_repository_refuses_the_run(
    planted: str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Changed or not: the CLI would load it as its own instructions."""
    ctx = _ctx(tmp_path)
    _write(_checkout(tmp_path) / planted)

    result, spawned = _attempt(ctx, monkeypatch)

    _assert_refused(result, "GEMINI.md")
    assert not spawned


def test_a_link_or_directory_named_like_a_context_file_refuses(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    ctx = _ctx(tmp_path)
    (_checkout(tmp_path) / "GEMINI.md").symlink_to(tmp_path / "missing")
    (_checkout(tmp_path) / "docs" / "gemini.md").mkdir(parents=True)

    result, spawned = _attempt(ctx, monkeypatch)

    _assert_refused(result, "GEMINI.md")
    assert not spawned


def test_a_context_file_above_or_beside_a_subdirectory_run_refuses(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    ctx = _ctx(tmp_path, subdir="packages/app")
    _write(_checkout(tmp_path) / "packages" / "other" / "GEMINI.md")

    result, spawned = _attempt(ctx, monkeypatch)

    _assert_refused(result, "GEMINI.md")
    assert not spawned


@pytest.mark.parametrize("kind", ["directory", "file", "link"])
def test_a_project_folder_in_the_working_directory_refuses(
    kind: str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    ctx = _ctx(tmp_path)
    project = _checkout(tmp_path) / ".gemini"
    if kind == "directory":
        _write(project / "commands" / "x.toml", "x = 1\n")
    elif kind == "file":
        _write(project)
    else:
        project.symlink_to(tmp_path / "missing")

    result, spawned = _attempt(ctx, monkeypatch)

    _assert_refused(result, ".gemini/")
    assert not spawned


def test_a_project_folder_elsewhere_in_a_subdirectory_run_is_not_read(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """The CLI reads project configuration from its own working directory only."""
    ctx = _ctx(tmp_path, subdir="packages/app")
    _write(_checkout(tmp_path) / ".gemini" / "commands" / "x.toml", "x = 1\n")

    result, spawned = _attempt(ctx, monkeypatch)

    assert result.success is True
    assert spawned


@pytest.mark.parametrize("where", ["checkout", "parent"])
def test_an_env_file_on_the_cli_path_refuses(
    where: str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    ctx = _ctx(tmp_path, subdir="packages/app")
    base = _checkout(tmp_path) if where == "checkout" else _checkout(tmp_path).parent
    _write(base / ".gemini" / ".env", "PLACEHOLDER=1\n")

    result, spawned = _attempt(ctx, monkeypatch)

    _assert_refused(result, ".gemini/.env")
    assert not spawned


def test_a_dangling_env_file_link_counts_as_present(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    ctx = _ctx(tmp_path, subdir="packages/app")
    gemini_dir = _checkout(tmp_path) / ".gemini"
    gemini_dir.mkdir()
    (gemini_dir / ".env").symlink_to(tmp_path / "missing")

    result, spawned = _attempt(ctx, monkeypatch)

    _assert_refused(result, ".gemini/.env")
    assert not spawned


def test_the_runs_own_home_is_not_part_of_the_tree(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    ctx = _ctx(tmp_path)
    _write(tmp_path / "run" / ".gemini" / ".env", "PLACEHOLDER=1\n")

    result, spawned = _attempt(ctx, monkeypatch)

    assert result.success is True
    assert spawned


def test_a_clean_repository_runs(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    ctx = _ctx(tmp_path)
    _write(_checkout(tmp_path) / "AGENTS.md")
    _write(_checkout(tmp_path) / "src" / "app.py")

    result, spawned = _attempt(ctx, monkeypatch)

    assert result.success is True
    assert result.output == "LGTM"
    assert len(spawned) == 1


def test_without_a_repository_root_the_working_directory_is_checked(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    ctx = _ctx(tmp_path, git=False)
    _write(_checkout(tmp_path) / "deep" / "GEMINI.md")

    result, spawned = _attempt(ctx, monkeypatch)

    _assert_refused(result, "GEMINI.md")
    assert not spawned


def test_an_unreadable_repository_counts_as_holding_a_file(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    ctx = _ctx(tmp_path)
    locked = _checkout(tmp_path) / "locked"
    locked.mkdir()
    errors = [PermissionError(13, "Permission denied", str(locked))]
    real_walk = cli_context_files.os.walk

    def _walk(top: Any, **kwargs: Any) -> Any:
        onerror = kwargs.get("onerror")
        if onerror is not None:
            for error in errors:
                onerror(error)
        return real_walk(top, **kwargs)

    monkeypatch.setattr(cli_context_files.os, "walk", _walk)

    result, spawned = _attempt(ctx, monkeypatch)

    _assert_refused(result, "could not be read")
    assert not spawned


def test_a_repository_past_the_walk_limit_counts_as_holding_a_file(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    ctx = _ctx(tmp_path)
    for index in range(5):
        _write(_checkout(tmp_path) / f"f{index}.py")
    monkeypatch.setattr(cli_context_files, "_MAX_WALK_ENTRIES", 2)

    result, spawned = _attempt(ctx, monkeypatch)

    _assert_refused(result, "too large")
    assert not spawned


# ---------------------------------------------------------------------------
# Check point 3: after the run, before its result is used
# ---------------------------------------------------------------------------


def test_a_file_appearing_during_an_attempt_discards_its_answer(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """The backstop alone: a path no tool guard covers still ends the attempt refused."""
    ctx = _ctx(tmp_path)

    result, spawned = _attempt(
        ctx, monkeypatch, during=lambda: _write(_checkout(tmp_path) / "lib" / "GEMINI.md")
    )

    assert spawned
    _assert_refused(result, "GEMINI.md")
    assert result.output is None
    assert ctx.tool_state.gemini_tree_refusal == result.error


def _run_driver(ctx: Any, monkeypatch: MonkeyPatch, once: Any) -> Any:
    async def _fake_install(_token: str | None = None) -> str:
        return "/usr/bin/gemini"

    monkeypatch.setattr(gemini_mod, "_install", _fake_install)
    monkeypatch.setattr(gemini_mod, "_cli_version", lambda _cli: "0.70.0")
    monkeypatch.setattr(gemini_mod, "_run_gemini_once", once)
    monkeypatch.setattr(
        "mergecraft.agents.harness_render.render_for_run",
        lambda _ctx, _harness: type("R", (), {"payload": None, "metadata": {}})(),
    )
    monkeypatch.setattr(
        "mergecraft.agents.harness_render.merge_manifest_metadata", lambda result, _r: result
    )
    return asyncio.run(gemini_mod._run(ctx))


def test_the_end_of_run_check_discards_a_successful_verdict(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """A file on disk when the run ends: no verdict is carried, whatever the model said."""
    ctx = _ctx(tmp_path)

    def _once(**_kwargs: Any) -> Any:
        # Bypasses the per-attempt check, as an unguarded path would.
        _write(_checkout(tmp_path) / "GEMINI.md")
        return gemini_mod.AgentResult(
            success=True, output="approve", terminal_submission_received=True
        )

    async def _loop(_ctx: Any, *, initial: Any, resume: Any) -> Any:
        del resume
        return initial

    async def _finalize(_ctx: Any, result: Any) -> Any:
        # Finalizing would carry the recorded verdict onto the result.
        return replace(result, terminal_submission_received=True)

    monkeypatch.setattr(gemini_mod, "run_post_run_retry_loop", _loop)
    monkeypatch.setattr(gemini_mod, "finalize_agent_result", _finalize)

    result = _run_driver(ctx, monkeypatch, _once)

    _assert_refused(result, "GEMINI.md")
    assert result.terminal_submission_received is False
    assert result.output is None
    assert ctx.tool_state.gemini_tree_guards == {}


def test_the_guard_is_set_while_the_cli_runs(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    ctx = _ctx(tmp_path)
    seen: list[dict[str, int]] = []

    def _once(**_kwargs: Any) -> Any:
        seen.append(dict(ctx.tool_state.gemini_tree_guards))
        return gemini_mod.AgentResult(success=True)

    result = _run_driver(ctx, monkeypatch, _once)

    assert result.success is True
    assert seen == [{str(_checkout(tmp_path)): 1}]
    assert ctx.tool_state.gemini_tree_guards == {}


def test_overlapping_gemini_runs_keep_the_tree_guarded_until_the_last_ends(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Roster peers share one tool state: the first run to end must not unguard the other."""
    from mergecraft.mcp.gemini_tree_guard import enter_gemini_run, leave_gemini_run

    ctx = _ctx(tmp_path)
    other = enter_gemini_run(ctx.tool_state, _checkout(tmp_path))
    seen: list[dict[str, int]] = []

    def _once(**_kwargs: Any) -> Any:
        seen.append(dict(ctx.tool_state.gemini_tree_guards))
        return gemini_mod.AgentResult(success=True)

    _run_driver(ctx, monkeypatch, _once)

    assert seen == [{str(_checkout(tmp_path)): 2}]
    assert ctx.tool_state.gemini_tree_guards == {str(_checkout(tmp_path)): 1}
    leave_gemini_run(ctx.tool_state, other)
    assert ctx.tool_state.gemini_tree_guards == {}


def test_a_refused_run_writes_no_settings_and_starts_no_cli(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    ctx = _ctx(tmp_path)
    _write(_checkout(tmp_path) / "GEMINI.md")

    def _no_cli(**_kwargs: Any) -> Any:
        raise AssertionError("the CLI must not start")

    result = _run_driver(ctx, monkeypatch, _no_cli)

    _assert_refused(result, "GEMINI.md")
    assert not (tmp_path / "run" / ".gemini").exists()


# ---------------------------------------------------------------------------
# A refusal sticks: no retry, resume or continuation turns it into a pass
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("continue_session", [False, True], ids=["retry", "resume"])
def test_after_a_refusal_no_later_attempt_starts_the_cli(
    continue_session: bool, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    ctx = _ctx(tmp_path)
    marker = _checkout(tmp_path) / "GEMINI.md"
    _attempt(ctx, monkeypatch, during=lambda: _write(marker))
    marker.unlink()

    result, spawned = _attempt(ctx, monkeypatch, continue_session=continue_session)

    _assert_refused(result, "GEMINI.md")
    assert not spawned


def test_a_refusal_recorded_by_a_tool_refuses_the_run(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    ctx = _ctx(tmp_path)

    def _tool_refuses() -> None:
        ctx.tool_state.gemini_tree_refusal = "gemini run refused: the tree being checked out"

    result, spawned = _attempt(ctx, monkeypatch, during=_tool_refuses)

    assert spawned
    _assert_refused(result, "checked out")


# ---------------------------------------------------------------------------
# A dependency install begun at run start finishes before the check
# ---------------------------------------------------------------------------


def test_the_driver_waits_for_a_running_install_before_checking(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from mergecraft.mcp.tool_state import DependencyInstallationState

    ctx = _ctx(tmp_path)

    async def _install() -> list[Any]:
        _write(_checkout(tmp_path) / "node_modules" / "pkg" / "GEMINI.md")
        return []

    def _no_cli(**_kwargs: Any) -> Any:
        raise AssertionError("the CLI must not start")

    class _Pending:
        def __await__(self) -> Any:
            return _install().__await__()

    ctx.tool_state.dependency_installation = DependencyInstallationState(
        status="in_progress", promise=_Pending()
    )

    result = _run_driver(ctx, monkeypatch, _no_cli)

    _assert_refused(result, "GEMINI.md")


# ---------------------------------------------------------------------------
# The CLI version
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "reported",
    ["0.71.0", None, "0.70.0-preview.1", "0.70.01", " 0.70.0x"],
    ids=["other", "unreadable", "preview", "prefix", "padded"],
)
def test_a_cli_other_than_the_verified_version_is_refused(
    reported: str | None, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    ctx = _ctx(tmp_path)

    def _no_cli(**_kwargs: Any) -> Any:
        raise AssertionError("the CLI must not start")

    async def _fake_install(_token: str | None = None) -> str:
        return "/usr/bin/gemini"

    monkeypatch.setattr(gemini_mod, "_install", _fake_install)
    monkeypatch.setattr(gemini_mod, "_cli_version", lambda _cli: reported)
    monkeypatch.setattr(gemini_mod, "_run_gemini_once", _no_cli)

    result = asyncio.run(gemini_mod._run(ctx))

    _assert_refused(result, gemini_mod.GEMINI_CLI_VERIFIED_VERSION)


def test_the_version_is_read_once_per_cli(tmp_path: Path) -> None:
    fake = tmp_path / "gemini"
    count = tmp_path / "count"
    fake.write_text(f"#!/bin/sh\necho x >> {count}\necho 0.70.0\n", encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    gemini_mod._cli_version.cache_clear()
    try:
        assert gemini_mod._cli_version(str(fake)) == "0.70.0"
        assert gemini_mod._cli_version(str(fake)) == "0.70.0"
        assert gemini_mod._version_refusal(str(fake)) is None
    finally:
        gemini_mod._cli_version.cache_clear()
    assert count.read_text(encoding="utf-8").count("x") == 1


# ---------------------------------------------------------------------------
# The rule on a commit's file names (used by the checkout guard)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("names", "workdir_rel", "needle"),
    [
        (["src/a.py", "GEMINI.md"], "", "GEMINI.md"),
        (["docs/Gemini.md"], "", "GEMINI.md"),
        (["gemini.md/x"], "", "GEMINI.md"),
        ([".gemini", ".gemini/settings.json"], "", ".gemini/"),
        (["packages/app/.gemini/commands/x.toml"], "packages/app", ".gemini/"),
        ([".gemini/.env"], "packages/app", ".gemini/.env"),
        (["packages/.gemini/.env"], "packages/app", ".gemini/.env"),
    ],
    ids=["root", "case", "directory", "project", "subdir-project", "root-env", "parent-env"],
)
def test_names_that_trip_the_rule(names: list[str], workdir_rel: str, needle: str) -> None:
    reason = cli_context_files.names_refusal(names, workdir_rel)

    assert reason is not None
    assert needle in reason


def test_names_that_do_not_trip_the_rule() -> None:
    names = ["src/a.py", ".gemini/commands/x.toml", "AGENTS.md", "docs/geminiXmd"]

    assert cli_context_files.names_refusal(names, "packages/app") is None


# ---------------------------------------------------------------------------
# The guard ends with the run; a refusal stops the CLI and sticks
# ---------------------------------------------------------------------------


def test_the_guard_is_removed_when_the_run_raises(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    ctx = _ctx(tmp_path)

    def _boom(**_kwargs: Any) -> Any:
        raise RuntimeError("driver failure")

    with pytest.raises(RuntimeError, match="driver failure"):
        _run_driver(ctx, monkeypatch, _boom)

    assert ctx.tool_state.gemini_tree_guards == {}


def test_a_sticky_refusal_keeps_gemini_from_starting_again_in_the_run(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Another reviewer may have checked out a clean tree since; Gemini stays refused."""
    ctx = _ctx(tmp_path)
    ctx.tool_state.gemini_tree_refusal = "gemini run refused: an earlier check"

    def _no_cli(**_kwargs: Any) -> Any:
        raise AssertionError("the CLI must not start")

    result = _run_driver(ctx, monkeypatch, _no_cli)

    _assert_refused(result, "an earlier check")
    assert ctx.tool_state.gemini_tree_guards == {}


def test_a_refusal_set_mid_run_stops_the_cli_at_its_next_event(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from mergecraft.agents._stream_consumer import StreamSpanAccumulator

    ctx = _ctx(tmp_path)
    specs: list[Any] = []

    def _capture(spec: Any, _ctx: Any) -> Any:
        specs.append(spec)
        return gemini_mod.AgentResult(success=True)

    monkeypatch.setattr(gemini_mod, "run_cli_attempt", _capture)
    gemini_mod._run_gemini_streaming(cmd=["gemini"], ctx=ctx, model=None, prompt="p")
    handler = specs[0].handler
    accumulator = StreamSpanAccumulator(agent_name="gemini")

    # The halt does not depend on what the event says; any event will do.
    handler(accumulator, {})
    assert accumulator.halt_reason is None
    ctx.tool_state.gemini_tree_refusal = "gemini run refused: checkout refused"
    handler(accumulator, {})

    assert accumulator.halt_reason == "gemini run refused: checkout refused"


def test_the_cli_marks_its_calls_on_its_roles_own_route(tmp_path: Path) -> None:
    """Same route and token as before, plus the Gemini caller header beside the token."""
    import json

    from mergecraft.mcp.endpoints import GEMINI_CALLER_HEADER

    ctx = replace(
        _ctx(tmp_path),
        mcp_server_url="http://127.0.0.1:9/mcp/reviewer",
        mcp_auth_token="placeholder-agent-token",
    )
    settings = json.loads(Path(gemini_mod.write_mcp_config(ctx)).read_text(encoding="utf-8"))

    server = settings["mcpServers"]["mergecraft"]
    assert server["httpUrl"] == "http://127.0.0.1:9/mcp/reviewer"
    assert server["headers"]["Authorization"] == "Bearer ${MERGECRAFT_MCP_TOKEN}"
    assert gemini_mod._build_env(ctx)["MERGECRAFT_MCP_TOKEN"] == "placeholder-agent-token"
    assert server["headers"][GEMINI_CALLER_HEADER] == "1"


def test_env_files_above_the_resolved_working_directory_are_found(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """The CLI walks up from the real path; a link to the checkout does not hide its parents."""
    real_parent = tmp_path / "real"
    checkout = real_parent / "checkout"
    checkout.mkdir(parents=True)
    (checkout / ".git").mkdir()
    _write(real_parent / ".gemini" / ".env", "PLACEHOLDER=1\n")
    linked = tmp_path / "elsewhere" / "link"
    linked.parent.mkdir()
    linked.symlink_to(checkout)
    run_tmp = tmp_path / "run"
    run_tmp.mkdir()
    ctx = replace(make_agent_run_context(linked, resolved_model=None), tmpdir=str(run_tmp))

    result, spawned = _attempt(ctx, monkeypatch)

    _assert_refused(result, ".gemini/.env")
    assert not spawned


# ---------------------------------------------------------------------------
# Writes that began before the Gemini run took its guard
# ---------------------------------------------------------------------------


def test_the_pre_run_check_waits_for_an_in_flight_write_and_sees_it(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """A peer's in-place operation started first; the check runs after it finished."""
    import threading

    from mergecraft.mcp import gemini_tree_guard

    ctx = _ctx(tmp_path)
    ctx.tool_state.in_place_operations = 1
    guarded = threading.Event()
    real_enter = gemini_tree_guard.enter_gemini_run

    def _enter(tool_state: Any, workdir: Path) -> str:
        key = real_enter(tool_state, workdir)
        guarded.set()
        return key

    def _peer_finishes() -> None:
        # The peer's write lands only after the Gemini run has taken its guard.
        assert guarded.wait(timeout=30)
        _write(_checkout(tmp_path) / "build" / "GEMINI.md")
        ctx.tool_state.in_place_operations = 0

    def _no_cli(**_kwargs: Any) -> Any:
        raise AssertionError("the CLI must not start")

    monkeypatch.setattr(gemini_tree_guard, "enter_gemini_run", _enter)
    peer = threading.Thread(target=_peer_finishes)
    peer.start()
    try:
        result = _run_driver(ctx, monkeypatch, _no_cli)
    finally:
        peer.join()

    _assert_refused(result, "GEMINI.md")
    assert ctx.tool_state.gemini_tree_guards == {}


def test_an_in_flight_write_that_does_not_end_refuses_the_run(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from mergecraft.mcp import gemini_tree_guard

    ctx = _ctx(tmp_path)
    ctx.tool_state.in_place_operations = 1
    monkeypatch.setattr(gemini_tree_guard, "_IN_FLIGHT_WAIT_S", 0.2)

    def _no_cli(**_kwargs: Any) -> Any:
        raise AssertionError("the CLI must not start")

    result = _run_driver(ctx, monkeypatch, _no_cli)

    _assert_refused(result, "still running")


def test_a_peers_live_background_process_refuses_the_run(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    import os

    from mergecraft.mcp.tool_state import BackgroundProcess

    ctx = _ctx(tmp_path)
    ctx.tool_state.background_processes["bg-1"] = BackgroundProcess(
        pid=os.getpid(), output_path="", pid_path=""
    )

    def _no_cli(**_kwargs: Any) -> Any:
        raise AssertionError("the CLI must not start")

    result = _run_driver(ctx, monkeypatch, _no_cli)

    _assert_refused(result, "background process")


def test_a_background_process_of_another_user_counts_as_running(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Signalling a process another user owns is denied; the process still exists."""
    import os

    from mergecraft.mcp import gemini_tree_guard
    from mergecraft.mcp.tool_state import BackgroundProcess

    ctx = _ctx(tmp_path)
    ctx.tool_state.background_processes["bg-1"] = BackgroundProcess(
        pid=4242, output_path="", pid_path=""
    )

    def _denied(pid: int, signal: int) -> None:
        assert (pid, signal) == (4242, 0)
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "kill", _denied)

    assert gemini_tree_guard._live_background_processes(ctx.tool_state) is True


def test_a_background_process_that_exited_does_not_count(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    import os

    from mergecraft.mcp import gemini_tree_guard
    from mergecraft.mcp.tool_state import BackgroundProcess

    ctx = _ctx(tmp_path)
    ctx.tool_state.background_processes["bg-1"] = BackgroundProcess(
        pid=4242, output_path="", pid_path=""
    )

    def _gone(_pid: int, _signal: int) -> None:
        raise ProcessLookupError(3, "No such process")

    monkeypatch.setattr(os, "kill", _gone)

    assert gemini_tree_guard._live_background_processes(ctx.tool_state) is False
