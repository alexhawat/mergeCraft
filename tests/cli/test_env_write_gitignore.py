"""``provider auth --scope local`` leaves ``.env`` ignored, or refuses (§C1; D3, D4).

The CLI path is the one an operator uses. A repository without ``.gitignore``
must gain the ignore rule with the write; a repository whose ignore rules
cannot hide the file must fail the command and leave no file behind.
"""

from __future__ import annotations

import getpass
import re
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from tests.cli.support_provider_registry import (
    AUTH_KIND_API_KEY,
    CUSTOM_BASE_URL,
    scaffold_mergecraft_home,
    write_provider_entry,
)
from tests.support.cli_text import compact_cli_text
from typer.testing import CliRunner

from mergecraft.cli.app import app

if TYPE_CHECKING:
    from _pytest.monkeypatch import MonkeyPatch

runner = CliRunner()
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_ENV = {"NO_COLOR": "1", "TERM": "dumb"}


def _plain(text: str) -> str:
    return _ANSI.sub("", text)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, check=False, capture_output=True, text=True)


def _init_repo(tmp_path: Path, *, gitignore: str | None = None) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")
    (repo / "README.md").write_text("fixture\n", encoding="utf-8")
    if gitignore is not None:
        (repo / ".gitignore").write_text(gitignore, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def _provider_repo(repo: Path) -> None:
    scaffold_mergecraft_home(repo)
    write_provider_entry(
        repo,
        label="acme",
        env_index=1,
        url=CUSTOM_BASE_URL,
        auth_kind=AUTH_KIND_API_KEY,
    )


def _no_network(monkeypatch: MonkeyPatch) -> None:
    """Stub key validation and HTTP so the command never reaches a provider."""
    from mergecraft.cli import auth_cmd

    monkeypatch.setattr(auth_cmd, "_validate_openai_compatible_key", lambda **_kw: True)
    transport = httpx.MockTransport(lambda _req: httpx.Response(200, json={"choices": []}))
    real_client = httpx.Client

    def _factory(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs.setdefault("transport", transport)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(auth_cmd.httpx, "Client", _factory)


def _auth(repo: Path, monkeypatch: MonkeyPatch) -> Any:
    monkeypatch.setattr(getpass, "getpass", lambda _prompt: "acme-placeholder-key")
    return runner.invoke(
        app,
        [
            "provider",
            "auth",
            "acme",
            "--scope",
            "local",
            "--api-key-stdin",
            "--cwd",
            str(repo),
        ],
        input="acme-placeholder-key\n",
        env=_ENV,
    )


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_local_scope_leaves_env_ignored(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """A successful write into a repository without ``.gitignore`` ignores ``.env``."""
    repo = _init_repo(tmp_path)
    _provider_repo(repo)
    _no_network(monkeypatch)

    result = _auth(repo, monkeypatch)

    assert result.exit_code == 0, _plain(result.stdout + result.stderr)
    assert (repo / ".env").is_file()
    assert _git(repo, "check-ignore", "-q", "--no-index", "--", ".env").returncode == 0


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_a_rule_that_cannot_ignore_refuses(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """A deeper negation keeps ``.env`` visible, so the command refuses and writes nothing."""
    repo = _init_repo(tmp_path)
    _provider_repo(repo)
    _no_network(monkeypatch)
    nested = repo / "sub"
    nested.mkdir()
    (nested / ".gitignore").write_text("!.env\n", encoding="utf-8")
    monkeypatch.setenv("MERGECRAFT_ENV", str(nested / ".env"))

    result = _auth(repo, monkeypatch)
    output = compact_cli_text(result.stdout + result.stderr)

    assert result.exit_code != 0, output
    assert ".gitignore" in output
    assert not (nested / ".env").exists()
