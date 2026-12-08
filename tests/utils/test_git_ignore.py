"""``ensure_git_ignored`` makes a written ``.env`` invisible to git (§C1; D3).

A command that writes a credential file must leave it ignored, or refuse. The
helper is checked through real git in disposable repositories; ``check-ignore``
is the observable, not the text of ``.gitignore``.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import typer

from mergecraft.cli.auth_cmd import write_env_value
from tests.support.cli_text import compact_cli_text

# A placeholder, never a credential (§13).
PLACEHOLDER = "placeholder-not-a-secret"


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, check=False, capture_output=True, text=True)


def _init_repo(tmp_path: Path, *, gitignore: str | None = None) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")
    (repo / "a.py").write_text("value = 1\n", encoding="utf-8")
    if gitignore is not None:
        (repo / ".gitignore").write_text(gitignore, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def _git_ignore() -> object:
    """Return the helper module, failing on an assertion when it is absent."""
    import importlib

    try:
        module = importlib.import_module("mergecraft.utils.git_ignore")
    except ModuleNotFoundError:
        module = None
    assert module is not None, "mergecraft.utils.git_ignore is not implemented"
    return module


def _ignored(repo: Path, rel: str) -> bool:
    return _git(repo, "check-ignore", "-q", "--no-index", "--", rel).returncode == 0


def test_unignored_env_gets_ignore_rule(tmp_path: Path) -> None:
    """A repository without ``.gitignore`` gets the ``.env`` rule ``init`` writes."""
    git_ignore = _git_ignore()

    repo = _init_repo(tmp_path)

    git_ignore.ensure_git_ignored(repo / ".env")

    assert (repo / ".gitignore").read_text(encoding="utf-8").splitlines() == [".env"]
    assert _ignored(repo, ".env")


def test_nested_env_gets_anchored_rule(tmp_path: Path) -> None:
    """A nested credential file gets a root-anchored rule, not a bare basename."""
    git_ignore = _git_ignore()

    repo = _init_repo(tmp_path)
    (repo / "cfg").mkdir()

    git_ignore.ensure_git_ignored(repo / "cfg" / "local.env")

    assert "/cfg/local.env" in (repo / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert _ignored(repo, "cfg/local.env")


def test_negated_rule_refuses(tmp_path: Path) -> None:
    """A deeper ``!.env`` keeps the file visible, so the write must refuse."""
    git_ignore = _git_ignore()

    repo = _init_repo(tmp_path, gitignore="*.env\n!.env\n")
    (repo / "sub").mkdir()
    (repo / "sub" / ".gitignore").write_text("!.env\n", encoding="utf-8")

    with pytest.raises(git_ignore.NotIgnoredError):
        git_ignore.ensure_git_ignored(repo / "sub" / ".env")

    assert not (repo / "sub" / ".env").exists()


def test_check_ignore_failure_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An unreadable ``check-ignore`` answer fails closed."""
    git_ignore = _git_ignore()

    repo = _init_repo(tmp_path)

    def failing_git(args: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 128, "", "boom")

    monkeypatch.setattr(git_ignore, "_run_git", failing_git)

    with pytest.raises(git_ignore.NotIgnoredError):
        git_ignore.ensure_git_ignored(repo / ".env")


def test_write_env_value_leaves_env_ignored(tmp_path: Path) -> None:
    """The production writer leaves the file it wrote ignored by git."""
    repo = _init_repo(tmp_path)

    assert write_env_value(repo / ".env", "FOO_API_KEY", PLACEHOLDER) is True

    assert (repo / ".env").is_file()
    assert _ignored(repo, ".env")


def test_already_ignored_env_leaves_gitignore_unchanged(tmp_path: Path) -> None:
    """An existing ignore rule is not duplicated by the writer."""
    repo = _init_repo(tmp_path, gitignore=".env\n")
    before = (repo / ".gitignore").read_bytes()

    assert write_env_value(repo / ".env", "FOO_API_KEY", PLACEHOLDER) is True

    assert (repo / ".gitignore").read_bytes() == before


def test_tracked_env_still_refused_with_the_old_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The tracked-file refusal is unchanged and still comes first."""
    repo = _init_repo(tmp_path)
    (repo / ".env").write_text(f"FOO_API_KEY={PLACEHOLDER}\n", encoding="utf-8")
    _git(repo, "add", "-f", ".env")
    _git(repo, "commit", "-q", "-m", "track env")

    with pytest.raises(typer.Exit) as excinfo:
        write_env_value(repo / ".env", "FOO_API_KEY", "replacement")

    assert excinfo.value.exit_code == 30
    err = compact_cli_text(capsys.readouterr().err)
    assert "tracked by Git" in err


def test_env_outside_any_repository_is_written(tmp_path: Path) -> None:
    """A ``MERGECRAFT_ENV`` file outside a checkout has nothing to ignore."""
    target = tmp_path / "outside" / ".env"
    target.parent.mkdir()

    assert write_env_value(target, "FOO_API_KEY", PLACEHOLDER) is True

    assert target.is_file()


def test_git_root_probe_failure_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A git failure while locating the root is not "outside a repository"."""
    git_ignore = _git_ignore()
    repo = _init_repo(tmp_path)
    real_run = git_ignore._run_git

    def failing_root(args: list[str], **kwargs: object) -> object:
        if args[:2] == ["rev-parse", "--show-toplevel"]:
            raise FileNotFoundError("git")
        return real_run(args, **kwargs)

    monkeypatch.setattr(git_ignore, "_run_git", failing_root)

    with pytest.raises(git_ignore.NotIgnoredError):
        git_ignore.ensure_git_ignored(repo / ".env")

    assert not (repo / ".env").exists()


def test_unreadable_gitignore_refuses(tmp_path: Path) -> None:
    """A ``.gitignore`` that cannot be decoded fails closed, never tracebacks."""
    git_ignore = _git_ignore()
    repo = _init_repo(tmp_path)
    (repo / ".gitignore").write_bytes(b"\xffnot-utf8\n")

    with pytest.raises(git_ignore.NotIgnoredError):
        git_ignore.ensure_git_ignored(repo / ".env")

    assert not (repo / ".env").exists()
