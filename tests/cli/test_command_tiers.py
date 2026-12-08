"""Root command tiers: default help, ``--help-all`` and completion.

The root command catalog decides which commands a newcomer sees. These tests
pin the classification and every surface that reads it: the default help, the
opt-in ``--help-all`` panel, and shell completion. A hidden command keeps its
name, flags and exit codes; only its advertisement changes.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from tests.support.cli_text import compact_cli_text
from typer import _click
from typer.core import TyperGroup
from typer.testing import CliRunner, Result

from mergecraft.cli.app import app

CORE = ("init", "auth", "provider", "doctor", "review", "workflow")

INTERNAL = ("diff-review", "eval", "gha", "version")

EXPERIMENTAL = (
    "agent",
    "agent-local",
    "agents",
    "analyzers",
    "ask",
    "audit",
    "cache",
    "capabilities",
    "config",
    "context",
    "describe",
    "evidence",
    "explain",
    "findings",
    "friend",
    "health",
    "jev",
    "learnings",
    "lens",
    "mcp",
    "memory",
    "model",
    "models",
    "opencode",
    "plan",
    "policy",
    "profile",
    "replay",
    "report",
    "requirements",
    "run",
    "support-bundle",
    "tracing",
    "traces",
    "trust",
    "update",
    "verify-behavior",
    "watch",
    "xrepo",
)

ALL_COMMANDS = CORE + INTERNAL + EXPERIMENTAL

ENV = {"NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "200"}


def _tiers() -> dict[str, str]:
    """Return the catalog's tier map, imported in the test body (W2 adds it)."""
    from mergecraft.cli import command_catalog

    tiers = getattr(command_catalog, "COMMAND_TIERS", None)
    assert isinstance(tiers, dict), "command_catalog.COMMAND_TIERS is missing"
    return tiers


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


def _description(output: str) -> str:
    """Return the first description line that follows the usage line."""
    lines = output.splitlines()
    for index, line in enumerate(lines):
        if "Usage:" not in line:
            continue
        for candidate in lines[index + 1 :]:
            text = candidate.strip()
            if text:
                return text
        return ""
    return ""


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_every_root_command_has_one_tier() -> None:
    """Every root command has exactly one class, and the core six are W0.4's."""
    from mergecraft.cli.command_catalog import COMMANDS

    tiers = _tiers()
    assert set(tiers) == set(COMMANDS) | {"version"}
    assert set(tiers.values()) <= {"core", "experimental", "internal"}
    assert {name for name, tier in tiers.items() if tier == "core"} == set(CORE)


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_default_help_lists_only_core() -> None:
    """Default ``--help`` advertises the six core commands and points at more."""
    result = _invoke(["--help"])
    assert result.exit_code == 0, result.output
    assert set(_panel_names(result.output, "Commands")) == set(CORE)
    assert "Experimental commands: mergecraft --help-all" in compact_cli_text(result.output)


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_help_all_lists_experimental_panel() -> None:
    """``--help-all`` shows every experimental command and no internal one."""
    result = _invoke(["--help-all"])
    assert result.exit_code == 0, result.output
    experimental = set(_panel_names(result.output, "Experimental"))
    assert experimental == set(EXPERIMENTAL)
    advertised = set(_panel_names(result.output, "Commands")) | experimental
    assert set(CORE) <= advertised
    assert advertised.isdisjoint(INTERNAL)


@pytest.mark.xfail(reason="green after W2", strict=True)
@pytest.mark.parametrize("name", EXPERIMENTAL, ids=EXPERIMENTAL)
def test_hidden_experimental_command_still_runs(name: str) -> None:
    """A hidden experimental command keeps ``--help`` and says so first."""
    result = _invoke([name, "--help"])
    assert result.exit_code == 0, result.output
    assert _description(result.output).startswith("Experimental")


@pytest.mark.parametrize("name", INTERNAL, ids=INTERNAL)
def test_internal_command_still_runs(name: str) -> None:
    """An internal command keeps its own help."""
    result = _invoke([name, "--help"])
    assert result.exit_code == 0, result.output
    assert _description(result.output)


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_completion_offers_experimental_but_not_internal() -> None:
    """Completion offers core and experimental names; internal names stay out."""
    from typer.main import get_command

    root = get_command(app)
    assert isinstance(root, TyperGroup)
    with _click.Context(root) as ctx:
        names = {item.value for item in root.shell_complete(ctx, "")}
    assert {"friend", "mcp", "audit"} <= names
    assert names.isdisjoint({"eval", "diff-review", "gha"})


def test_version_json_still_works() -> None:
    """The hidden ``version`` command keeps its JSON contract."""
    result = _invoke(["version", "--format", "json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["version"]


def test_gha_group_still_resolves() -> None:
    """The Action's runtime command still resolves and renders help."""
    result = _invoke(["gha", "--help"])
    assert result.exit_code == 0, result.output
    assert "Run the GitHub Action runtime flow." in compact_cli_text(result.output)


def test_review_dry_run_unchanged(tmp_path: Path) -> None:
    """``review --dry-run`` still exits 0 for a local patch."""
    patch = tmp_path / "change.diff"
    patch.write_text(
        "diff --git a/demo.py b/demo.py\n--- a/demo.py\n+++ b/demo.py\n@@ -0,0 +1 @@\n+print(1)\n",
        encoding="utf-8",
    )
    result = _invoke(["review", "--diff", str(patch), "--cwd", str(tmp_path), "--dry-run"])
    assert result.exit_code == 0, result.output


@pytest.mark.parametrize("name", ["audit", "support-bundle"], ids=["audit", "support-bundle"])
@pytest.mark.xfail(reason="green after W4", strict=True)
def test_audit_and_support_bundle_help_say_cli_only(name: str) -> None:
    """The audit log and support bundle are documented as CLI-only experiments."""
    result = _invoke([name, "--help"])
    assert result.exit_code == 0, result.output
    assert "Experimental, CLI-only" in compact_cli_text(result.output)
