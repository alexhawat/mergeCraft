"""``mergecraft friend``: options, bind address, address line and browser."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any

import pytest
from tests.support.cli_text import compact_cli_text
from typer.testing import CliRunner

from mergecraft.cli.app import app
from mergecraft.cli.exits import CLI_CONFIGURATION_EXIT_CODE

ENV = {"COLUMNS": "200", "NO_COLOR": "1", "TERM": "dumb"}
NARROW_ENV = {**ENV, "COLUMNS": "40"}
ADDRESS = re.compile(r"http://127\.0\.0\.1:(?P<port>\d+)/#token=(?P<token>\S{40,})")


def _invoke(
    monkeypatch: pytest.MonkeyPatch,
    args: list[str],
    *,
    env: dict[str, str] = ENV,
) -> tuple[Any, dict[str, Any], list[str]]:
    """Invoke the command with uvicorn and the browser patched out."""
    import uvicorn

    from mergecraft.cli import friend_cmd

    captured: dict[str, Any] = {}
    opened: list[str] = []

    def fake_run(self: Any) -> None:
        captured["config"] = self.config
        captured["state"] = self.config.app.state.friend

    monkeypatch.setattr(uvicorn.Server, "run", fake_run)
    monkeypatch.setattr(friend_cmd, "select_port", lambda: 43117)
    monkeypatch.setattr(friend_cmd.webbrowser, "open", lambda url: opened.append(url) or True)
    result = CliRunner().invoke(app, ["friend", *args], env=env)
    return result, captured, opened


def test_root_help_lists_friend() -> None:
    result = CliRunner().invoke(app, ["--help"], env=ENV)
    assert result.exit_code == 0
    assert "Open the local visual editor for review pipelines." in compact_cli_text(result.stdout)


def test_friend_help_has_no_host_option(monkeypatch: pytest.MonkeyPatch) -> None:
    result = CliRunner().invoke(app, ["friend", "--help"], env=ENV)
    assert result.exit_code == 0
    text = compact_cli_text(result.stdout)
    for option in ("--port", "--no-open", "--cwd"):
        assert option in text
    assert "--host" not in text


def test_binds_loopback_only(monkeypatch: pytest.MonkeyPatch) -> None:
    result, captured, _opened = _invoke(monkeypatch, [])
    assert result.exit_code == 0
    config = captured["config"]
    assert config.host == "127.0.0.1"
    assert config.access_log is False


def test_prints_one_address_line_with_token_fragment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, _captured, _opened = _invoke(monkeypatch, [], env=NARROW_ENV)
    assert result.exit_code == 0
    lines = [line for line in result.stderr.splitlines() if ADDRESS.search(line)]
    assert len(lines) == 1
    match = ADDRESS.search(lines[0])
    assert match is not None
    assert match.group("port") == "43117"
    assert lines[0].startswith("mergecraft friend listening on http://127.0.0.1:")


def test_opens_the_browser_once(monkeypatch: pytest.MonkeyPatch) -> None:
    result, _captured, opened = _invoke(monkeypatch, [])
    assert result.exit_code == 0
    assert len(opened) == 1
    assert ADDRESS.search(opened[0]) is not None


def test_no_open_does_not_open(monkeypatch: pytest.MonkeyPatch) -> None:
    result, _captured, opened = _invoke(monkeypatch, ["--no-open"])
    assert result.exit_code == 0
    assert opened == []


def test_browser_failure_keeps_serving(monkeypatch: pytest.MonkeyPatch) -> None:
    import uvicorn

    from mergecraft.cli import friend_cmd

    served: list[str] = []

    def fake_run(self: Any) -> None:
        served.append("served")

    def failing_open(_url: str) -> bool:
        raise OSError("no browser")

    monkeypatch.setattr(uvicorn.Server, "run", fake_run)
    monkeypatch.setattr(friend_cmd, "select_port", lambda: 43117)
    monkeypatch.setattr(friend_cmd.webbrowser, "open", failing_open)
    result = CliRunner().invoke(app, ["friend"], env=ENV)
    assert result.exit_code == 0
    assert served == ["served"]
    assert "could not open a browser" in compact_cli_text(result.stderr)


def test_missing_cwd_exits_30(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    result = CliRunner().invoke(app, ["friend", "--cwd", str(missing)], env=ENV)
    assert result.exit_code == CLI_CONFIGURATION_EXIT_CODE


def test_token_is_not_in_environment_or_argv(monkeypatch: pytest.MonkeyPatch) -> None:
    result, _captured, _opened = _invoke(monkeypatch, [])
    assert result.exit_code == 0
    match = ADDRESS.search(result.stderr)
    assert match is not None
    token = match.group("token")
    assert token not in os.environ.values()
    assert token not in " ".join(sys.argv)


def test_repos_dir_must_be_a_directory(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    result = CliRunner().invoke(app, ["friend", "--repos-dir", str(missing)], env=ENV)
    assert result.exit_code == CLI_CONFIGURATION_EXIT_CODE
    assert "--repos-dir" in compact_cli_text(result.stderr)


def test_repos_dir_is_repeatable(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    one = tmp_path / "one"
    two = tmp_path / "two"
    one.mkdir()
    two.mkdir()
    result, _captured, _opened = _invoke(
        monkeypatch,
        ["--repos-dir", str(one), "--repos-dir", str(two), "--no-open"],
    )
    assert result.exit_code == 0


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_library_dir_appears_in_help() -> None:
    result = CliRunner().invoke(app, ["friend", "--help"], env=ENV)
    assert result.exit_code == 0
    assert "--library-dir" in compact_cli_text(result.stdout)


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_library_dir_that_is_a_file_exits_30(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    not_a_directory = tmp_path / "file"
    not_a_directory.write_text("x", encoding="utf-8")
    result = CliRunner().invoke(app, ["friend", "--library-dir", str(not_a_directory)], env=ENV)
    assert result.exit_code == CLI_CONFIGURATION_EXIT_CODE
    assert str(not_a_directory) in compact_cli_text(result.stderr)


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_xdg_config_home_does_not_move_the_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _plain, plain_state, _opened = _invoke(monkeypatch, ["--no-open"])
    env = {**ENV, "XDG_CONFIG_HOME": str(tmp_path / "elsewhere")}
    result, captured, _opened_again = _invoke(monkeypatch, ["--no-open"], env=env)
    assert result.exit_code == 0
    assert captured["state"].library_dir == plain_state["state"].library_dir
    assert str(tmp_path / "elsewhere") not in str(captured["state"].library_dir)


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_repos_dir_and_library_dir_together(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo_dir = tmp_path / "repos"
    library_dir = tmp_path / "library"
    repo_dir.mkdir()
    result, captured, _opened = _invoke(
        monkeypatch,
        ["--repos-dir", str(repo_dir), "--library-dir", str(library_dir), "--no-open"],
    )
    assert result.exit_code == 0
    state = captured["state"]
    assert state.library_dir == library_dir
    match = ADDRESS.search(result.stderr)
    assert match is not None
    token = match.group("token")
    for text in (str(repo_dir), str(library_dir)):
        assert text not in result.stderr
        assert text not in token
        assert text not in os.environ.values()


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_either_bad_directory_exits_30_and_names_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    good = tmp_path / "good"
    good.mkdir()
    bad = tmp_path / "bad"
    bad.write_text("x", encoding="utf-8")

    first = CliRunner().invoke(
        app,
        ["friend", "--repos-dir", str(bad), "--library-dir", str(good)],
        env=ENV,
    )
    assert first.exit_code == CLI_CONFIGURATION_EXIT_CODE
    assert str(bad) in compact_cli_text(first.stderr)
    assert str(good) not in compact_cli_text(first.stderr)

    second = CliRunner().invoke(
        app,
        ["friend", "--repos-dir", str(good), "--library-dir", str(bad)],
        env=ENV,
    )
    assert second.exit_code == CLI_CONFIGURATION_EXIT_CODE
    assert str(bad) in compact_cli_text(second.stderr)
    assert str(good) not in compact_cli_text(second.stderr)
