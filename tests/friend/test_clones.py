"""Clone discovery and ``--repos-dir`` (D6, D18)."""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

import pytest

from tests.friend.conftest import git_repo_with_origin

pytestmark = pytest.mark.xfail(reason="green after W2", strict=True)


def _scan(cwd: Path, repos_dir: Path, *, limit: int = 500) -> Any:
    from mergecraft.friend.clones import scan_clones

    return scan_clones(cwd, [repos_dir], limit=limit)


def test_a_child_with_a_matching_origin_is_found(tmp_path: Path) -> None:
    repos = tmp_path / "repos"
    repos.mkdir()
    git_repo_with_origin(repos / "one", "git@github.com:alex/one.git")
    workspaces = _scan(tmp_path / "nowhere", repos)
    assert [workspace.repo for workspace in workspaces] == ["alex/one"]
    assert workspaces[0].id.startswith("clone-")
    assert workspaces[0].root == (repos / "one").resolve()


def test_a_mismatching_host_is_not_found(tmp_path: Path) -> None:
    repos = tmp_path / "repos"
    repos.mkdir()
    git_repo_with_origin(repos / "other", "git@gitlab.com:alex/other.git")
    workdir = repos / "plain"
    workdir.mkdir()
    assert _scan(tmp_path / "nowhere", repos) == []


def test_a_symlinked_child_is_skipped(tmp_path: Path) -> None:
    repos = tmp_path / "repos"
    repos.mkdir()
    real = git_repo_with_origin(tmp_path / "real", "git@github.com:alex/real.git")
    (repos / "linked").symlink_to(real, target_is_directory=True)
    assert _scan(tmp_path / "nowhere", repos) == []


def test_at_most_the_limit_is_examined(tmp_path: Path) -> None:
    repos = tmp_path / "repos"
    repos.mkdir()
    git_repo_with_origin(repos / "one", "git@github.com:alex/one.git")
    git_repo_with_origin(repos / "two", "git@github.com:alex/two.git")
    assert len(_scan(tmp_path / "nowhere", repos, limit=1)) == 1
    default = (
        inspect.signature(
            __import__("mergecraft.friend.clones", fromlist=["scan_clones"]).scan_clones
        )
        .parameters["limit"]
        .default
    )
    assert default == 500


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("git@github.com:alex/one.git", ("alex", "one")),
        ("https://github.com/alex/one.git", ("alex", "one")),
        ("https://github.com/alex/one", ("alex", "one")),
        ("ssh://git@github.com/alex/one.git", ("alex", "one")),
        ("git@gitlab.com:alex/one.git", None),
        ("https://example.com/alex/one.git", None),
        ("nonsense", None),
    ],
)
def test_origin_parsing(url: str, expected: tuple[str, str] | None) -> None:
    from mergecraft.friend.clones import parse_origin_slug

    assert parse_origin_slug(url) == expected
