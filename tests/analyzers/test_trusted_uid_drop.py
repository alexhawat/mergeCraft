"""Trusted-tier catalog analyzers drop to the agent UID and own their scratch (#878).

The non-root tests pin that the drop is *requested* and that scratch ownership is
handed to the drop target before the payload starts. The root-gated test proves it
end to end on the privileged Linux backend.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from mergecraft.analyzers import sandbox as sandbox_mod
from mergecraft.analyzers.resolve import AnalyzerPlan
from mergecraft.analyzers.run import run_plan
from tests.analyzers.support import patch_analyzer_spawn
from tests.uid_drop_support import make_traversable_for_dropped_uid

_DROP_UID = 4242
_DROP_GID = 4343
_DROP_PREFIX = ["setpriv", "--no-new-privs", f"--reuid={_DROP_UID}", f"--regid={_DROP_GID}"]


def _trusted_context(tmp_path: Path) -> sandbox_mod.SandboxContext:
    scratch = tmp_path / ".mergecraft" / "analyzer-scratch" / "jscpd"
    scratch.mkdir(parents=True)
    (scratch / "home").mkdir()
    (scratch / "home" / "cache.db").write_text("x", encoding="utf-8")
    return sandbox_mod.SandboxContext(
        repo_root=tmp_path,
        scratch_dir=scratch,
        timeout_s=30,
        memory_mb=256,
        max_processes=8,
        read_only_source=False,
        source_mount_read_only=False,
        network_allowlist=[],
        network_default="deny",
    )


def _plan(tmp_path: Path, scratch: Path) -> AnalyzerPlan:
    return AnalyzerPlan(
        manifest_id="jscpd",
        argv=(sys.executable, "-c", "pass"),
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", "HOME": "/github/home"},
        mode="repo-native",
    )


@pytest.fixture
def pretend_root(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    seen: dict[str, Any] = {"chowned": [], "argv": None, "env": None}
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(sandbox_mod, "build_privilege_drop_argv", lambda **_kw: list(_DROP_PREFIX))
    monkeypatch.setattr(sandbox_mod, "resolve_drop_target_uid", lambda: _DROP_UID)
    monkeypatch.setattr(sandbox_mod, "resolve_drop_target_gid", lambda: _DROP_GID)

    def _record_chown(path: Any, uid: int, gid: int, *_a: Any, **_kw: Any) -> None:
        seen["chowned"].append((str(path), uid, gid))

    monkeypatch.setattr(os, "chown", _record_chown)
    monkeypatch.setattr(os, "lchown", _record_chown, raising=False)

    def _record_entry(_target: Any, *, dir_fd: Any, uid: int, gid: int, display: str) -> None:
        _ = dir_fd
        seen["chowned"].append((display, uid, gid))

    # The hand-over re-owns through directory fds; ``display`` is the entry's path.
    monkeypatch.setattr(sandbox_mod, "_chown_entry", _record_entry)

    def _run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen["argv"] = list(argv)
        seen["env"] = kwargs.get("env")
        return subprocess.CompletedProcess(argv, 0, "", "")

    patch_analyzer_spawn(monkeypatch, _run)
    return seen


def test_trusted_catalog_analyzer_is_launched_behind_the_identity_drop(
    tmp_path: Path, pretend_root: dict[str, Any]
) -> None:
    context = _trusted_context(tmp_path)

    run_plan(_plan(tmp_path, context.scratch_dir), sandbox_context=context)

    argv = pretend_root["argv"]
    assert argv is not None
    assert argv[: len(_DROP_PREFIX)] == _DROP_PREFIX
    assert argv[len(_DROP_PREFIX) :] == [sys.executable, "-c", "pass"]


def test_scratch_tree_is_handed_to_the_drop_target_before_the_payload_runs(
    tmp_path: Path, pretend_root: dict[str, Any]
) -> None:
    context = _trusted_context(tmp_path)

    run_plan(_plan(tmp_path, context.scratch_dir), sandbox_context=context)

    owned = {
        path for path, uid, gid in pretend_root["chowned"] if (uid, gid) == (_DROP_UID, _DROP_GID)
    }
    assert str(context.scratch_dir) in owned
    assert str(context.scratch_dir / "home") in owned
    assert str(context.scratch_dir / "home" / "cache.db") in owned
    # The checkout itself is never re-owned by the analyzer runner.
    assert str(tmp_path) not in owned


def test_dropped_payload_gets_a_writable_home(tmp_path: Path, pretend_root: dict[str, Any]) -> None:
    context = _trusted_context(tmp_path)

    run_plan(_plan(tmp_path, context.scratch_dir), sandbox_context=context)

    env = pretend_root["env"]
    assert env is not None
    assert Path(env["HOME"]).is_relative_to(context.scratch_dir)


def test_symlinked_scratch_entries_are_never_followed_by_the_chown(
    tmp_path: Path, pretend_root: dict[str, Any]
) -> None:
    """A PR-planted symlink inside scratch must not re-own a path outside the checkout."""
    context = _trusted_context(tmp_path)
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    (context.scratch_dir / "escape").symlink_to(outside, target_is_directory=True)

    run_plan(_plan(tmp_path, context.scratch_dir), sandbox_context=context)

    touched = [path for path, _uid, _gid in pretend_root["chowned"]]
    assert touched
    assert not any(path.startswith(str(outside)) for path in touched)


def test_no_drop_is_requested_off_the_root_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context = _trusted_context(tmp_path)
    captured: dict[str, Any] = {}
    monkeypatch.setattr(os, "geteuid", lambda: 1000)

    def _run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured["argv"] = list(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    patch_analyzer_spawn(monkeypatch, _run)

    run_plan(_plan(tmp_path, context.scratch_dir), sandbox_context=context)

    assert captured["argv"] == [sys.executable, "-c", "pass"]


def test_unlandable_drop_is_a_named_unavailable_not_a_root_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fail closed: when the drop cannot land the analyzer does not run as root."""
    from mergecraft.main import _ConfigurationError

    context = _trusted_context(tmp_path)
    launched: list[list[str]] = []
    monkeypatch.setattr(os, "geteuid", lambda: 0)

    def _cannot_drop(**_kw: Any) -> list[str]:
        msg = "setpriv is not on PATH"
        raise _ConfigurationError(msg)

    monkeypatch.setattr(sandbox_mod, "build_privilege_drop_argv", _cannot_drop)

    def _run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        launched.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, "", "")

    patch_analyzer_spawn(monkeypatch, _run)

    outcome = run_plan(_plan(tmp_path, context.scratch_dir), sandbox_context=context)

    assert launched == []
    assert outcome.status == "unavailable"
    assert "setpriv" in outcome.output


def test_static_check_runs_are_not_dropped_twice(
    tmp_path: Path, pretend_root: dict[str, Any]
) -> None:
    """Static gates build their own drop prefix and pass no sandbox context."""
    plan = AnalyzerPlan(
        manifest_id="lint",
        argv=(*_DROP_PREFIX, sys.executable, "-c", "pass"),
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin"},
        mode="repo-native",
    )

    run_plan(plan, sandbox_context=None)

    argv = pretend_root["argv"]
    assert argv.count("setpriv") == 1


_ROOT_REASON = "requires euid 0, Linux and setpriv — runs in the action image"
_ROOT_READY = (
    sys.platform == "linux" and os.geteuid() == 0 and shutil.which("setpriv") is not None
    if hasattr(os, "geteuid")
    else False
)


def _privileged_lane() -> bool:
    """Inside the lane built for this test, a missing precondition fails, not skips."""
    return os.environ.get("MERGECRAFT_PRIVILEGED_LANE") == "1"


@pytest.mark.skipif(not _ROOT_READY and not _privileged_lane(), reason=_ROOT_REASON)
def test_root_backend_trusted_analyzer_payload_runs_unprivileged_and_writes_scratch(
    tmp_path: Path,
) -> None:
    """Root-gated: the payload is UID != 0 and can still write its (re-owned) scratch."""
    if not _ROOT_READY:
        pytest.fail(
            f"MERGECRAFT_PRIVILEGED_LANE=1 but the lane cannot run this test: {_ROOT_REASON}"
        )
    # pytest's tmp base is root-owned 0700; the dropped uid must be able to
    # traverse down to its scratch (#1015). Open the chain before the leaf.
    make_traversable_for_dropped_uid(tmp_path)
    os.chmod(tmp_path, 0o755)
    context = _trusted_context(tmp_path)
    scratch = context.scratch_dir
    script = f'id -u > "{scratch}/uid.txt" && touch "{scratch}/home/probe" && echo WROTE'
    plan = AnalyzerPlan(
        manifest_id="jscpd",
        argv=("/bin/sh", "-c", script),
        cwd=tmp_path,
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"},
        mode="repo-native",
    )

    outcome = run_plan(plan, sandbox_context=context)

    assert outcome.status == "passed", outcome.output
    assert "WROTE" in outcome.output
    assert (scratch / "uid.txt").read_text(encoding="utf-8").strip() != "0"


def test_base_worktree_is_handed_to_the_drop_target_on_the_root_backend(
    tmp_path: Path, pretend_root: dict[str, Any]
) -> None:
    """Baseline suppression runs analyzers on a root-owned ``mkdtemp`` checkout."""
    from mergecraft.analyzers.baseline_suppression import _hand_worktree_to_drop_target

    worktree = tmp_path / "base"
    (worktree / "src").mkdir(parents=True)
    (worktree / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")

    _hand_worktree_to_drop_target(worktree)

    owned = {
        path for path, uid, gid in pretend_root["chowned"] if (uid, gid) == (_DROP_UID, _DROP_GID)
    }
    assert {str(worktree), str(worktree / "src"), str(worktree / "src" / "a.py")} <= owned


def test_base_worktree_is_untouched_off_the_root_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.analyzers.baseline_suppression import _hand_worktree_to_drop_target

    calls: list[str] = []
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setattr(os, "lchown", lambda path, *_a: calls.append(str(path)), raising=False)
    monkeypatch.setattr(
        sandbox_mod, "_chown_entry", lambda _t, **kw: calls.append(str(kw["display"]))
    )

    _hand_worktree_to_drop_target(tmp_path)

    assert calls == []


# ------------------------------------------------------------------ fd-relative hand-over


def _recorded_hand_over(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    touched: list[str] = []

    def _record(_target: Any, *, dir_fd: Any, uid: int, gid: int, display: str) -> None:
        _ = (dir_fd, uid, gid)
        touched.append(display)

    monkeypatch.setattr(sandbox_mod, "_chown_entry", _record)
    return touched


def test_hand_over_reowns_the_whole_tree_through_directory_fds(tmp_path: Path) -> None:
    """Real ``chown`` to our own uid/gid: the fd-relative walk works end to end."""
    scratch = tmp_path / ".mergecraft" / "analyzer-scratch" / "jscpd"
    (scratch / "home" / "deep").mkdir(parents=True)
    (scratch / "home" / "deep" / "cache.db").write_text("x", encoding="utf-8")

    sandbox_mod.hand_tree_to_drop_target(
        scratch, boundary=tmp_path, uid=os.getuid(), gid=os.getgid()
    )
    assert (scratch / "home/deep/cache.db").read_text(encoding="utf-8") == "x"


def test_hand_over_names_every_entry_it_reowns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scratch = tmp_path / ".mergecraft" / "analyzer-scratch" / "jscpd"
    (scratch / "home").mkdir(parents=True)
    (scratch / "home" / "cache.db").write_text("x", encoding="utf-8")
    touched = _recorded_hand_over(monkeypatch)

    sandbox_mod.hand_tree_to_drop_target(scratch, boundary=tmp_path, uid=1, gid=1)

    assert set(touched) == {
        str(scratch),
        str(scratch / "home"),
        str(scratch / "home" / "cache.db"),
    }


def test_a_symlinked_parent_of_scratch_is_refused_before_anything_is_reowned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An agent-UID process can swap a parent for a link: the walk must not follow it."""
    checkout = tmp_path / "checkout"
    outside = tmp_path / "outside"
    (outside / "jscpd").mkdir(parents=True)
    (outside / "jscpd" / "victim").write_text("x", encoding="utf-8")
    (checkout / ".mergecraft").mkdir(parents=True)
    (checkout / ".mergecraft" / "analyzer-scratch").symlink_to(outside, target_is_directory=True)
    touched = _recorded_hand_over(monkeypatch)

    with pytest.raises(OSError, match="not a plain directory"):
        sandbox_mod.hand_tree_to_drop_target(
            checkout / ".mergecraft" / "analyzer-scratch" / "jscpd",
            boundary=checkout,
            uid=1,
            gid=1,
        )

    assert touched == []


def test_a_root_outside_the_boundary_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    touched = _recorded_hand_over(monkeypatch)

    with pytest.raises(OSError, match="outside"):
        sandbox_mod.hand_tree_to_drop_target(
            tmp_path / "checkout" / ".." / "elsewhere", boundary=tmp_path / "checkout", uid=1, gid=1
        )

    assert touched == []
