"""``mergecraft friend --hosted``: options, files, socket and stop (D1-D4).

Marked RED for the wave that adds the options and the hosted branch.
"""

from __future__ import annotations

import os
import re
import stat
import sys
from pathlib import Path
from typing import Any

import pytest
from tests.support.cli_text import compact_cli_text
from typer.testing import CliRunner

from mergecraft.cli.app import app

ENV = {"COLUMNS": "200", "NO_COLOR": "1", "TERM": "dumb"}
FRAME = "http://localhost:8787"

pytestmark = pytest.mark.xfail(reason="green after W2", strict=True)


@pytest.fixture
def socket_dir() -> Any:
    """A short directory, so a Unix socket path fits the platform's limit."""
    import shutil
    import tempfile

    base = "/tmp" if Path("/tmp").is_dir() else None
    directory = Path(tempfile.mkdtemp(prefix="mc-sock-", dir=base))
    try:
        yield directory
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def _required_args(directory: Path) -> list[str]:
    return [
        "--hosted",
        "--socket",
        str(directory / "friend.sock"),
        "--token-file",
        str(directory / "token"),
        "--frame-ancestor",
        FRAME,
    ]


def _invoke(
    monkeypatch: pytest.MonkeyPatch,
    args: list[str],
) -> tuple[Any, dict[str, Any]]:
    """Invoke the command with uvicorn patched to capture its configuration."""
    import uvicorn

    captured: dict[str, Any] = {}
    real_config = uvicorn.Config

    def fake_config(*call_args: Any, **kwargs: Any) -> Any:
        captured["kwargs"] = kwargs
        return real_config(*call_args, **kwargs)

    def fake_run(self: Any) -> None:
        captured["config"] = self.config

    monkeypatch.setattr(uvicorn, "Config", fake_config)
    monkeypatch.setattr(uvicorn.Server, "run", fake_run)
    result = CliRunner().invoke(app, ["friend", *args], env=ENV)
    return result, captured


def test_hosted_gives_uvicorn_uds_and_neither_host_nor_port(
    monkeypatch: pytest.MonkeyPatch, socket_dir: Path
) -> None:
    result, captured = _invoke(monkeypatch, _required_args(socket_dir))
    assert result.exit_code == 0, result.stderr
    kwargs = captured["kwargs"]
    assert kwargs["uds"] == str(socket_dir / "friend.sock")
    assert "host" not in kwargs
    assert "port" not in kwargs
    assert kwargs["access_log"] is False
    assert str(captured["config"].uds) == str(socket_dir / "friend.sock")


def test_hosted_never_opens_a_browser_or_resolves_a_workspace(
    monkeypatch: pytest.MonkeyPatch, socket_dir: Path
) -> None:
    from mergecraft.cli import friend_cmd

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("hosted mode must not reach the laptop path")

    monkeypatch.setattr(friend_cmd.webbrowser, "open", refuse)
    monkeypatch.setattr(friend_cmd, "local_workspace", refuse)
    monkeypatch.setattr(friend_cmd, "scan_clones", refuse)
    monkeypatch.setattr(friend_cmd, "select_port", refuse)
    result, _captured = _invoke(monkeypatch, _required_args(socket_dir))
    assert result.exit_code == 0, result.stderr


def test_hosted_needs_socket_token_file_and_frame_ancestor(
    monkeypatch: pytest.MonkeyPatch, socket_dir: Path
) -> None:
    args = _required_args(socket_dir)
    for option in ("--socket", "--token-file", "--frame-ancestor"):
        index = args.index(option)
        without = args[:index] + args[index + 2 :]
        result, _captured = _invoke(monkeypatch, without)
        assert result.exit_code == 2, option
        assert option in compact_cli_text(result.stderr)


def test_hosted_refuses_port_cwd_repos_dir_and_library_dir(
    monkeypatch: pytest.MonkeyPatch, socket_dir: Path
) -> None:
    base = _required_args(socket_dir)
    for extra, name in (
        (["--port", "9000"], "--port"),
        (["--port", "0"], "--port"),
        (["--cwd", "."], "--cwd"),
        (["--repos-dir", "."], "--repos-dir"),
        (["--library-dir", "."], "--library-dir"),
    ):
        result, _captured = _invoke(monkeypatch, [*base, *extra])
        assert result.exit_code == 2, name
        assert name in compact_cli_text(result.stderr)


def test_hosted_options_without_hosted_are_refused(
    monkeypatch: pytest.MonkeyPatch, socket_dir: Path
) -> None:
    for args, name in (
        (["--socket", str(socket_dir / "friend.sock")], "--socket"),
        (["--token-file", str(socket_dir / "token")], "--token-file"),
        (["--frame-ancestor", FRAME], "--frame-ancestor"),
        (["--print-contract"], "--print-contract"),
    ):
        result = CliRunner().invoke(app, ["friend", *args], env=ENV)
        assert result.exit_code == 2, name
        text = compact_cli_text(result.stderr)
        assert name in text
        # The refusal says the option belongs to --hosted, not that the option
        # does not exist at all.
        assert "--hosted" in text


def test_frame_ancestor_accepts_http_and_https_origins() -> None:
    from mergecraft.friend.hosted.server import parse_frame_ancestor

    assert parse_frame_ancestor("http://localhost:8787") == "http://localhost:8787"
    assert parse_frame_ancestor("https://my-ci.example.com") == "https://my-ci.example.com"
    assert parse_frame_ancestor("HTTPS://My-CI.Example.COM:443") == (
        "https://my-ci.example.com:443"
    )
    assert parse_frame_ancestor("http://127.0.0.1:8080") == "http://127.0.0.1:8080"
    assert parse_frame_ancestor("http://[::1]:8080") == "http://[::1]:8080"


def test_frame_ancestor_refuses_path_wildcard_list_and_injection() -> None:
    from mergecraft.friend.hosted.server import parse_frame_ancestor

    for value in (
        "http://a/",
        "http://a/x",
        "http://a?x=1",
        "http://a#x",
        "http://u@a",
        "*",
        "http://*.a",
        "http://a http://b",
        "http://a,http://b",
        "http://a; script-src *",
        "http://a'",
        "http://ä.example",
        "ftp://a",
        "",
    ):
        with pytest.raises(ValueError, match=r".+"):
            parse_frame_ancestor(value)


def test_the_cli_refuses_a_bad_frame_ancestor(
    monkeypatch: pytest.MonkeyPatch, socket_dir: Path
) -> None:
    args = _required_args(socket_dir)
    index = args.index("--frame-ancestor")
    args[index + 1] = "http://a/x"
    result, _captured = _invoke(monkeypatch, args)
    assert result.exit_code == 2
    assert "--frame-ancestor" in compact_cli_text(result.stderr)


def test_token_file_is_fresh_0640_and_replaces_old_content(
    monkeypatch: pytest.MonkeyPatch, socket_dir: Path
) -> None:
    token_path = socket_dir / "token"
    token_path.write_text("old-token-value-that-must-be-replaced", encoding="utf-8")
    os.chmod(token_path, 0o644)
    result, _captured = _invoke(monkeypatch, _required_args(socket_dir))
    assert result.exit_code == 0, result.stderr
    assert token_path.is_file()
    assert stat.S_IMODE(token_path.stat().st_mode) == 0o640
    token = token_path.read_text(encoding="utf-8")
    assert token != "old-token-value-that-must-be-replaced"
    assert len(token) >= 40
    assert "\n" not in token


def test_token_is_not_printed_or_in_argv_or_environment(
    monkeypatch: pytest.MonkeyPatch, socket_dir: Path
) -> None:
    result, _captured = _invoke(monkeypatch, _required_args(socket_dir))
    assert result.exit_code == 0, result.stderr
    token = (socket_dir / "token").read_text(encoding="utf-8")
    assert token not in result.stdout
    assert token not in result.stderr
    assert token not in os.environ.values()
    assert token not in " ".join(sys.argv)


def test_socket_parent_must_exist(monkeypatch: pytest.MonkeyPatch, socket_dir: Path) -> None:
    args = _required_args(socket_dir)
    args[args.index("--socket") + 1] = str(socket_dir / "missing" / "friend.sock")
    result, _captured = _invoke(monkeypatch, args)
    assert result.exit_code == 2
    assert "--socket" in compact_cli_text(result.stderr)


def test_a_regular_file_at_the_socket_path_is_refused(
    monkeypatch: pytest.MonkeyPatch, socket_dir: Path
) -> None:
    (socket_dir / "friend.sock").write_text("not a socket", encoding="utf-8")
    result, _captured = _invoke(monkeypatch, _required_args(socket_dir))
    assert result.exit_code == 2
    assert "--socket" in compact_cli_text(result.stderr)


def test_print_contract_prints_the_number_and_exits_0(
    monkeypatch: pytest.MonkeyPatch, socket_dir: Path
) -> None:
    result = CliRunner().invoke(app, ["friend", "--hosted", "--print-contract"], env=ENV)
    assert result.exit_code == 0
    assert result.stdout == "1\n"
    assert list(socket_dir.iterdir()) == []


def test_help_lists_the_hosted_options_and_no_address_option() -> None:
    result = CliRunner().invoke(app, ["friend", "--help"], env=ENV)
    assert result.exit_code == 0
    text = compact_cli_text(result.stdout)
    for option in ("--hosted", "--socket", "--token-file", "--frame-ancestor", "--print-contract"):
        assert option in text
    # ``--hosted`` is the only option beginning with ``--host``.
    assert re.search(r"--host(?![\w-])", text) is None
    assert "--bind" not in text
