"""Concurrency contract for the shared pip cache used by managed analyzers.

``provision_pip_script`` installs into a cache root every process on the machine
shares. Two workers provisioning the same package at once used to interleave —
one walked ``bin/`` with ``rmtree`` while the other was still writing into it —
which surfaced as ``[Errno 39] Directory not empty: 'bin'`` and a silently
``skipped`` analyzer. These tests pin the locking and the atomic publish.

Module: tests.analyzers.test_pip_provision_lock
"""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest

from mergecraft.analyzers import pattern
from tests.support.waiting import wait_until


class _FakeSubprocess:
    """Stand-in for the ``subprocess`` module that fabricates a valid install."""

    def __init__(self) -> None:
        self.targets: list[Path] = []
        self._lock = threading.Lock()
        self.install_started = threading.Event()
        self.release_install = threading.Event()
        self.release_install.set()

    def run(self, cmd: list[str], **kwargs: Any) -> Any:
        target = Path(cmd[cmd.index("--target") + 1])
        with self._lock:
            self.targets.append(target)
        self.install_started.set()
        assert self.release_install.wait(timeout=5), "fake install was never released"
        (target / "bin").mkdir(parents=True, exist_ok=True)
        script = target / "bin" / "semgrep"
        script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        script.chmod(0o755)
        (target / "semgrep").mkdir(exist_ok=True)
        return type("Completed", (), {"returncode": 0, "stdout": "", "stderr": ""})()


@pytest.fixture
def fake_subprocess(monkeypatch: pytest.MonkeyPatch) -> _FakeSubprocess:
    fake = _FakeSubprocess()
    monkeypatch.setattr(pattern, "subprocess", fake)
    monkeypatch.setattr(pattern, "_resolve_pip_python", lambda *, package: "python3")
    return fake


def test_concurrent_provisioning_installs_once_and_returns_one_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_subprocess: _FakeSubprocess
) -> None:
    from contextlib import contextmanager

    from mergecraft.analyzers import provision

    cache_dir = tmp_path / "analyzer-cache"
    results: list[Path] = []
    errors: list[BaseException] = []
    attempts = 0
    attempts_lock = threading.Lock()
    real_lock = provision.cache_provision_lock

    @contextmanager
    def counting_lock(root: Path) -> Any:
        nonlocal attempts
        with attempts_lock:
            attempts += 1
        with real_lock(root):
            yield

    fake_subprocess.release_install.clear()

    def _worker() -> None:
        try:
            results.append(
                pattern.provision_pip_script(
                    package="semgrep",
                    version="9.9.9",
                    script="semgrep",
                    cache_dir=cache_dir,
                )
            )
        except BaseException as exc:
            errors.append(exc)

    monkeypatch.setattr(provision, "cache_provision_lock", counting_lock)
    threads = [threading.Thread(target=_worker) for _ in range(4)]
    try:
        threads[0].start()
        assert fake_subprocess.install_started.wait(timeout=5), "install never started"
        for thread in threads[1:]:
            thread.start()
        assert wait_until(lambda: attempts == 4, timeout_s=5, interval_s=0.01), (
            "other workers never reached the cache lock while the install was held"
        )
        fake_subprocess.release_install.set()
        for thread in threads:
            thread.join(timeout=30)
    finally:
        fake_subprocess.release_install.set()

    assert not errors, f"concurrent provisioning raised: {errors!r}"
    assert len(results) == 4
    assert len(set(results)) == 1, "every worker must return the same installed script"
    assert results[0].is_file()
    assert len(fake_subprocess.targets) == 1, (
        "the lock must collapse concurrent installs into one; "
        f"installs attempted: {[str(t) for t in fake_subprocess.targets]}"
    )


def test_a_stale_entry_is_replaced_without_deleting_it_in_place(
    tmp_path: Path, fake_subprocess: _FakeSubprocess
) -> None:
    cache_dir = tmp_path / "analyzer-cache"
    install_root = cache_dir / "pip" / "semgrep" / "9.9.9"
    (install_root / "bin").mkdir(parents=True)
    # A half-written entry: a script with no package beside it.
    (install_root / "bin" / "semgrep").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")

    script = pattern.provision_pip_script(
        package="semgrep",
        version="9.9.9",
        script="semgrep",
        cache_dir=cache_dir,
    )

    assert script == install_root / "bin" / "semgrep"
    assert script.read_text(encoding="utf-8").startswith("#!/bin/sh\nexit 0")
    assert (install_root / "semgrep").is_dir(), "the published tree is the new, complete one"
    leftovers = [
        child.name for child in install_root.parent.iterdir() if child.name.startswith(".")
    ]
    assert leftovers == [], f"staging and stale trees must not survive: {leftovers}"


def test_a_failed_install_leaves_the_existing_entry_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = tmp_path / "analyzer-cache"
    install_root = cache_dir / "pip" / "semgrep" / "9.9.9"

    class _Failing:
        def run(self, cmd: list[str], **kwargs: Any) -> Any:
            return type("Completed", (), {"returncode": 1, "stdout": "", "stderr": "boom"})()

    monkeypatch.setattr(pattern, "subprocess", _Failing())
    monkeypatch.setattr(pattern, "_resolve_pip_python", lambda *, package: "python3")

    with pytest.raises(OSError, match=r"pip install failed for semgrep==9\.9\.9"):
        pattern.provision_pip_script(
            package="semgrep", version="9.9.9", script="semgrep", cache_dir=cache_dir
        )

    assert not install_root.exists(), "a failed first install must not publish a partial tree"
    staging = [c for c in install_root.parent.iterdir() if c.name.startswith(".")]
    assert staging == [], f"failed staging trees must be cleaned up: {staging}"


def test_a_hung_pip_install_is_bounded_and_its_staging_tree_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The install runs under the cache lock, so it must time out, not hang the lock."""
    cache_dir = tmp_path / "analyzer-cache"
    install_root = cache_dir / "pip" / "semgrep" / "9.9.9"
    seen_timeouts: list[object] = []

    class _Hung:
        TimeoutExpired = subprocess.TimeoutExpired

        def run(self, cmd: list[str], **kwargs: Any) -> Any:
            seen_timeouts.append(kwargs.get("timeout"))
            target = Path(cmd[cmd.index("--target") + 1])
            (target / "partial").mkdir(parents=True)
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs["timeout"])

    monkeypatch.setattr(pattern, "subprocess", _Hung())
    monkeypatch.setattr(pattern, "_resolve_pip_python", lambda *, package: "python3")

    with pytest.raises(OSError, match=r"pip install timed out after \d+s for semgrep==9\.9\.9"):
        pattern.provision_pip_script(
            package="semgrep", version="9.9.9", script="semgrep", cache_dir=cache_dir
        )

    assert seen_timeouts == [pattern._PIP_INSTALL_TIMEOUT_S]
    assert not install_root.exists()
    leftovers = [c.name for c in install_root.parent.iterdir() if c.name.startswith(".")]
    assert leftovers == [], f"timed-out staging trees must be removed: {leftovers}"
