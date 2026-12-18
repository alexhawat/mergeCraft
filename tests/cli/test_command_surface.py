"""The root command surface is the operator's cut list.

The supported surface is the 21 commands the operator chose on 2026-12-18:
six core, three internal and twelve experimental commands. Every removed
command is unknown to the CLI and exits 2, and ``--help-all`` advertises only
commands that remain.
"""

from __future__ import annotations

from collections.abc import Mapping

import pytest
from tests.support.cli_text import compact_cli_text
from typer.testing import CliRunner, Result

from mergecraft.cli.app import app

KEPT_TIERS: dict[str, str] = {
    "auth": "core",
    "doctor": "core",
    "init": "core",
    "provider": "core",
    "review": "core",
    "workflow": "core",
    "gha": "internal",
    "version": "internal",
    "eval": "internal",
    "findings": "experimental",
    "friend": "experimental",
    "mcp": "experimental",
    "agents": "experimental",
    "models": "experimental",
    "tracing": "experimental",
    "model": "experimental",
    "agent": "experimental",
    "agent-local": "experimental",
    "config": "experimental",
    "update": "experimental",
    "opencode": "experimental",
}

REMOVED = (
    "analyzers",
    "ask",
    "audit",
    "cache",
    "capabilities",
    "context",
    "describe",
    "diff-review",
    "evidence",
    "explain",
    "health",
    "jev",
    "learnings",
    "lens",
    "memory",
    "plan",
    "policy",
    "profile",
    "replay",
    "report",
    "requirements",
    "run",
    "support-bundle",
    "traces",
    "trust",
    "verify-behavior",
    "watch",
    "xrepo",
)

ENV = {"NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "200"}


def _tiers() -> Mapping[str, str]:
    """Return the catalog's tier map."""
    from mergecraft.cli.command_catalog import COMMAND_TIERS

    return COMMAND_TIERS


def _invoke(args: list[str]) -> Result:
    return CliRunner().invoke(app, args, env=ENV)


def _panel_names(output: str, title: str) -> list[str]:
    """Return the first-cell names of one Rich panel in command help."""
    names: list[str] = []
    in_panel = False
    for line in output.splitlines():
        stripped = line.strip()
        if not in_panel:
            if stripped.startswith("\u256d") and f" {title} " in stripped:
                in_panel = True
            continue
        if stripped.startswith("\u2570"):
            break
        if not stripped.startswith("\u2502"):
            continue
        cells = stripped.split("\u2502")
        cell = cells[1].strip() if len(cells) > 1 else ""
        if cell:
            names.append(cell.split()[0])
    return names


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_command_tiers_equal_the_operator_cut_list() -> None:
    """The catalog holds exactly the kept commands with the decided tiers."""
    assert dict(_tiers()) == KEPT_TIERS


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_help_all_lists_only_kept_commands() -> None:
    """``--help-all`` advertises the kept core and experimental commands only."""
    result = _invoke(["--help-all"])
    assert result.exit_code == 0, result.output
    advertised = set(_panel_names(result.output, "Commands")) | set(
        _panel_names(result.output, "Experimental")
    )
    expected = {name for name, tier in KEPT_TIERS.items() if tier != "internal"}
    assert advertised == expected
    assert advertised.isdisjoint(REMOVED)


@pytest.mark.parametrize("name", REMOVED, ids=REMOVED)
@pytest.mark.xfail(reason="green after W4", strict=True)
def test_removed_command_is_unknown_and_exits_two(name: str) -> None:
    """A removed root command is not a command: exit 2 with Click's error."""
    result = _invoke([name, "--help"])
    assert result.exit_code == 2, (name, result.exit_code, result.output)
    assert f"No such command '{name}'" in compact_cli_text(result.output)
