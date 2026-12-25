"""The shared credential-path denylist covers the config files of every git directory.

``config``, ``config.worktree`` and ``credentials`` are denied in a ``.git``
directory, in the git directories nested under its ``modules/`` and
``worktrees/`` subtrees, and in the git directory a ``.git`` file points at.
Credential store files are denied by name. Other files stay readable.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from mergecraft.utils.path_confinement import is_denied_credential_path

if TYPE_CHECKING:
    from pathlib import Path


def _tree(tmp_path: Path) -> Path:
    root = tmp_path / "checkout"
    for rel in (
        ".git/config",
        ".git/config.worktree",
        ".git/HEAD",
        ".git/refs/heads/config",
        ".git/modules/sub/config",
        ".git/modules/sub/HEAD",
        ".git/modules/group/sub/config",
        ".git/modules/sub/modules/inner/config",
        ".git/worktrees/wt/config.worktree",
        "src/config",
        "src/credentials",
        "docs/config.worktree",
    ):
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x\n", encoding="utf-8")
    return root


@pytest.mark.parametrize(
    "rel",
    [
        ".git/config",
        ".git/config.worktree",
        ".git/credentials",
        ".GIT/Config.Worktree",
        ".git/modules/sub/config",
        ".git/modules/sub/config.worktree",
        ".git/modules/sub/credentials",
        ".git/modules/group/sub/config",
        ".git/modules/sub/modules/inner/config",
        ".git/worktrees/wt/config.worktree",
        ".git/worktrees/wt/config",
        "src/../.git/modules/sub/config",
        ".git-credentials",
        "src/.git-credentials",
        "git-credentials-0a1b2c.config",
        "src/git-credentials-0a1b2c.config",
    ],
)
def test_git_directory_config_files_are_denied(tmp_path: Path, rel: str) -> None:
    root = _tree(tmp_path)
    assert is_denied_credential_path(rel, cwd=str(root), checkout_roots=[str(root)]) is True


@pytest.mark.parametrize(
    "rel",
    [
        ".git/HEAD",
        ".git/refs/heads/config",
        ".git/modules/sub/HEAD",
        "src/config",
        "src/credentials",
        "docs/config.worktree",
        "git-credentials.md",
        "README.md",
    ],
)
def test_other_files_stay_readable(tmp_path: Path, rel: str) -> None:
    root = _tree(tmp_path)
    assert is_denied_credential_path(rel, cwd=str(root), checkout_roots=[str(root)]) is False


def _separate_git_dir(tmp_path: Path) -> tuple[Path, Path]:
    """A checkout whose ``.git`` is a file pointing at a git dir elsewhere."""
    store = tmp_path / "store" / "repo"
    (store / "modules" / "sub").mkdir(parents=True)
    for rel in ("config", "config.worktree", "HEAD", "modules/sub/config"):
        (store / rel).write_text("x\n", encoding="utf-8")
    root = tmp_path / "checkout"
    root.mkdir()
    (root / ".git").write_text(f"gitdir: {store}\n", encoding="utf-8")
    return root, store


@pytest.mark.parametrize(
    ("rel", "denied"),
    [
        ("config", True),
        ("config.worktree", True),
        ("credentials", True),
        ("modules/sub/config", True),
        ("HEAD", False),
    ],
)
def test_git_directory_behind_a_git_file_is_covered(tmp_path: Path, rel: str, denied: bool) -> None:
    root, store = _separate_git_dir(tmp_path)
    target = str(store / rel)
    assert is_denied_credential_path(target, cwd=str(root)) is denied
    assert (
        is_denied_credential_path(target, cwd=str(tmp_path), checkout_roots=[str(root)]) is denied
    )


def test_linked_worktree_common_directory_is_covered(tmp_path: Path) -> None:
    common = tmp_path / "store" / "main"
    linked = common / "worktrees" / "wt"
    linked.mkdir(parents=True)
    (common / "config").write_text("x\n", encoding="utf-8")
    (common / "HEAD").write_text("x\n", encoding="utf-8")
    (linked / "commondir").write_text("../..\n", encoding="utf-8")
    root = tmp_path / "checkout"
    root.mkdir()
    (root / ".git").write_text("gitdir: ../store/main/worktrees/wt\n", encoding="utf-8")
    assert is_denied_credential_path(str(common / "config"), cwd=str(root)) is True
    assert is_denied_credential_path(str(linked / "config.worktree"), cwd=str(root)) is True
    assert is_denied_credential_path(str(common / "HEAD"), cwd=str(root)) is False


def test_an_unrelated_directory_named_like_a_store_is_not_covered(tmp_path: Path) -> None:
    root, store = _separate_git_dir(tmp_path)
    other = tmp_path / "elsewhere"
    other.mkdir()
    (other / "config").write_text("x\n", encoding="utf-8")
    assert is_denied_credential_path(str(other / "config"), cwd=str(root)) is False
    assert is_denied_credential_path(str(store / "config"), cwd=str(other)) is False
