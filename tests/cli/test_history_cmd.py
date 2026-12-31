"""``mergecraft history sync`` at the command line."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import httpx
import pytest
from tests.history.support import FakeHistoryScm, demo_repository
from tests.support.cli_text import compact_cli_text
from typer.testing import CliRunner

from mergecraft.cli.app import app
from mergecraft.cli.command_catalog import COMMAND_TIERS
from mergecraft.cli.exits import (
    CLI_CONFIGURATION_EXIT_CODE,
    CLI_INFRA_EXIT_CODE,
    CLI_USAGE_EXIT_CODE,
)

if TYPE_CHECKING:
    from pathlib import Path

    from typer.testing import Result


_SYNC = ["history", "sync", "--repo", "acme/demo"]


@pytest.fixture
def scm(monkeypatch: pytest.MonkeyPatch) -> FakeHistoryScm:
    """Serve the demo repository to the command instead of GitHub."""
    fake = demo_repository()
    monkeypatch.delenv("MERGECRAFT_REVIEWER_BOT_LOGIN", raising=False)
    monkeypatch.setattr("mergecraft.findings.ledger_io._publisher_login_from_config", "")
    monkeypatch.setattr("mergecraft.cli.history_cmd._scm", lambda: fake)
    return fake


def _invoke(*args: str) -> Result:
    return CliRunner().invoke(app, [*_SYNC, *args], env={"NO_COLOR": "1", "COLUMNS": "200"})


def test_history_group_is_experimental() -> None:
    assert COMMAND_TIERS.get("history") == "experimental"
    result = CliRunner().invoke(app, ["history", "--help"], env={"NO_COLOR": "1"})
    assert result.exit_code == 0, result.output
    text = compact_cli_text(result.output)
    assert "Experimental: " in text
    assert "sync" in text


@pytest.mark.usefixtures("scm")
def test_sync_prints_json_summary(tmp_path: Path) -> None:
    index = tmp_path / "index.sqlite3"
    result = _invoke("--index", str(index), "--json")
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["repository"] == "acme/demo"
    assert payload["index"] == str(index)
    assert (payload["synced"], payload["pull_requests"], payload["findings"]) == (3, 3, 3)
    assert payload["watermark"] == "2026-01-05T10:00:00Z"
    assert (payload["incomplete"], payload["remaining"]) == ([], 0)
    assert len(payload["content_hash"]) == 64
    assert index.is_file()


def test_sync_text_names_what_is_left(scm: FakeHistoryScm, tmp_path: Path) -> None:
    scm.pulls[8].threads_total = 500
    result = _invoke("--index", str(tmp_path / "index.sqlite3"), "--max-prs", "2")
    assert result.exit_code == 0, result.output
    text = compact_cli_text(result.stdout)
    assert "Read 2 pull request(s)" in text
    assert "1 remaining" in text
    assert "#8" in text


def test_sync_without_token_exits_with_configuration_code(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in ("INPUT_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    index = tmp_path / "index.sqlite3"
    result = _invoke("--index", str(index))
    assert result.exit_code == CLI_CONFIGURATION_EXIT_CODE, result.output
    assert "token" in result.output
    assert not index.exists()


@pytest.mark.usefixtures("scm")
def test_default_index_is_under_the_history_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("MERGECRAFT_HISTORY_DIR", str(tmp_path / "kept"))
    result = _invoke("--json")
    assert result.exit_code == 0, result.output
    assert (tmp_path / "kept" / "index.sqlite3").is_file()


@pytest.mark.usefixtures("scm")
@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--full", "--pr", "7"], "--full"),
        (["--full", "--since", "2026-01-01"], "--full"),
        (["--since", "yesterday"], "--since"),
        (["--max-prs", "0"], "--max-prs"),
        (["--packets", "no/such/dir"], "--packets"),
    ],
)
def test_bad_options_are_usage_errors(tmp_path: Path, args: list[str], message: str) -> None:
    index = tmp_path / "index.sqlite3"
    result = _invoke("--index", str(index), *args)
    assert result.exit_code == CLI_USAGE_EXIT_CODE, result.output
    assert message in compact_cli_text(result.output)
    assert not index.exists()


@pytest.mark.usefixtures("scm")
def test_full_rebuild_over_the_bound_says_how_to_go_on(tmp_path: Path) -> None:
    index = tmp_path / "index.sqlite3"
    assert _invoke("--index", str(index)).exit_code == 0
    result = _invoke("--index", str(index), "--full", "--max-prs", "2")
    assert result.exit_code == CLI_CONFIGURATION_EXIT_CODE, result.output
    assert "--max-prs 3" in compact_cli_text(result.output)


@pytest.mark.usefixtures("scm")
def test_index_of_another_repository_is_a_configuration_error(tmp_path: Path) -> None:
    index = tmp_path / "index.sqlite3"
    assert _invoke("--index", str(index)).exit_code == 0
    result = CliRunner().invoke(
        app, ["history", "sync", "--repo", "other/repo", "--index", str(index)]
    )
    assert result.exit_code == CLI_CONFIGURATION_EXIT_CODE, result.output
    assert "acme/demo" in compact_cli_text(result.output)


def test_github_failure_is_an_infrastructure_error(
    scm: FakeHistoryScm, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def _refuse(*_args: object, **_kwargs: object) -> object:
        msg = "synthetic outage"
        raise httpx.ConnectError(msg)

    monkeypatch.setattr(scm, "get_pull", _refuse)
    result = _invoke("--index", str(tmp_path / "index.sqlite3"))
    assert result.exit_code == CLI_INFRA_EXIT_CODE, result.output
    assert "run it again" in compact_cli_text(result.output)


@pytest.mark.usefixtures("scm")
def test_unwritable_location_is_reported_without_a_traceback(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("", encoding="utf-8")
    result = _invoke("--index", str(blocker / "index.sqlite3"))
    assert result.exit_code == CLI_INFRA_EXIT_CODE, result.output
    assert "could not be written" in compact_cli_text(result.output)


def test_missing_publisher_identity_is_explained(
    scm: FakeHistoryScm, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("MERGECRAFT_REVIEWER_BOT_LOGIN", "someone-else[bot]")
    result = _invoke("--index", str(tmp_path / "index.sqlite3"))
    assert result.exit_code == 0, result.output
    assert "MERGECRAFT_REVIEWER_BOT_LOGIN" in compact_cli_text(result.stdout)
    assert len(scm.pulls) == 3
