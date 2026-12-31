"""A changed file that is not UTF-8 is reviewed, and named as a limitation."""

from __future__ import annotations

import errno
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from loguru import logger
from tests.support.cli_text import compact_cli_text
from typer.testing import CliRunner

import mergecraft.offline_review as offline_review
from mergecraft.cli.app import app
from mergecraft.utils.git_hardening import run_offline_git

_ENV = {"NO_COLOR": "1", "TERM": "dumb"}
_NOTICE = "file not in UTF-8, some characters replaced: {}"

MODES = {
    "default": ["--base", "main"],
    "unstaged": ["--unstaged"],
    "staged": ["--staged"],
    "uncommitted": ["--staged", "--unstaged"],
    "head": ["--base", "main", "--head", "feature"],
    "range": ["--range", "main..feature"],
}
_WORK_TREE = ("unstaged", "uncommitted")


def _git(cwd: Path, *args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True).stdout


def _repo(tmp_path: Path, mode: str, changed: dict[str, bytes]) -> Path:
    """Return a repository whose change is where *mode* looks for it."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")
    for name in changed:
        (repo / name).write_text("value = 0\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "base")
    _git(repo, "checkout", "-qb", "feature")
    for name, data in changed.items():
        (repo / name).write_bytes(data)
    if mode not in _WORK_TREE:
        _git(repo, "add", ".")
    if mode in ("head", "range"):
        _git(repo, "commit", "-qm", "change")
    return repo


@pytest.fixture
def built(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Record the diff a review reads and its limitations."""
    seen: dict[str, Any] = {}
    real = offline_review.materialize_resolved_diff

    def spy(*args: Any, **kwargs: Any) -> Any:
        result = real(*args, **kwargs)
        seen["text"] = result.path.read_text(encoding="utf-8")
        seen["limitations"] = result.coverage_limitations
        return result

    monkeypatch.setattr(offline_review, "materialize_resolved_diff", spy)
    return seen


def _review(repo: Path, *args: str) -> tuple[int, str]:
    """Return the exit code, and the printed text with every message logged.

    A background thread writes the log to stderr and may finish after the runner has
    stopped capturing, so the messages are collected as they are logged.
    """
    logged: list[str] = []
    sink = logger.add(logged.append, format="{message}", level="WARNING")
    try:
        result = CliRunner().invoke(
            app, ["review", "--dry-run", "--cwd", str(repo), *args], env=_ENV
        )
    finally:
        logger.remove(sink)
    printed = result.stdout + result.stderr
    return result.exit_code, compact_cli_text(printed + "".join(logged))


@pytest.mark.parametrize("mode", list(MODES))
def test_a_latin_1_file_is_reviewed_and_named(
    tmp_path: Path, built: dict[str, Any], mode: str
) -> None:
    changed = {"old.py": b"# caf\xe9\nadded = 1\n", "new.py": "# café \ufffd\n".encode()}
    repo = _repo(tmp_path, mode, changed)

    exit_code, output = _review(repo, *MODES[mode])

    assert exit_code == 0, output
    assert "+# caf\ufffd\n+added = 1\n" in built["text"]
    assert "+# café \ufffd\n" in built["text"]
    # A replacement character that is in the file itself is not a decoding loss.
    assert built["limitations"] == (_NOTICE.format("old.py"),)
    assert _NOTICE.format("old.py") in output


def test_a_patch_file_with_a_latin_1_section_is_reviewed_and_named(
    tmp_path: Path, built: dict[str, Any]
) -> None:
    repo = _repo(tmp_path, "unstaged", {"old.py": b"# caf\xe9\nadded = 1\n"})
    patch = tmp_path / "change.diff"
    patch.write_bytes(_git(repo, "diff"))

    exit_code, output = _review(repo, "--diff", str(patch))

    assert exit_code == 0, output
    assert "+# caf\ufffd\n+added = 1\n" in built["text"]
    assert built["limitations"] == (_NOTICE.format("old.py"),)


def test_a_utf_16_file_is_named_and_does_not_stop_the_review(
    tmp_path: Path, built: dict[str, Any]
) -> None:
    """Most of a UTF-16 file cannot be shown, so it stays out of the diff by name."""
    changed = {"wide.py": "value = 1\n".encode("utf-16"), "plain.py": b"value = 1\n"}
    repo = _repo(tmp_path, "unstaged", changed)

    exit_code, output = _review(repo, "--unstaged")

    assert exit_code == 0, output
    assert "+value = 1\n" in built["text"]
    assert built["limitations"] == ("file without readable text not reviewed: wide.py",)


def test_a_new_credential_file_in_latin_1_is_withheld_and_named_once(
    tmp_path: Path, built: dict[str, Any]
) -> None:
    repo = _repo(tmp_path, "unstaged", {"a.py": b"value = 1\n"})
    (repo / ".netrc").write_bytes(b"machine caf\xe9\n")
    _git(repo, "add", "-f", ".netrc")

    exit_code, output = _review(repo, "--base", "main")

    assert exit_code == 0, output
    assert "machine" not in built["text"]
    assert built["limitations"] == ("credential file not reviewed: .netrc",)


def test_a_path_that_is_not_utf_8_is_left_out_when_git_prints_it_unquoted(
    tmp_path: Path, built: dict[str, Any]
) -> None:
    """Such a name cannot be checked against the credential names, quoted or not."""
    repo = _repo(tmp_path, "unstaged", {"a.py": b"value = 1\n"})
    _git(repo, "config", "core.quotePath", "false")
    try:
        (repo / os.fsdecode(b".npmr\xe9")).write_text("placeholder\n", encoding="utf-8")
    except OSError as exc:
        if exc.errno != errno.EILSEQ:
            raise
        pytest.skip("this filesystem refuses file names that are not UTF-8")
    _git(repo, "add", "-A")

    exit_code, output = _review(repo, "--staged")

    assert exit_code == 0, output
    assert "placeholder" not in built["text"]
    assert built["limitations"] == ("undecodable path not reviewed: .npmr\\xe9",)


def test_git_output_that_is_data_is_still_read_strictly(tmp_path: Path) -> None:
    """Only file content is replaced: a name that is not UTF-8 never becomes another name."""
    repo = _repo(tmp_path, "head", {"a.py": b"value = 1\n"})
    _git(repo, "config", "test.name", "x")
    config = repo / ".git" / "config"
    config.write_bytes(config.read_bytes().replace(b"name = x", b"name = caf\xe9"))

    with pytest.raises(UnicodeDecodeError):
        run_offline_git(["config", "--get", "test.name"], cwd=repo)


@pytest.mark.parametrize("mode", list(MODES))
def test_opaque_notice_shows_post_image_size(tmp_path: Path, mode: str) -> None:
    content = b"\x00\xff" * 50
    repo = _repo(tmp_path, mode, {"lib.so": content})
    code, output = _review(repo, *MODES[mode])
    assert code == 0, output
    assert "Not readable as text, not reviewed" in output
    assert f"`lib.so` ({len(content)} bytes, can carry code)" in output
