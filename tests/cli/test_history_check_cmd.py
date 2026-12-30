"""``mergecraft history check`` at the command line."""

from __future__ import annotations

import json
from contextlib import closing
from typing import TYPE_CHECKING, Any

import pytest
from tests.support.cli_text import compact_cli_text
from typer.testing import CliRunner

from mergecraft.cli.app import app
from mergecraft.cli.exits import CLI_INFRA_EXIT_CODE, CLI_USAGE_EXIT_CODE
from mergecraft.history.index import create_index, save_index

if TYPE_CHECKING:
    from pathlib import Path

    from typer.testing import Result

pytestmark = pytest.mark.xfail(
    strict=True, raises=AssertionError, reason="green after W2: no check command yet"
)


def _invoke(*args: str) -> Result:
    return CliRunner().invoke(
        app, ["history", "check", *args], env={"NO_COLOR": "1", "COLUMNS": "200"}
    )


def _index(path: Path, repository: str = "acme/demo") -> Path:
    with closing(create_index(repository)) as connection:
        save_index(connection, path)
    return path


def _json(result: Result) -> dict[str, Any]:
    assert result.exit_code == 0, result.output
    payload: dict[str, Any] = json.loads(result.stdout)
    return {key: payload[key] for key in ("status", "reason", "index")}


def test_check_exit_codes_and_json(tmp_path: Path) -> None:
    """Exit code 0 means the path is safe to read: a usable index, or nothing."""
    index = _index(tmp_path / "index.sqlite3")
    args = ("--index", str(index), "--json")
    assert _json(_invoke("--repo", "acme/demo", *args)) == {
        "status": "valid",
        "reason": None,
        "index": str(index),
    }
    assert index.is_file()
    assert _json(_invoke("--repo", "other/repo", *args)) == {
        "status": "rejected",
        "reason": "other_repository",
        "index": str(index),
    }
    assert not index.exists()


def test_check_missing_file_is_not_an_error_state(tmp_path: Path) -> None:
    index = tmp_path / "none" / "index.sqlite3"
    payload = _json(_invoke("--repo", "acme/demo", "--index", str(index), "--json"))
    assert (payload["status"], payload["reason"]) == ("absent", None)
    assert not index.parent.exists()


def test_check_prints_one_line(tmp_path: Path) -> None:
    index = _index(tmp_path / "index.sqlite3")
    valid = _invoke("--repo", "acme/demo", "--index", str(index))
    assert valid.exit_code == 0, valid.output
    assert len(valid.stdout.splitlines()) == 1
    assert "can be used" in valid.stdout
    rejected = _invoke("--repo", "other/repo", "--index", str(index))
    assert rejected.exit_code == 0, rejected.output
    assert len(rejected.stdout.splitlines()) == 1
    assert "removed" in rejected.stdout


def test_check_does_not_repeat_text_from_the_file(tmp_path: Path) -> None:
    index = _index(tmp_path / "index.sqlite3", "planted/::error::name")
    for flag in ((), ("--json",)):
        _index(index, "planted/::error::name")
        result = _invoke("--repo", "acme/demo", "--index", str(index), *flag)
        assert result.exit_code == 0, result.output
        assert "planted" not in result.output


def test_check_uses_the_running_repository_and_default_location(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "acme/demo")
    monkeypatch.setenv("MERGECRAFT_HISTORY_DIR", str(tmp_path))
    index = _index(tmp_path / "index.sqlite3")
    payload = _json(_invoke("--json"))
    assert (payload["status"], payload["index"]) == ("valid", str(index))


def test_check_without_a_repository_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    index = _index(tmp_path / "index.sqlite3")
    result = _invoke("--index", str(index))
    assert result.exit_code == CLI_USAGE_EXIT_CODE, result.output
    assert "GITHUB_REPOSITORY" in compact_cli_text(result.output)
    assert index.is_file()


def test_file_that_cannot_be_removed_is_an_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    index = tmp_path / "index.sqlite3"
    index.write_bytes(b"not a database")

    def _refuse(*_args: object, **_kwargs: object) -> None:
        msg = "synthetic refusal"
        raise PermissionError(msg)

    monkeypatch.setattr("pathlib.Path.unlink", _refuse)
    result = _invoke("--repo", "acme/demo", "--index", str(index))
    assert result.exit_code == CLI_INFRA_EXIT_CODE, result.output
    assert "could not be removed" in compact_cli_text(result.output)
