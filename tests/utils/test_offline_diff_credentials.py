"""Untracked credential files are never review input (§C1; D1, D2).

The default local materialization adds every eligible untracked file to the
diff. A credential file (``.env*``, ``.mergecraft/config.local.yaml``, the file
``MERGECRAFT_ENV`` names) must be excluded *before* its bytes are read, and
reported as a coverage limitation instead.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from typer.testing import CliRunner

from mergecraft.cli.app import app
from mergecraft.utils.offline_diff import (
    git_uncommitted_diff_with_limitations,
    git_unstaged_diff_with_limitations,
    materialize_diff,
)
from tests.support.cli_text import compact_cli_text

if TYPE_CHECKING:
    from _pytest.monkeypatch import MonkeyPatch

runner = CliRunner()
_ENV = {"NO_COLOR": "1", "TERM": "dumb"}

# A placeholder, never a credential (§13).
PLACEHOLDER = "FOO_API_KEY=placeholder-not-a-secret"


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


def _init_repo(tmp_path: Path, *, gitignore: str | None = None) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")
    (repo / "a.py").write_text("def a():\n    return 1\n", encoding="utf-8")
    if gitignore is not None:
        (repo / ".gitignore").write_text(gitignore, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def _limitations(result: Any) -> tuple[str, ...]:
    return tuple(getattr(result, "coverage_limitations", ()) or ())


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_untracked_dotenv_is_not_review_input(tmp_path: Path) -> None:
    """An untracked ``.env`` beside an edit is neither diffed nor read."""
    repo = _init_repo(tmp_path)
    (repo / "a.py").write_text("def a():\n    return 2\n", encoding="utf-8")
    (repo / ".env").write_text(f"{PLACEHOLDER}\n", encoding="utf-8")

    result = materialize_diff(cwd=repo, out_dir=tmp_path / "out", base="main")
    text = result.path.read_text(encoding="utf-8")

    assert "+++ b/a.py" in text
    assert ".env" not in text
    assert "credential file not reviewed: .env" in _limitations(result)


@pytest.mark.xfail(reason="green after W2", strict=True)
@pytest.mark.parametrize(
    "rel",
    [
        ".env.local",
        ".envrc",
        "sub/.env",
        ".env.example",
        ".mergecraft/config.local.yaml",
    ],
)
def test_credential_spellings_are_excluded(tmp_path: Path, rel: str) -> None:
    """Every documented spelling is excluded wherever it lives in the tree."""
    repo = _init_repo(tmp_path)
    target = repo / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"{PLACEHOLDER}\n", encoding="utf-8")

    result = materialize_diff(cwd=repo, out_dir=tmp_path / "out", base="main")
    text = result.path.read_text(encoding="utf-8")

    assert rel not in text
    assert f"credential file not reviewed: {rel}" in _limitations(result)


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_mergecraft_env_named_file_is_excluded(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """The file ``MERGERCRAFT_ENV`` names is a credential file, whatever its name."""
    repo = _init_repo(tmp_path)
    target = repo / "secrets" / "dev.vars"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"{PLACEHOLDER}\n", encoding="utf-8")
    monkeypatch.setenv("MERGERCRAFT_ENV", str(target))

    result = materialize_diff(cwd=repo, out_dir=tmp_path / "out", base="main")
    text = result.path.read_text(encoding="utf-8")

    assert "dev.vars" not in text
    assert "credential file not reviewed: secrets/dev.vars" in _limitations(result)


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_credential_file_is_never_read(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """The exclusion happens before ``read_bytes``, so the secret never leaves disk."""
    repo = _init_repo(tmp_path)
    env_path = repo / ".env"
    env_path.write_text(f"{PLACEHOLDER}\n", encoding="utf-8")

    reads: list[Path] = []
    real_read_bytes = Path.read_bytes

    def spy_read_bytes(path: Path) -> bytes:
        reads.append(path)
        return real_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", spy_read_bytes)

    materialize_diff(cwd=repo, out_dir=tmp_path / "out", base="main")

    assert env_path not in reads


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_unstaged_and_uncommitted_modes_exclude_credentials(tmp_path: Path) -> None:
    """Both explicit uncommitted modes share the same credential exclusion."""
    repo = _init_repo(tmp_path)
    (repo / "a.py").write_text("def a():\n    return 2\n", encoding="utf-8")
    (repo / ".env").write_text(f"{PLACEHOLDER}\n", encoding="utf-8")

    unstaged_text, unstaged_limits = git_unstaged_diff_with_limitations(cwd=repo)
    uncommitted_text, uncommitted_limits = git_uncommitted_diff_with_limitations(cwd=repo)

    assert ".env" not in unstaged_text
    assert ".env" not in uncommitted_text
    assert "credential file not reviewed: .env" in unstaged_limits
    assert "credential file not reviewed: .env" in uncommitted_limits


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_review_dry_run_lists_only_source(tmp_path: Path) -> None:
    """The CLI summary names the source file and reports the credential file."""
    repo = _init_repo(tmp_path)
    (repo / "a.py").write_text("def a():\n    return 2\n", encoding="utf-8")
    (repo / ".env").write_text(f"{PLACEHOLDER}\n", encoding="utf-8")

    result = runner.invoke(
        app,
        ["review", "--dry-run", "--base", "main", "--cwd", str(repo)],
        env=_ENV,
    )
    output = compact_cli_text(result.stdout + result.stderr)

    assert result.exit_code == 0, output
    assert "- a.py" in output
    assert "- .env" not in output


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_only_change_is_a_credential_file_is_inconclusive(tmp_path: Path) -> None:
    """A review whose only change is a credential file cannot report a pass."""
    repo = _init_repo(tmp_path)
    (repo / ".env").write_text(f"{PLACEHOLDER}\n", encoding="utf-8")

    result = runner.invoke(
        app,
        ["review", "--dry-run", "--base", "main", "--cwd", str(repo)],
        env=_ENV,
    )
    output = compact_cli_text(result.stdout + result.stderr)

    assert result.exit_code == 20, output
    assert ".env" in output


def test_tracked_dotenv_change_is_still_reviewed(tmp_path: Path) -> None:
    """A tracked ``.env`` arrives through git's diff, as before."""
    repo = _init_repo(tmp_path)
    (repo / ".env").write_text(f"{PLACEHOLDER}\n", encoding="utf-8")
    _git(repo, "add", "-f", ".env")
    _git(repo, "commit", "-q", "-m", "track env")
    (repo / ".env").write_text(f"{PLACEHOLDER}\nSECOND=placeholder\n", encoding="utf-8")

    result = materialize_diff(cwd=repo, out_dir=tmp_path / "out", base="main")
    text = result.path.read_text(encoding="utf-8")

    assert "+++ b/.env" in text


def test_gitignored_dotenv_stays_silent(tmp_path: Path) -> None:
    """An ignored ``.env`` is outside source scope, not a coverage limitation."""
    repo = _init_repo(tmp_path, gitignore=".env\n")
    (repo / ".env").write_text(f"{PLACEHOLDER}\n", encoding="utf-8")

    result = materialize_diff(cwd=repo, out_dir=tmp_path / "out", base="main")

    assert not any(".env" in item for item in _limitations(result))


def test_ordinary_untracked_file_still_included(tmp_path: Path) -> None:
    """The credential filter does not narrow ordinary untracked additions."""
    repo = _init_repo(tmp_path)
    (repo / "new_module.py").write_text("value = 1\n", encoding="utf-8")

    result = materialize_diff(cwd=repo, out_dir=tmp_path / "out", base="main")
    text = result.path.read_text(encoding="utf-8")

    assert "+++ b/new_module.py" in text
