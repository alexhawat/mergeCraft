"""CLI help / version smoke tests (offline)."""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

from mergecraft import __version__
from mergecraft.cli.app import app

runner = CliRunner()


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_cli_help() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "init" in result.stdout
    assert "auth" in result.stdout
    assert "review" in result.stdout
    assert "watch" not in result.stdout
    assert "friend" not in result.stdout
    assert "diff-review" not in result.stdout
    assert "gha" not in result.stdout


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_cli_help_all_lists_experimental_commands() -> None:
    result = runner.invoke(app, ["--help-all"])
    assert result.exit_code == 0
    assert "watch" in result.stdout
    assert "friend" in result.stdout
    assert "diff-review" not in result.stdout
    assert "gha" not in result.stdout


def test_cli_version_flag() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.stdout


def test_cli_version_command() -> None:
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert __version__ in result.stdout


def test_cli_init_help() -> None:
    result = runner.invoke(app, ["init", "--help"])
    assert result.exit_code == 0
    assert "Scaffold" in result.stdout or "scaffold" in result.stdout.lower()


def test_cli_auth_help() -> None:
    result = runner.invoke(app, ["auth", "--help"])
    assert result.exit_code == 0
    assert "codex" in result.stdout
    assert "claude" in result.stdout


def test_cli_gha_help() -> None:
    result = runner.invoke(app, ["gha", "--help"])
    assert result.exit_code == 0
