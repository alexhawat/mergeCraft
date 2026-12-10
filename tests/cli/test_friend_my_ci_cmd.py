"""``mergecraft friend --my-ci``: the address rule and the agent token (D1, D2)."""

from __future__ import annotations

import os
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from tests.friend.support_my_ci import TOKEN
from tests.support.cli_text import compact_cli_text
from typer.testing import CliRunner

from mergecraft.cli.app import app

ENV = {"COLUMNS": "200", "NO_COLOR": "1", "TERM": "dumb"}
ADDRESS = re.compile(r"http://127\.0\.0\.1:(?P<port>\d+)/#token=(?P<token>\S{40,})")
META = {"contract": 1, "editor": {"state": "not-running", "detail": "", "contract": None}}


def _invoke(
    monkeypatch: pytest.MonkeyPatch,
    args: list[str],
    *,
    env: dict[str, str] | None = None,
    meta: dict[str, Any] | None = None,
) -> tuple[Any, dict[str, Any]]:
    """Invoke the command with uvicorn, the browser and my-ci's meta patched out."""
    import uvicorn

    from mergecraft.cli import friend_cmd
    from mergecraft.friend.hosted import client as my_ci_client

    captured: dict[str, Any] = {}
    answer = META if meta is None else meta

    def fake_run(self: Any, sockets: Any = None) -> None:
        captured["config"] = self.config
        captured["state"] = self.config.app.state.friend
        captured["token_in_env"] = "MERGECRAFT_MY_CI_TOKEN" in os.environ

    monkeypatch.setattr(uvicorn.Server, "run", fake_run)
    monkeypatch.setattr(friend_cmd, "select_port", lambda: 43117)
    monkeypatch.setattr(friend_cmd.webbrowser, "open", lambda _url: True)
    monkeypatch.setattr(my_ci_client.MyCiClient, "meta", lambda _self: answer)
    result = CliRunner().invoke(app, ["friend", *args], env=env or ENV)
    return result, captured


@pytest.mark.parametrize("contract", [1, 2])
def test_the_laptop_accepts_the_my_ci_contracts_it_speaks(
    monkeypatch: pytest.MonkeyPatch, contract: int
) -> None:
    result, captured = _invoke(
        monkeypatch,
        ["--my-ci", "https://my-ci.example", "--no-open"],
        env={**ENV, "MERGECRAFT_MY_CI_TOKEN": TOKEN},
        meta={**META, "contract": contract},
    )
    assert result.exit_code == 0, result.stderr
    connection = captured["state"].my_ci
    assert connection.state == "ok"
    assert connection.contract == contract


@pytest.mark.parametrize("contract", [0, 3])
def test_another_my_ci_contract_is_a_mismatch_that_names_it(
    monkeypatch: pytest.MonkeyPatch, contract: int
) -> None:
    result, captured = _invoke(
        monkeypatch,
        ["--my-ci", "https://my-ci.example", "--no-open"],
        env={**ENV, "MERGECRAFT_MY_CI_TOKEN": TOKEN},
        meta={**META, "contract": contract},
    )
    assert result.exit_code == 0, result.stderr
    connection = captured["state"].my_ci
    assert connection.state == "contract-mismatch"
    assert str(contract) in (connection.detail or "")


def test_the_laptop_contract_set_is_exactly_one_and_two() -> None:
    """The laptop accepts my-ci's agent contracts 1 and 2 and nothing else.

    Hosted mode is not widened: it still answers and accepts exactly
    ``CONTRACT_VERSION`` (see the hosted start-up test and the hosted page's
    mismatch test).
    """
    from mergecraft.friend.hosted import CONTRACT_VERSION, MY_CI_CONTRACTS

    assert frozenset({1, 2}) == MY_CI_CONTRACTS
    assert CONTRACT_VERSION in MY_CI_CONTRACTS


def test_https_address_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    result, captured = _invoke(
        monkeypatch,
        ["--my-ci", "https://my-ci.example", "--no-open"],
        env={**ENV, "MERGECRAFT_MY_CI_TOKEN": TOKEN},
    )
    assert result.exit_code == 0, result.stderr
    assert captured["state"].my_ci.origin == "https://my-ci.example"


@pytest.mark.parametrize("host", ["127.0.0.1", "[::1]", "localhost"])
def test_http_on_loopback_is_accepted(monkeypatch: pytest.MonkeyPatch, host: str) -> None:
    result, captured = _invoke(
        monkeypatch,
        ["--my-ci", f"http://{host}:8787", "--no-open"],
        env={**ENV, "MERGECRAFT_MY_CI_TOKEN": TOKEN},
    )
    assert result.exit_code == 0, result.stderr
    assert captured["state"].my_ci.origin.startswith("http://")


@pytest.mark.parametrize(
    "address",
    [
        "http://my-ci.example",
        "ftp://my-ci.example",
        "https://user:pw@my-ci.example",
        "https://my-ci.example/?x=1",
        "https://my-ci.example/#fragment",
        "https://my-ci.example/sub",
    ],
)
def test_every_other_address_is_refused_with_exit_2(
    monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    result, _captured = _invoke(monkeypatch, ["--my-ci", address, "--no-open"])
    assert result.exit_code == 2
    text = compact_cli_text(result.stderr)
    assert "https://" in text
    assert "loopback" in text.lower()


def test_the_refusal_does_not_echo_the_value(monkeypatch: pytest.MonkeyPatch) -> None:
    result, _captured = _invoke(monkeypatch, ["--my-ci", "https://user:pw@host/path-echo-me"])
    assert result.exit_code == 2
    assert "pw" not in result.stderr
    assert "path-echo-me" not in result.stderr


def test_token_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    result, captured = _invoke(
        monkeypatch,
        ["--my-ci", "https://my-ci.example", "--no-open"],
        env={**ENV, "MERGECRAFT_MY_CI_TOKEN": TOKEN},
    )
    assert result.exit_code == 0, result.stderr
    assert captured["state"].my_ci is not None


def test_token_is_prompted_without_echo_on_a_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mergecraft.cli import friend_cmd

    prompts: list[str] = []

    def fake_getpass(prompt: str = "") -> str:
        prompts.append(prompt)
        return TOKEN

    monkeypatch.setattr(friend_cmd.getpass, "getpass", fake_getpass)
    monkeypatch.setattr(
        friend_cmd, "sys", SimpleNamespace(stdin=SimpleNamespace(isatty=lambda: True))
    )
    result, captured = _invoke(monkeypatch, ["--my-ci", "https://my-ci.example", "--no-open"])
    assert result.exit_code == 0, result.stderr
    assert prompts == ["my-ci agent token: "]
    assert captured["state"].my_ci is not None


def test_no_token_and_no_terminal_exits_2_naming_the_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mergecraft.cli import friend_cmd

    monkeypatch.setattr(
        friend_cmd, "sys", SimpleNamespace(stdin=SimpleNamespace(isatty=lambda: False))
    )
    result, _captured = _invoke(monkeypatch, ["--my-ci", "https://my-ci.example", "--no-open"])
    assert result.exit_code == 2
    assert "MERGECRAFT_MY_CI_TOKEN" in compact_cli_text(result.stderr)


@pytest.mark.parametrize("value", ["", "   "])
def test_empty_token_exits_2(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    from mergecraft.cli import friend_cmd

    monkeypatch.setattr(
        friend_cmd, "sys", SimpleNamespace(stdin=SimpleNamespace(isatty=lambda: False))
    )
    result, _captured = _invoke(
        monkeypatch,
        ["--my-ci", "https://my-ci.example", "--no-open"],
        env={**ENV, "MERGECRAFT_MY_CI_TOKEN": value},
    )
    assert result.exit_code == 2
    assert "MERGECRAFT_MY_CI_TOKEN" in compact_cli_text(result.stderr)


def test_token_is_removed_from_the_environment_before_serving(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, captured = _invoke(
        monkeypatch,
        ["--my-ci", "https://my-ci.example", "--no-open"],
        env={**ENV, "MERGECRAFT_MY_CI_TOKEN": TOKEN},
    )
    assert result.exit_code == 0, result.stderr
    assert captured["token_in_env"] is False


def test_token_is_in_no_printed_line_and_not_in_the_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, _captured = _invoke(
        monkeypatch,
        ["--my-ci", "https://my-ci.example"],
        env={**ENV, "MERGECRAFT_MY_CI_TOKEN": TOKEN},
    )
    assert result.exit_code == 0, result.stderr
    assert TOKEN not in result.stdout
    assert TOKEN not in result.stderr
    line = next(line for line in result.stderr.splitlines() if ADDRESS.search(line))
    assert line.startswith("mergecraft friend listening on http://127.0.0.1:")


def test_binds_loopback_with_my_ci(monkeypatch: pytest.MonkeyPatch) -> None:
    result, captured = _invoke(
        monkeypatch,
        ["--my-ci", "https://my-ci.example", "--no-open"],
        env={**ENV, "MERGECRAFT_MY_CI_TOKEN": TOKEN},
    )
    assert result.exit_code == 0, result.stderr
    config = captured["config"]
    assert config.host == "127.0.0.1"
    assert config.access_log is False


def test_my_ci_with_hosted_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    result = CliRunner().invoke(
        app,
        [
            "friend",
            "--hosted",
            "--my-ci",
            "https://my-ci.example",
            "--socket",
            str(tmp_path / "friend.sock"),
            "--token-file",
            str(tmp_path / "token"),
            "--frame-ancestor",
            "http://localhost:8787",
        ],
        env=ENV,
    )
    assert result.exit_code == 2
    text = compact_cli_text(result.stderr)
    assert "--my-ci" in text
    assert "--hosted" in text
