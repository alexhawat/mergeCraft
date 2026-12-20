"""Terminal help is free of RST markup, planning ids and foreign product names (#1344).

The snapshot renders ``--help`` for every group and command in the tree, so a
help string added later is covered too.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

import re

import typer
from typer import _click
from typer.core import TyperGroup
from typer.testing import CliRunner

from mergecraft.cli.app import app

_ENV = {"NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "200"}

# Planning ids: decision / wave / ticket references such as D14, W8.4, EV-D11,
# TS1, RC6, B3, CF #473 or a bare issue number.
_PLANNING_ID = re.compile(
    r"\b(?:D\d{1,2}[a-z]?|W\d+(?:\.\d+)*|EV-?D?\d+|TS\d+|RC\d+|B\d+|CF)\b|#\d{2,}"
)


def _paths() -> list[tuple[str, ...]]:
    def walk(command: _click.Command, path: tuple[str, ...]) -> list[tuple[str, ...]]:
        if not isinstance(command, TyperGroup):
            return [path]
        found = [path]
        names = command.list_commands(_click.Context(command))
        assert names
        for name in names:
            sub = command.get_command(_click.Context(command), name)
            assert sub is not None
            found.extend(walk(sub, (*path, name)))
        return found

    return walk(typer.main.get_command(app), ())


_PATHS = _paths()


def test_help_has_no_rst_planning_ids_or_foreign_names() -> None:
    """Every ``--help`` page reads as user documentation.

    One test over the whole tree (not one id per command) so the suite's
    committed duration map keeps covering the collected ids.
    """
    problems: list[str] = []
    for path in _PATHS:
        name = " ".join(("mergecraft", *path))
        result = CliRunner().invoke(app, [*path, "--help"], env=_ENV)
        if result.exit_code != 0:
            problems.append(f"{name}: exit {result.exit_code}")
            continue
        text = result.stdout
        if "``" in text:
            problems.append(f"{name}: RST double backticks")
        if ids := _PLANNING_ID.findall(text):
            problems.append(f"{name}: planning ids {ids}")
        if "sevn" in text.lower():
            problems.append(f"{name}: foreign product name")

    assert len(_PATHS) > 100
    assert problems == []


def test_unknown_command_suggests_once() -> None:
    """A mistyped command prints one suggestion, not the same one twice."""
    result = CliRunner().invoke(app, ["helth"], env=_ENV)

    assert result.exit_code == 2
    assert result.output.count("Did you mean") == 1


def test_legacy_credential_can_read_stdin_without_echoing_it(tmp_path: Path) -> None:
    base = ["provider", "auth", "no-such-provider", "--cwd", str(tmp_path), "--api-key"]
    runner = CliRunner()
    secret = "example-local-credential"
    piped = runner.invoke(app, [*base, "-"], input=secret + "\n")
    assert "unknown provider" in piped.output
    assert "deprecated" not in piped.output
    assert secret not in piped.output
    legacy = runner.invoke(app, [*base, secret])
    assert legacy.exit_code == 2
    assert "Pipe the credential" in legacy.stderr
    assert "unknown provider" not in legacy.output
    assert secret not in legacy.output
    empty = runner.invoke(app, [*base, "-"], input="\n")
    assert "Standard input contained no credential" in empty.stderr


def test_local_repo_aliases_select_the_same_credential_directory(tmp_path: Path) -> None:
    from mergecraft.cli.startup_env import startup_local_target

    for option in ("--repo", "-r", "--cwd"):
        assert startup_local_target(app, ["memory", "list", option, str(tmp_path)]) == tmp_path
    for option in ("--repo-root", "--cwd"):
        assert (
            startup_local_target(app, ["evidence", "show", "sample", option, str(tmp_path)])
            == tmp_path
        )
