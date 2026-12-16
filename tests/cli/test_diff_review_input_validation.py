"""``--diff`` must be a diff; revision arguments cannot be git options (§C2, §C3).

The CLI is the operator surface: a ``--diff`` file with ANSI escapes or no diff
header is a usage error, and a revision that starts with ``-`` is refused before
any git process starts. The file also pins the behaviour that must not change:
real diffs and ordinary revisions still work.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from tests.support.cli_text import compact_cli_text
from typer.testing import CliRunner

from mergecraft.cli.app import app
from mergecraft.utils.source_resolve import SourceResolverSpec, resolve_workspace

if TYPE_CHECKING:
    from _pytest.monkeypatch import MonkeyPatch

runner = CliRunner()
_ENV = {"NO_COLOR": "1", "TERM": "dumb"}


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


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


def _invoke(*args: str) -> Any:
    return runner.invoke(app, list(args), env=_ENV)


# --- §C2: a --diff file that is not a unified diff --------------------------


def test_ansi_diff_file_is_refused(tmp_path: Path) -> None:
    """A file produced by ``git -c color.ui=always diff`` is a usage error."""
    repo = _init_repo(tmp_path)
    (repo / "a.py").write_text("one\ntwo\n", encoding="utf-8")
    ansi = subprocess.run(
        ["git", "-c", "color.ui=always", "-c", "color.diff=always", "diff"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert "\x1b" in ansi
    diff_file = tmp_path / "ansi.diff"
    diff_file.write_text(ansi, encoding="utf-8")

    result = _invoke("review", "--dry-run", "--diff", str(diff_file), "--cwd", str(tmp_path))
    output = compact_cli_text(result.stdout + result.stderr)

    assert result.exit_code == 2, output
    assert "--diff" in output


def test_non_diff_file_is_refused(tmp_path: Path) -> None:
    """A file with no diff header is refused rather than reviewed as empty."""
    diff_file = tmp_path / "notes.diff"
    diff_file.write_text("not a diff\n", encoding="utf-8")

    result = _invoke("review", "--dry-run", "--diff", str(diff_file), "--cwd", str(tmp_path))
    output = compact_cli_text(result.stdout + result.stderr)

    assert result.exit_code == 2, output
    assert "--diff" in output


def test_plain_unified_diff_is_accepted(tmp_path: Path) -> None:
    """``diff -u`` output without a ``diff --git`` header still reviews."""
    diff_file = tmp_path / "plain.diff"
    diff_file.write_text(
        "--- a/demo.py\n+++ b/demo.py\n@@ -0,0 +1 @@\n+print(1)\n",
        encoding="utf-8",
    )

    result = _invoke("review", "--dry-run", "--diff", str(diff_file), "--cwd", str(tmp_path))

    output = compact_cli_text(result.stdout + result.stderr)
    assert result.exit_code == 0, output
    assert "provided diff file" in output
    assert "not a unified diff" not in output


def test_git_diff_file_is_accepted(tmp_path: Path) -> None:
    """Real ``git diff`` output keeps working."""
    repo = _init_repo(tmp_path)
    (repo / "a.py").write_text("one\ntwo\n", encoding="utf-8")
    diff_file = tmp_path / "review.diff"
    diff_file.write_text(_git(repo, "diff"), encoding="utf-8")

    result = _invoke("review", "--dry-run", "--diff", str(diff_file), "--cwd", str(tmp_path))

    assert result.exit_code == 0, compact_cli_text(result.stdout + result.stderr)
    assert "- a.py" in compact_cli_text(result.stdout + result.stderr)


def test_empty_diff_file_keeps_empty_outcome(tmp_path: Path) -> None:
    """An empty file keeps today's empty-diff outcome."""
    diff_file = tmp_path / "empty.diff"
    diff_file.write_text("\n", encoding="utf-8")

    result = _invoke("review", "--dry-run", "--diff", str(diff_file), "--cwd", str(tmp_path))
    output = compact_cli_text(result.stdout + result.stderr).lower()

    assert result.exit_code == 0, output
    assert "empty" in output


# --- §C3: revisions that git could read as options --------------------------


REVISION_CASES = [
    ("--base", "-x"),
    ("--base", "--output={victim}"),
    ("--base", "origin/--upload-pack=x"),
    ("--base", "origin/+main"),
    ("--head", "--output={victim}"),
    ("--range", "--output={victim}..HEAD"),
    ("--range", "HEAD..-x"),
]


@pytest.mark.parametrize(
    ("flag", "value"), REVISION_CASES, ids=[f"{f}{v}" for f, v in REVISION_CASES]
)
def test_option_like_revision_is_refused_before_git(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    flag: str,
    value: str,
) -> None:
    """Every spelling exits 2, keeps the victim file, and starts no git process."""
    repo = _init_repo(tmp_path)
    victim = tmp_path / "victim.txt"
    victim.write_bytes(b"data\n")
    rendered = value.format(victim=victim)

    calls: list[Any] = []
    real_run = subprocess.run

    def spy(*args: Any, **kwargs: Any) -> Any:
        calls.append(args[0] if args else kwargs.get("args"))
        return real_run(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy)

    result = _invoke(
        "review",
        "--dry-run",
        f"{flag}={rendered}",
        "--cwd",
        str(repo),
    )
    output = compact_cli_text(result.stdout + result.stderr)

    assert result.exit_code == 2, output
    assert victim.read_bytes() == b"data\n"
    git_calls = [
        call for call in calls if isinstance(call, (list, tuple)) and call and call[0] == "git"
    ]
    assert git_calls == []


def test_remote_head_option_is_refused(tmp_path: Path) -> None:
    """A remote ``--head`` is refused before any fetch, and runs nothing."""
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True, capture_output=True)
    marker = tmp_path / "marker"
    spec = SourceResolverSpec(
        repo=f"file://{bare}",
        head=f"--upload-pack=touch {marker};#",
        cwd=tmp_path,
    )

    with pytest.raises(ValueError, match="must not"):
        resolve_workspace(spec)

    assert not marker.exists()


def test_unknown_base_keeps_message_and_code(tmp_path: Path) -> None:
    """An ordinary unknown revision still exits 30 with the old message."""
    repo = _init_repo(tmp_path)
    (repo / "a.py").write_text("one\ntwo\n", encoding="utf-8")

    result = _invoke("review", "--dry-run", "--base", "no-such-base", "--cwd", str(repo))
    output = compact_cli_text(result.stdout + result.stderr)

    assert result.exit_code == 30, output
    assert "unknown base revision" in output


# --- §X11: --cwd in a subdirectory and the printed diff path -----------------


def _isolate_git_home(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    config = tmp_path / "empty.gitconfig"
    config.write_text("", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def test_cwd_in_a_subdirectory_reviews_the_containing_repository(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """``--cwd <subdir>`` resolves the repository top level and reviews it whole."""
    _isolate_git_home(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    (repo / "a.py").write_text("one\ntwo\n", encoding="utf-8")
    nested = repo / "src" / "nested"
    nested.mkdir(parents=True)

    result = _invoke("review", "--dry-run", "--base", "main", "--cwd", str(nested))
    output = compact_cli_text(result.stdout + result.stderr)

    assert result.exit_code == 0, output
    assert "not a git repository" not in output
    assert "- a.py" in output


def test_cwd_in_a_linked_worktree_subdirectory_reviews_that_worktree(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """A linked worktree keeps working when ``--cwd`` names a subdirectory."""
    _isolate_git_home(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    linked = tmp_path / "linked"
    _git(repo, "worktree", "add", "-q", "-b", "linked-branch", str(linked))
    (linked / "a.py").write_text("one\ntwo\n", encoding="utf-8")
    nested = linked / "src" / "nested"
    nested.mkdir(parents=True)

    result = _invoke("review", "--dry-run", "--base", "main", "--cwd", str(nested))
    output = compact_cli_text(result.stdout + result.stderr)

    assert result.exit_code == 0, output
    assert "not a git repository" not in output
    assert "- a.py" in output


def test_printed_diff_path_is_readable(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """D9: the diff path is printed readable, never as ``<redacted>.diff``."""
    import tempfile

    _isolate_git_home(tmp_path, monkeypatch)
    trigger = tmp_path / "k9Qz3Xm7Pw2R"
    trigger.mkdir()
    monkeypatch.setenv("TMPDIR", str(trigger))
    monkeypatch.setattr(tempfile, "tempdir", None)
    repo = _init_repo(tmp_path)
    (repo / "a.py").write_text("one\ntwo\n", encoding="utf-8")

    result = _invoke("review", "--dry-run", "--base", "main", "--cwd", str(repo))
    output = compact_cli_text(result.stdout + result.stderr)

    assert result.exit_code == 0, output
    path_lines = [
        line
        for line in output.splitlines()
        if line.startswith("»")
        and ("diff path" in line.lower() or "offline diff ready" in line.lower())
    ]
    assert path_lines, output
    unreadable = [line for line in path_lines if "<redacted>" in line or "review.diff" not in line]
    assert unreadable == [], unreadable


def test_cwd_outside_a_repository_keeps_its_message_and_code(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Characterisation: a path outside any repository still exits 30."""
    _isolate_git_home(tmp_path, monkeypatch)
    plain = tmp_path / "plain"
    plain.mkdir()

    result = _invoke("review", "--dry-run", "--base", "main", "--cwd", str(plain))
    output = compact_cli_text(result.stdout + result.stderr)

    assert result.exit_code == 30, output
    assert "not a git repository" in output


def test_cwd_subdirectory_source_stays_trusted(tmp_path: Path) -> None:
    """A repository resolved from its subdirectory keeps the trusted tier."""
    from mergecraft.offline_review import resolve_offline_review_trust_tier

    repo = _init_repo(tmp_path)
    nested = repo / "src" / "pkg"
    nested.mkdir(parents=True)

    tier = resolve_offline_review_trust_tier(cwd=repo.resolve(), invocation_root=nested.resolve())

    assert tier == "trusted"
