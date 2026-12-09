"""The ``.env`` writer and the ignore-rule appender never write through a link.

A cloned repository can carry ``.env`` or ``.gitignore`` as a symbolic link. The
credential writer refuses both, names the relative path, says nothing was written,
and leaves every link target byte-identical. A ``MERGECRAFT_ENV`` file the operator
named is the operator's choice and is written as before.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import typer

from mergecraft.cli.auth_cmd import write_env_value
from mergecraft.utils.git_ignore import NotIgnoredError, ensure_git_ignored
from tests.support.cli_text import compact_cli_text

# A placeholder, never a credential.
PLACEHOLDER = "placeholder-not-a-secret"
OUTSIDE_BYTES = b"# a file outside the repository\nkeep=me\n"


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, check=False, capture_output=True, text=True)


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")
    (repo / "a.py").write_text("value = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def _outside(tmp_path: Path, name: str) -> Path:
    target = tmp_path / "elsewhere" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(OUTSIDE_BYTES)
    return target


def _refusal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], env_path: Path
) -> tuple[int | None, str]:
    with pytest.raises(typer.Exit) as excinfo:
        write_env_value(env_path, "FOO_API_KEY", PLACEHOLDER)
    err = compact_cli_text(capsys.readouterr().err)
    assert str(tmp_path) not in err, "a refusal names relative paths only"
    return excinfo.value.exit_code, err


@pytest.fixture(autouse=True)
def _no_operator_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MERGECRAFT_ENV", raising=False)


@pytest.mark.xfail(reason="green after W6", strict=True)
def test_linked_gitignore_is_refused_and_its_target_untouched(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path)
    outside = _outside(tmp_path, "gitignore")
    (repo / ".gitignore").symlink_to(outside)

    code, err = _refusal(tmp_path, capsys, repo / ".env")

    assert code == 30
    assert ".gitignore" in err
    assert "nothing was written" in err
    assert outside.read_bytes() == OUTSIDE_BYTES
    assert (repo / ".gitignore").is_symlink()
    assert not (repo / ".env").exists()


@pytest.mark.xfail(reason="green after W6", strict=True)
@pytest.mark.parametrize("where", ["outside", "inside"])
def test_linked_env_is_refused_and_its_target_untouched(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], where: str
) -> None:
    repo = _repo(tmp_path)
    (repo / ".gitignore").write_text(".env\nreal.env\n", encoding="utf-8")
    if where == "outside":
        target = _outside(tmp_path, "outside.env")
    else:
        target = repo / "real.env"
        target.write_bytes(OUTSIDE_BYTES)
    (repo / ".env").symlink_to(target)
    gitignore_before = (repo / ".gitignore").read_bytes()

    code, err = _refusal(tmp_path, capsys, repo / ".env")

    assert code == 30
    assert ".env" in err
    assert "nothing was written" in err
    assert target.read_bytes() == OUTSIDE_BYTES
    assert (repo / ".env").is_symlink()
    assert (repo / ".gitignore").read_bytes() == gitignore_before


@pytest.mark.xfail(reason="green after W6", strict=True)
def test_env_that_is_not_a_regular_file_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo(tmp_path)
    (repo / ".gitignore").write_text(".env\n", encoding="utf-8")
    (repo / ".env").mkdir()

    code, err = _refusal(tmp_path, capsys, repo / ".env")

    assert code == 30
    assert "nothing was written" in err
    assert (repo / ".env").is_dir()


@pytest.mark.xfail(reason="green after W6", strict=True)
def test_ignore_appender_refuses_a_linked_gitignore(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    outside = _outside(tmp_path, "gitignore")
    (repo / ".gitignore").symlink_to(outside)

    with pytest.raises(NotIgnoredError) as excinfo:
        ensure_git_ignored(repo / ".env")

    assert ".gitignore" in str(excinfo.value)
    assert str(tmp_path) not in str(excinfo.value)
    assert outside.read_bytes() == OUTSIDE_BYTES


def test_regular_env_and_gitignore_are_still_written(tmp_path: Path) -> None:
    repo = _repo(tmp_path)

    assert write_env_value(repo / ".env", "FOO_API_KEY", PLACEHOLDER) is True

    assert (repo / ".env").is_file()
    assert not (repo / ".env").is_symlink()
    assert (repo / ".gitignore").read_text(encoding="utf-8").splitlines() == [".env"]
    assert _git(repo, "check-ignore", "-q", "--no-index", "--", ".env").returncode == 0


def test_operator_named_env_file_is_written_through_its_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``MERGECRAFT_ENV`` names the operator's own file; a link there is their choice."""
    store = tmp_path / "store" / "mergecraft.env"
    store.parent.mkdir()
    store.write_text("", encoding="utf-8")
    link = tmp_path / "home" / "mergecraft.env"
    link.parent.mkdir()
    link.symlink_to(store)
    monkeypatch.setenv("MERGECRAFT_ENV", str(link))

    assert write_env_value(link, "FOO_API_KEY", PLACEHOLDER) is True

    assert f"FOO_API_KEY={PLACEHOLDER}" in link.read_text(encoding="utf-8")
