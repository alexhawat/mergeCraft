"""``mergecraft friend --cwd`` opens the git root of the directory it is given.

From a subdirectory of a checkout, ``local_workspace`` resolves the git work-tree
root and uses it as the workspace root. ``docs/friend.md`` must describe that
behaviour. A directory outside a repository still refuses to open.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from _pytest.monkeypatch import MonkeyPatch

from mergecraft.friend.workspaces import local_workspace
from tests.ci.workflow_support import REPO_ROOT

FRIEND_DOC = REPO_ROOT / "docs" / "friend.md"
_CWD_ROW_PREFIX = "| `--cwd DIR`"


def _cwd_row() -> str:
    text = FRIEND_DOC.read_text(encoding="utf-8")
    rows = [line for line in text.split("\n") if line.startswith(_CWD_ROW_PREFIX)]
    assert len(rows) == 1, f"docs/friend.md must carry exactly one {_CWD_ROW_PREFIX!r} row"
    return rows[0]


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_local_workspace_root_is_the_git_root(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """From a subdirectory, the workspace root is the git work-tree root."""
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subdirectory = repo / "pkg" / "inner"
    subdirectory.mkdir(parents=True)
    monkeypatch.chdir(subdirectory)
    workspace = local_workspace(Path("."))
    assert workspace is not None, "a directory inside a git checkout must open as a workspace"
    assert workspace.root == repo.resolve(), (
        "local_workspace must use the git work-tree root as the workspace root"
    )
    assert workspace.label == repo.resolve().name


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_friend_cwd_doc_matches_the_code() -> None:
    """The --cwd row says the git root is opened, not that it stays in the subdirectory."""
    row = _cwd_row().lower()
    assert "git root" in row or "git checkout root" in row, (
        "the --cwd row must say the workspace root is the git root"
    )
    assert "current directory" in row, "the --cwd row must say it defaults to the current directory"
    assert "git checkout" in row, "the --cwd row must say the directory must be in a git checkout"
