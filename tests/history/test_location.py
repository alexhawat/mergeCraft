"""Where the index lives, and why it is never part of a review's source."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from mergecraft.utils.offline_diff import materialize_diff
from mergecraft.utils.runtime_artifacts import is_untracked_runtime_artifact
from tests.history.support import history_module

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.xfail(reason="pending: index location", strict=False)


def test_default_dir_local_and_under_actions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    location = history_module("location")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path / "runner"))
    repo = tmp_path / "repo"
    assert location.history_index_path(repo) == repo / ".mergecraft/history/index.sqlite3"
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert location.history_index_path(repo) == tmp_path / "runner/mergecraft/history/index.sqlite3"


def test_env_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    location = history_module("location")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path / "runner"))
    monkeypatch.setenv("MERGECRAFT_HISTORY_DIR", str(tmp_path / "elsewhere"))
    assert location.history_index_path(tmp_path) == tmp_path / "elsewhere/index.sqlite3"


def test_untracked_history_dir_is_runtime_artifact() -> None:
    assert is_untracked_runtime_artifact(".mergecraft/history/index.sqlite3")
    assert not is_untracked_runtime_artifact(".mergecraft/history-notes.md")
    assert not is_untracked_runtime_artifact("src/.mergecraft/history/index.sqlite3")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        check=True,
        capture_output=True,
        timeout=60,
    )


def test_index_is_left_out_of_a_local_review_only_while_untracked(tmp_path: Path) -> None:
    """A tracked file at the same path stays source, so nobody can hide a change there."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "init")
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    index = repo / ".mergecraft/history/index.txt"
    index.parent.mkdir(parents=True)
    index.write_text("stored history\n", encoding="utf-8")
    text = materialize_diff(cwd=repo, out_dir=tmp_path / "a", base="main").path.read_text()
    assert "app.py" in text
    assert "stored history" not in text
    _git(repo, "add", "-f", ".mergecraft/history/index.txt")
    text = materialize_diff(cwd=repo, out_dir=tmp_path / "b", base="main").path.read_text()
    assert "stored history" in text
