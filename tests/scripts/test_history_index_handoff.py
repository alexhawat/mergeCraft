"""The index crosses from the secret-free job only whole, and a bad one never fails a job."""

from __future__ import annotations

import hashlib
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest

from mergecraft.history import validate
from mergecraft.history.index import create_index, open_index, save_index
from mergecraft.history.location import history_index_path
from mergecraft.history.precedent import PrecedentRequest, PublishedFinding, record_precedent
from scripts import history_index_handoff as handoff

if TYPE_CHECKING:
    from collections.abc import Callable

_REPOSITORY: Final = "acme/demo"
_SCRIPT: Final = Path(handoff.__file__)


class Runner:
    """One runner job: its temp directory and what its steps reported."""

    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir()
        self.said = ""
        self.index = root / "mergecraft" / "history" / "index.sqlite3"
        self.handoff = root / "history-handoff" / "mergecraft-history-index.sqlite3"

    def run(self, *arguments: str, isolated: bool = False, **env: str) -> dict[str, str]:
        """Run the script as the workflow does; return its step outputs."""
        output, summary = self.root / "output", self.root / "summary"
        output.write_text("", encoding="utf-8")
        summary.write_text("", encoding="utf-8")
        done = subprocess.run(
            [sys.executable, *(["-I", "-S"] if isolated else []), str(_SCRIPT), *arguments],
            env={
                "PATH": os.environ["PATH"],
                "HOME": str(self.root),
                "RUNNER_TEMP": str(self.root),
                "GITHUB_REPOSITORY": _REPOSITORY,
                "GITHUB_OUTPUT": str(output),
                "GITHUB_STEP_SUMMARY": str(summary),
                **env,
            },
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert done.returncode == 0, done.stderr
        self.said = summary.read_text(encoding="utf-8")
        return dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())

    def accept(self, sealed: dict[str, str], *options: str) -> dict[str, str]:
        """Run ``accept`` without any installed package, as the review job does."""
        return self.run(
            "accept",
            *options,
            isolated=True,
            HISTORY_STATUS=sealed.get("status", ""),
            HISTORY_SHA256=sealed.get("sha256", ""),
        )


def _write_index(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(create_index(_REPOSITORY)) as connection:
        save_index(connection, path)


def _digest(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


@pytest.fixture
def restoring(tmp_path: Path) -> Runner:
    return Runner(tmp_path / "restoring")


@pytest.fixture
def reviewing(tmp_path: Path) -> Runner:
    return Runner(tmp_path / "reviewing")


def _send(sender: Runner, receiver: Runner) -> None:
    """Do what the upload and the download do: move one plain file."""
    receiver.handoff.parent.mkdir()
    receiver.handoff.write_bytes(sender.handoff.read_bytes())


def _assert_no_history(runner: Runner, status: str = "rejected") -> None:
    assert not os.path.lexists(runner.index)
    assert runner.said.startswith(f"- Review history index: {status}")
    assert runner.said.endswith("This job continues without history.\n")
    assert len(runner.said.splitlines()) == 1


def test_valid_index_crosses_unchanged_and_read_only(restoring: Runner, reviewing: Runner) -> None:
    _write_index(restoring.index)
    sealed = restoring.run("seal")
    assert sealed == {"status": "valid", "sha256": _digest(restoring.index)}
    _send(restoring, reviewing)
    assert reviewing.accept(sealed) == {"status": "valid"}
    assert _digest(reviewing.index) == sealed["sha256"]
    assert reviewing.index.stat().st_mode & 0o777 == 0o444
    assert [item.name for item in reviewing.index.parent.iterdir()] == ["index.sqlite3"]
    with (
        closing(open_index(reviewing.index, repository=_REPOSITORY)) as connection,
        pytest.raises(sqlite3.OperationalError, match="readonly"),
    ):
        connection.execute("DELETE FROM meta")


def test_index_lands_where_the_action_looks(
    reviewing: Runner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MERGECRAFT_HISTORY_DIR", raising=False)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("RUNNER_TEMP", str(reviewing.root))
    assert history_index_path(Path("/nowhere")) == reviewing.index


def test_the_updating_job_can_write_to_its_copy(restoring: Runner, reviewing: Runner) -> None:
    _write_index(restoring.index)
    sealed = restoring.run("seal")
    _send(restoring, reviewing)
    assert reviewing.accept(sealed, "--writable") == {"status": "valid"}
    assert reviewing.index.stat().st_mode & 0o777 == 0o600


def _corrupt(path: Path) -> None:
    path.write_bytes(b"not a database")


def _truncated(path: Path) -> None:
    _write_index(path)
    os.truncate(path, path.stat().st_size // 2)


def _linked(path: Path) -> None:
    target = path.with_name("elsewhere.sqlite3")
    _write_index(target)
    path.symlink_to(target)


def _dangling(path: Path) -> None:
    path.symlink_to(path.with_name("nothing"))


def _directory(path: Path) -> None:
    path.mkdir()


def _oversized(path: Path) -> None:
    _write_index(path)
    os.truncate(path, handoff.MAX_INDEX_BYTES + 1)


def _planted_trigger(path: Path) -> None:
    _write_index(path)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("CREATE TRIGGER planted AFTER INSERT ON finding BEGIN SELECT 1; END")


_BAD: Final = [
    _corrupt,
    _truncated,
    _linked,
    _dangling,
    _directory,
    _oversized,
    _planted_trigger,
]


@pytest.mark.parametrize("prepare", _BAD)
def test_bad_index_is_not_sealed_and_the_review_has_no_history(
    restoring: Runner, reviewing: Runner, prepare: Callable[[Path], None]
) -> None:
    restoring.index.parent.mkdir(parents=True)
    prepare(restoring.index)
    sealed = restoring.run("seal")
    assert sealed == {"status": "rejected", "sha256": ""}
    assert not restoring.handoff.exists()
    assert reviewing.accept(sealed) == {"status": "rejected"}
    _assert_no_history(reviewing)


@pytest.mark.parametrize("sealed", [{}, {"status": "absent", "sha256": ""}])
def test_no_restore_or_no_index_is_absent(reviewing: Runner, sealed: dict[str, str]) -> None:
    assert reviewing.accept(sealed) == {"status": "absent"}
    _assert_no_history(reviewing, "absent")


def test_missing_cache_is_absent(restoring: Runner) -> None:
    assert restoring.run("seal") == {"status": "absent", "sha256": ""}


def test_changed_file_is_refused(restoring: Runner, reviewing: Runner) -> None:
    _write_index(restoring.index)
    sealed = restoring.run("seal")
    _send(restoring, reviewing)
    with reviewing.handoff.open("ab") as file:
        file.write(b"\0")
    assert reviewing.accept(sealed) == {"status": "rejected"}
    _assert_no_history(reviewing)
    assert "digest does not match" in reviewing.said


@pytest.mark.parametrize("sha256", ["", "abc", "A" * 64, "0" * 64 + "\n"])
def test_valid_status_without_a_usable_digest_is_refused(reviewing: Runner, sha256: str) -> None:
    _write_index(reviewing.handoff)
    assert reviewing.accept({"status": "valid", "sha256": sha256}) == {"status": "rejected"}
    _assert_no_history(reviewing)


def test_status_text_from_the_other_job_is_never_repeated(reviewing: Runner) -> None:
    planted = "valid\nstatus=valid"
    assert reviewing.accept({"status": planted, "sha256": "0" * 64}) == {"status": "rejected"}
    _assert_no_history(reviewing)
    assert "status=valid" not in reviewing.said


def _pipe(path: Path) -> None:
    os.mkfifo(path)


@pytest.mark.parametrize("prepare", [_corrupt, _linked, _dangling, _directory, _oversized, _pipe])
def test_receiver_refuses_a_bad_file_with_a_digest(  # honesty: allow text-only runs the script
    reviewing: Runner, prepare: Callable[[Path], None]
) -> None:
    """A hostile archive can take over the sending job, and then choose the digest."""
    reviewing.handoff.parent.mkdir()
    prepare(reviewing.handoff)
    sha256 = _digest(reviewing.handoff) if reviewing.handoff.is_file() else "0" * 64
    assert reviewing.accept({"status": "valid", "sha256": sha256}) == {"status": "rejected"}
    _assert_no_history(reviewing)


def test_reader_still_rejects_a_hostile_database_with_a_matching_digest(
    reviewing: Runner,
) -> None:
    """``accept`` does not judge the database; the reader does, before it queries it."""
    reviewing.handoff.parent.mkdir()
    _planted_trigger(reviewing.handoff)
    sealed = {"status": "valid", "sha256": _digest(reviewing.handoff)}
    assert reviewing.accept(sealed) == {"status": "valid"}
    result = record_precedent(
        PrecedentRequest(
            repository=_REPOSITORY,
            pull_number=1,
            reviewed_head_sha=None,
            trusted=True,
            findings=(PublishedFinding("f" * 24, "src/a.py", "text"),),
            limit=3,
            index_path=reviewing.index,
            output_dir=reviewing.root / "evidence",
        )
    )
    assert result.skipped == "index_unavailable"
    assert not reviewing.index.exists()


def test_leftovers_at_the_target_are_removed(restoring: Runner, reviewing: Runner) -> None:
    _write_index(restoring.index)
    sealed = restoring.run("seal")
    _send(restoring, reviewing)
    reviewing.index.parent.mkdir(parents=True)
    outside = reviewing.root / "outside"
    outside.write_text("kept", encoding="utf-8")
    reviewing.index.symlink_to(outside)
    reviewing.index.with_name("index.sqlite3-journal").write_bytes(b"planted")
    assert reviewing.accept(sealed) == {"status": "valid"}
    assert outside.read_text(encoding="utf-8") == "kept"
    assert [item.name for item in reviewing.index.parent.iterdir()] == ["index.sqlite3"]


def test_limits_match_the_package() -> None:
    """``accept`` cannot import them, so they are written twice."""
    assert validate.MAX_INDEX_BYTES == handoff.MAX_INDEX_BYTES
    assert validate._SQLITE_HEADER == handoff.SQLITE_HEADER
