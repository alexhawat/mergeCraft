"""In-place writers and the Gemini run's guard are ordered one way or the other.

A tool that may write into the checkout registers as in flight and reads the
Gemini guards in one step, under the lock the Gemini run takes its guard
under. Either the writer registered first, and the Gemini run waits for it
before its pre-run check (which then sees what it wrote), or the guard was
taken first, and the writer decides on it before writing. These tests drive
both orders step by step: the Gemini side runs on its own thread and loop, as
the driver does, and each step waits for an event the other side sets.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

import pytest
from tests.mcp.test_checkout import _ctx_for, _StubGitHub
from tests.mcp.test_gemini_tree_guard import _PLANTS, _origin_with_pr, _static_ctx

from mergecraft.context.cli_context_files import tree_refusal
from mergecraft.mcp import checkout, gemini_tree_guard, static_checks
from mergecraft.mcp.checkout import checkout_pr_tool
from mergecraft.mcp.gemini_tree_guard import (
    enter_gemini_run,
    leave_gemini_run,
    settle_in_place_operations,
)

_STEP_TIMEOUT_S = 30.0


class _ObservedState:
    """The tool state as the Gemini run's wait reads it, telling when it waits."""

    def __init__(self, tool_state: Any, waiting: threading.Event) -> None:
        self._tool_state = tool_state
        self._waiting = waiting

    @property
    def in_place_operations(self) -> int:
        count = int(self._tool_state.in_place_operations)
        if count > 0:
            self._waiting.set()
        return count

    def __getattr__(self, name: str) -> Any:
        return getattr(self._tool_state, name)


class _GeminiSide:
    """The driver's run start: take the guard, wait for writers, check the tree."""

    def __init__(self, tool_state: Any, workdir: Path, home: Path) -> None:
        self.tool_state = tool_state
        self.workdir = workdir
        self.home = home
        self.go = threading.Event()
        self.guard_taken = threading.Event()
        # Set once the run either waits for a writer or has made its check.
        self.progressed = threading.Event()
        # The guard stays taken, as for the CLI run, until the test ends it.
        self.release = threading.Event()
        self.settled: str | None = "not run"
        self.pre_run_refusal: str | None = "not run"
        self._thread = threading.Thread(target=self._main, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _main(self) -> None:
        asyncio.run(self._run())

    async def _run(self) -> None:
        assert self.go.wait(_STEP_TIMEOUT_S)
        key = enter_gemini_run(self.tool_state, self.workdir)
        self.guard_taken.set()
        try:
            self.settled = await settle_in_place_operations(
                _ObservedState(self.tool_state, self.progressed), timeout_s=_STEP_TIMEOUT_S
            )
            self.pre_run_refusal = tree_refusal(self.workdir, self.home)
            self.progressed.set()
            assert self.release.wait(_STEP_TIMEOUT_S)
        finally:
            leave_gemini_run(self.tool_state, key)
            self.progressed.set()

    def take_guard_now(self) -> None:
        self.go.set()
        assert self.guard_taken.wait(_STEP_TIMEOUT_S)

    def interleave(self) -> None:
        """Take the guard and let the run go as far as it can before returning."""
        self.take_guard_now()
        assert self.progressed.wait(_STEP_TIMEOUT_S)

    async def finish(self) -> None:
        self.release.set()
        await asyncio.to_thread(self._thread.join, _STEP_TIMEOUT_S)
        assert not self._thread.is_alive()


@pytest.fixture(autouse=True)
def _fast_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gemini_tree_guard, "_IN_FLIGHT_POLL_S", 0.01)


# ---------------------------------------------------------------------------
# checkout_pr
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_checkout_registered_before_the_guard_is_waited_for_and_seen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Gemini run takes its guard after the peer's guard check, before it writes."""
    repo, head = _origin_with_pr(tmp_path, _PLANTS["root"])
    ctx = _ctx_for(repo, _StubGitHub(head_sha=head, reviews=[]), tmp_path, mode="Review")
    gemini = _GeminiSide(ctx.tool_state, repo, Path(ctx.tmpdir))
    gemini.start()
    real_check = checkout.refuse_checkout_target

    def _check_then_interleave(*args: Any, **kwargs: Any) -> None:
        real_check(*args, **kwargs)
        gemini.interleave()

    monkeypatch.setattr(checkout, "refuse_checkout_target", _check_then_interleave)

    result = await checkout_pr_tool(ctx).execute({"pull_number": 1})
    await gemini.finish()

    assert result.is_error is False, result.content[0]["text"]
    assert (repo / "GEMINI.md").is_file()
    assert gemini.settled is None
    # The run waited for the checkout, so its check saw the file.
    assert gemini.pre_run_refusal is not None
    assert ctx.tool_state.in_place_operations == 0


@pytest.mark.asyncio
async def test_a_checkout_after_the_guard_ends_the_gemini_run_before_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, head = _origin_with_pr(tmp_path, _PLANTS["root"])
    ctx = _ctx_for(repo, _StubGitHub(head_sha=head, reviews=[]), tmp_path, mode="Review")
    gemini = _GeminiSide(ctx.tool_state, repo, Path(ctx.tmpdir))
    gemini.start()
    gemini.take_guard_now()
    sticky_at_write: list[str | None] = []
    real_git = checkout._run_git

    def _observe_write(args: list[str], *rest: Any, **kwargs: Any) -> Any:
        if args[:1] == ["checkout"]:
            sticky_at_write.append(ctx.tool_state.gemini_tree_refusal)
        return real_git(args, *rest, **kwargs)

    monkeypatch.setattr(checkout, "_run_git", _observe_write)

    result = await checkout_pr_tool(ctx).execute({"pull_number": 1})
    await gemini.finish()

    assert result.is_error is False, result.content[0]["text"]
    assert len(sticky_at_write) == 1
    assert sticky_at_write[0] is not None
    assert sticky_at_write[0].startswith("gemini run refused:")


# ---------------------------------------------------------------------------
# run_static_checks in place
# ---------------------------------------------------------------------------


class _Baseline:
    def __init__(self, at_boundary: Any) -> None:
        self._at_boundary = at_boundary

    def before_boundary(self, _operation: str) -> None:
        self._at_boundary()

    def after_boundary(self) -> None:
        return None


def _peer_static_ctx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Path]:
    ctx, _seen = _static_ctx(tmp_path, monkeypatch, "trusted")
    repo = Path(ctx.tool_state.repos[next(iter(ctx.tool_state.repos))].dir)
    # ``_static_ctx`` takes a guard; these tests take it on the Gemini side.
    leave_gemini_run(ctx.tool_state, str(repo))
    assert not ctx.tool_state.gemini_tree_guards
    return ctx, repo


@pytest.mark.asyncio
async def test_gates_registered_before_the_guard_are_waited_for_and_seen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Gemini run takes its guard while the peer's gates wait at the boundary."""
    ctx, repo = _peer_static_ctx(tmp_path, monkeypatch)
    gemini = _GeminiSide(ctx.tool_state, repo, Path(ctx.tmpdir))
    gemini.start()
    ctx.tool_state.review_tree_baseline = _Baseline(gemini.interleave)

    def _gates_write(*_args: Any, **_kwargs: Any) -> list[Any]:
        (repo / "GEMINI.md").write_text("x\n", encoding="utf-8")
        return []

    monkeypatch.setattr(static_checks, "run_checks", _gates_write)

    result = await static_checks.run_static_checks_tool(ctx).execute({})
    await gemini.finish()

    assert result.is_error is False, result.content[0]["text"]
    assert gemini.settled is None
    # The run waited for the gates, so its check saw the file.
    assert gemini.pre_run_refusal is not None
    assert ctx.tool_state.in_place_operations == 0


@pytest.mark.asyncio
async def test_gates_after_the_guard_end_the_gemini_run_before_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, repo = _peer_static_ctx(tmp_path, monkeypatch)
    gemini = _GeminiSide(ctx.tool_state, repo, Path(ctx.tmpdir))
    gemini.start()
    gemini.take_guard_now()
    sticky_at_write: list[str | None] = []

    def _gates_write(*_args: Any, **_kwargs: Any) -> list[Any]:
        sticky_at_write.append(ctx.tool_state.gemini_tree_refusal)
        (repo / "GEMINI.md").write_text("x\n", encoding="utf-8")
        return []

    monkeypatch.setattr(static_checks, "run_checks", _gates_write)

    result = await static_checks.run_static_checks_tool(ctx).execute({})
    await gemini.finish()

    assert result.is_error is False, result.content[0]["text"]
    assert len(sticky_at_write) == 1
    assert sticky_at_write[0] is not None
    assert sticky_at_write[0].startswith("gemini run refused:")


# ---------------------------------------------------------------------------
# Registration and the guard table share one lock
# ---------------------------------------------------------------------------


class _RecordingLock:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.held = False

    def __enter__(self) -> None:
        self._lock.acquire()
        self.held = True

    def __exit__(self, *_exc: object) -> None:
        self.held = False
        self._lock.release()


class _LockedGuards(dict[str, int]):
    """The guard table, failing any read or write made without the lock held."""

    def __init__(self, lock: _RecordingLock) -> None:
        super().__init__()
        self._lock = lock

    def _check(self) -> None:
        assert self._lock.held, "the guard table was used without the lock"

    def __setitem__(self, key: str, value: int) -> None:
        self._check()
        super().__setitem__(key, value)

    def get(self, key: str, default: Any = None) -> Any:
        self._check()
        return super().get(key, default)

    def pop(self, key: str, default: Any = None) -> Any:
        self._check()
        return super().pop(key, default)

    def __iter__(self) -> Any:
        self._check()
        return super().__iter__()


def test_the_guard_and_registration_share_one_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A guard cannot be taken between an operation's registration and its read."""
    lock = _RecordingLock()
    monkeypatch.setattr(gemini_tree_guard, "_IN_PLACE_LOCK", lock)
    ctx = _ctx_for(tmp_path, _StubGitHub(head_sha="0" * 40, reviews=[]), tmp_path, mode="Review")
    ctx.tool_state.gemini_tree_guards = _LockedGuards(lock)

    key = enter_gemini_run(ctx.tool_state, tmp_path / "elsewhere")
    guards = gemini_tree_guard.begin_in_place(ctx)
    gemini_tree_guard.end_in_place(ctx)
    leave_gemini_run(ctx.tool_state, key)

    assert guards == [tmp_path / "elsewhere"]
    assert dict.__len__(ctx.tool_state.gemini_tree_guards) == 0
    assert ctx.tool_state.in_place_operations == 0


@pytest.mark.parametrize("operation", ["a write", None])
def test_a_peers_registration_on_a_guarded_tree_ends_the_run_unless_it_decides_itself(
    tmp_path: Path, operation: str | None
) -> None:
    ctx = _ctx_for(tmp_path, _StubGitHub(head_sha="0" * 40, reviews=[]), tmp_path, mode="Review")
    key = enter_gemini_run(ctx.tool_state, tmp_path)

    with gemini_tree_guard.in_place_operation(ctx, operation=operation):
        assert ctx.tool_state.in_place_operations == 1
    leave_gemini_run(ctx.tool_state, key)

    assert ctx.tool_state.in_place_operations == 0
    assert (ctx.tool_state.gemini_tree_refusal is not None) is (operation is not None)


# ---------------------------------------------------------------------------
# The shell, dependency installation and checkout_repo register first too
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_peers_shell_command_is_registered_and_ends_the_run_before_it_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.support.tool_context import give_review_scope

    from mergecraft.mcp import shared, shell

    monkeypatch.setattr(shared, "guard_mutating_tool", lambda *_a, **_kw: None)
    repo, head = _origin_with_pr(tmp_path, lambda work: None)
    ctx = give_review_scope(
        _ctx_for(repo, _StubGitHub(head_sha=head, reviews=[]), tmp_path, mode="Review")
    )
    key = enter_gemini_run(ctx.tool_state, repo)
    at_run: list[tuple[int, str | None]] = []

    def _foreground(*_args: Any, **_kwargs: Any) -> tuple[bytes, bytes, int, bool]:
        at_run.append((ctx.tool_state.in_place_operations, ctx.tool_state.gemini_tree_refusal))
        return b"", b"", 0, False

    monkeypatch.setattr(shell, "_run_foreground", _foreground)

    result = await shell.shell_tool(ctx).execute({"command": "true", "description": "x"})
    leave_gemini_run(ctx.tool_state, key)

    assert result.is_error is False, result.content[0]["text"]
    assert len(at_run) == 1
    count, sticky = at_run[0]
    assert count == 1
    assert sticky is not None
    assert ctx.tool_state.in_place_operations == 0


def test_a_refused_installation_leaves_nothing_registered(tmp_path: Path) -> None:
    from mergecraft.mcp.dependencies import start_installation
    from mergecraft.mcp.gemini_tree_guard import bind_gemini_caller

    repo, head = _origin_with_pr(tmp_path, lambda work: None)
    ctx = _ctx_for(repo, _StubGitHub(head_sha=head, reviews=[]), tmp_path, mode="Review")
    key = enter_gemini_run(ctx.tool_state, repo)

    with bind_gemini_caller(), pytest.raises(RuntimeError, match="gemini run refused:"):
        start_installation(ctx)
    leave_gemini_run(ctx.tool_state, key)

    assert ctx.tool_state.in_place_operations == 0


@pytest.mark.asyncio
async def test_an_installation_stays_registered_until_it_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.mcp import dependencies

    ctx = _ctx_for(tmp_path, _StubGitHub(head_sha="0" * 40, reviews=[]), tmp_path, mode="Review")
    release = asyncio.Event()

    async def _prep(_options: Any) -> list[Any]:
        await release.wait()
        return []

    monkeypatch.setattr(dependencies, "run_prep_phase", _prep)

    dependencies.start_installation(ctx)
    assert ctx.tool_state.in_place_operations == 1
    release.set()
    state = ctx.tool_state.dependency_installation
    assert state is not None
    await state.promise

    assert ctx.tool_state.in_place_operations == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("clone_fails", [False, True], ids=["clone", "failed-clone"])
async def test_a_checkout_repo_clone_is_registered_while_it_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clone_fails: bool
) -> None:
    """A Gemini run taking its guard during the clone waits for it to end."""
    from mergecraft.mcp import xrepo
    from mergecraft.types import XrepoConfig

    repo, head = _origin_with_pr(tmp_path, lambda work: None)
    ctx = _ctx_for(repo, _StubGitHub(head_sha=head, reviews=[]), tmp_path, mode="Review")
    ctx.xrepo = XrepoConfig(mode="explicit", read=["demo2"], write=[])
    gemini = _GeminiSide(ctx.tool_state, repo, Path(ctx.tmpdir))
    gemini.start()
    during_clone: list[tuple[int, str | None]] = []

    async def _get_repo(*_args: Any, **_kwargs: Any) -> dict[str, str]:
        gemini.interleave()
        during_clone.append((ctx.tool_state.in_place_operations, gemini.pre_run_refusal))
        if clone_fails:
            raise RuntimeError("clone failed")
        return {"default_branch": "main"}

    monkeypatch.setattr(type(ctx.scm), "get_repo", _get_repo, raising=False)
    monkeypatch.setattr(xrepo, "_run_git", lambda *_a, **_kw: "")

    result = await xrepo.checkout_repo_tool(ctx).execute({"repo": "demo2"})
    await gemini.finish()

    assert result.is_error is clone_fails, result.content[0]["text"]
    # The Gemini run was still waiting, its check not yet made, while the clone ran.
    assert during_clone == [(1, "not run")]
    assert gemini.settled is None
    assert gemini.pre_run_refusal is None
    assert ctx.tool_state.in_place_operations == 0
