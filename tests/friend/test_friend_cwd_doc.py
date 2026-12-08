"""``mergecraft friend --cwd`` defaults to the current directory, and the doc says so.

``local_workspace`` resolves the given directory and refuses it outside a git
checkout; it does not walk up to the repository root. ``docs/friend.md`` must
describe that behaviour, not a git-root default.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from mergecraft.friend.workspaces import local_workspace
from tests.ci.workflow_support import REPO_ROOT

FRIEND_DOC = REPO_ROOT / "docs" / "friend.md"
_CWD_ROW_PREFIX = "| `--cwd DIR`"


def _cwd_row() -> str:
    text = FRIEND_DOC.read_text(encoding="utf-8")
    rows = [line for line in text.split("\n") if line.startswith(_CWD_ROW_PREFIX)]
    assert len(rows) == 1, f"docs/friend.md must carry exactly one {_CWD_ROW_PREFIX!r} row"
    return rows[0]


def test_local_workspace_root_is_the_current_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """From a subdirectory, the workspace root is that subdirectory — not the git root."""
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subdirectory = repo / "pkg" / "inner"
    subdirectory.mkdir(parents=True)
    monkeypatch.chdir(subdirectory)
    workspace = local_workspace(Path("."))
    assert workspace is not None, "a directory inside a git checkout must open as a workspace"
    assert workspace.root == subdirectory.resolve(), (
        "local_workspace must keep the directory it was given as the workspace root"
    )
    assert workspace.root != repo.resolve()


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_friend_cwd_doc_matches_the_code() -> None:
    """The --cwd row describes the current directory, not a git-root default."""
    row = _cwd_row().lower()
    assert "current directory" in row, "the --cwd row must say it defaults to the current directory"
    assert "git root" not in row, "the --cwd row must not claim a git-root default"
    assert "git checkout" in row, "the --cwd row must say the directory must be in a git checkout"
