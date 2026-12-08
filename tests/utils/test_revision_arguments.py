"""Revisions cannot be options; every diff and fetch is bounded (§C3; D7-D10).

The unit seam is the argv building: ``refuse_option_like_revision`` rejects the
option-like spellings, and each git command that takes a revision carries
``--end-of-options``. The characterisation tests pin the ordinary revisions
that must keep working.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from mergecraft.utils.offline_diff import (
    git_merge_base_diff,
    git_range_diff,
    git_ref_diff,
)

if TYPE_CHECKING:
    from _pytest.monkeypatch import MonkeyPatch


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")
    (repo / "a.py").write_text("one\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


REFUSED = [
    "",
    "-x",
    "--output=victim",
    "--upload-pack=touch marker;#",
    "main\n--output=victim",
    "main\0HEAD",
    "origin/--upload-pack=x",
    "origin/+main",
    "origin/feature:x",
]


def _refuse() -> Any:
    """Return the guard, failing on an assertion when it is absent."""
    import mergecraft.utils.offline_diff as offline_diff

    guard = getattr(offline_diff, "refuse_option_like_revision", None)
    assert callable(guard), "refuse_option_like_revision is not implemented"
    return guard


@pytest.mark.xfail(reason="green after W5", strict=True)
@pytest.mark.parametrize("value", REFUSED)
def test_option_like_revision_is_refused(value: str) -> None:
    """An empty, NUL/newline-bearing or option-like revision raises."""
    with pytest.raises(ValueError, match="must not"):
        _refuse()(value, option="--base")


@pytest.mark.xfail(reason="green after W5", strict=True)
@pytest.mark.parametrize(
    "value",
    ["main", "origin/main", "feature/x", "deadbeef", "HEAD~2", "origin/feature/x"],
)
def test_ordinary_revisions_are_accepted(value: str) -> None:
    """Ordinary refs, including slashed branches, pass the check."""
    _refuse()(value, option="--base")


@pytest.mark.xfail(reason="green after W5", strict=True)
def test_fetch_argv_has_end_of_options(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """Every fetch puts ``--end-of-options`` before the remote positional."""
    import mergecraft.utils.offline_diff as offline_diff
    import mergecraft.utils.source_resolve as source_resolve

    recorded: list[list[str]] = []

    def fake_offline(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        recorded.append(list(args))
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(offline_diff, "_run_git", fake_offline)
    git_merge_base_diff(cwd=tmp_path, base="origin/main")

    def fake_source(args: list[str], **_kwargs: Any) -> str:
        recorded.append(list(args))
        return ""

    monkeypatch.setattr(source_resolve, "_run_git", fake_source)
    source_resolve._fetch_remote_ref(ref="feature", cwd=tmp_path, env={})

    fetches = [args for args in recorded if "fetch" in args]
    assert len(fetches) == 2
    assert all("--end-of-options" in args for args in fetches)
    assert all(args.index("--end-of-options") < args.index("origin") for args in fetches)


@pytest.mark.xfail(reason="green after W5", strict=True)
def test_diff_argv_has_end_of_options(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """Every diff puts ``--end-of-options`` before its revision positional."""
    import mergecraft.utils.offline_diff as offline_diff

    recorded: list[list[str]] = []

    def fake(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        recorded.append(list(args))
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(offline_diff, "_run_git", fake)

    git_merge_base_diff(cwd=tmp_path, base="main")
    git_ref_diff(cwd=tmp_path, base="main", head="HEAD")
    git_range_diff(cwd=tmp_path, range_spec="main..HEAD")

    diffs = [args for args in recorded if args and args[0] == "git" and "diff" in args]
    assert len(diffs) == 3
    revisions = ("main", "main...HEAD", "main..HEAD")
    assert all("--end-of-options" in args for args in diffs)
    assert all(
        args.index("--end-of-options") < args.index(revision)
        for args, revision in zip(diffs, revisions, strict=True)
    )


def test_origin_main_base_still_works(tmp_path: Path) -> None:
    """A real ``origin/main`` base still fetches and diffs."""
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    _git(seed, "config", "user.email", "test@example.invalid")
    _git(seed, "config", "user.name", "Test")
    (seed / "a.py").write_text("one\n", encoding="utf-8")
    _git(seed, "add", ".")
    _git(seed, "commit", "-q", "-m", "init")
    _git(seed, "remote", "add", "origin", str(bare))
    _git(seed, "push", "-q", "-u", "origin", "main")
    repo = tmp_path / "repo"
    shutil.copytree(seed, repo)
    _git(repo, "fetch", "-q", "origin")
    (repo / "a.py").write_text("one\ntwo\n", encoding="utf-8")

    text = git_merge_base_diff(cwd=repo, base="origin/main")

    assert "+two" in text


def test_sha_base_and_range_still_work(tmp_path: Path) -> None:
    """A commit SHA works as a base and as the left side of a range."""
    repo = _init_repo(tmp_path)
    first = _git(repo, "rev-parse", "HEAD").strip()
    (repo / "a.py").write_text("one\ntwo\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "second")

    assert "+two" in git_merge_base_diff(cwd=repo, base=first)
    assert "+two" in git_range_diff(cwd=repo, range_spec=f"{first}..HEAD")


def test_slash_branch_name_still_works(tmp_path: Path) -> None:
    """A branch name with a slash is an ordinary revision."""
    repo = _init_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "feature/x")
    (repo / "a.py").write_text("one\ntwo\n", encoding="utf-8")

    assert "+two" in git_merge_base_diff(cwd=repo, base="feature/x")
