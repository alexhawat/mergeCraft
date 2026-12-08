"""Docs surfaces read the root command catalog.

``docs/cli.md`` (generated), ``README.md`` and ``llms.txt`` must agree with
``command_catalog.COMMAND_TIERS``: core commands in the main table and the
landing text, experimental commands in their own table and sentence, internal
commands nowhere. The audit-log and telemetry wording of the enterprise
surface is pinned here too.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from tests.ci.workflow_support import REPO_ROOT

CLI_DOC = REPO_ROOT / "docs" / "cli.md"
README = REPO_ROOT / "README.md"
LLMS = REPO_ROOT / "llms.txt"
TRACING = REPO_ROOT / "docs" / "TRACING.md"
TROUBLESHOOTING = REPO_ROOT / "docs" / "troubleshooting.md"
ARCHITECTURE = REPO_ROOT / "docs" / "architecture.md"

_BEGIN = "<!-- BEGIN:cli-commands -->"
_END = "<!-- END:cli-commands -->"
_EXPERIMENTAL_HEADING = re.compile(r"^#{2,4}\s+Experimental commands\s*$", re.MULTILINE)
_ROW = re.compile(r"^\|\s*`(mergecraft [^`]+)`\s*\|\s*(.*?)\s*\|\s*$", re.MULTILINE)
_MENTION = re.compile(r"mergecraft ([a-z][a-z0-9-]*)")


def _tiers() -> dict[str, str]:
    """Return the catalog's tier map, imported in the test body (W2 adds it)."""
    from mergecraft.cli import command_catalog

    tiers = getattr(command_catalog, "COMMAND_TIERS", None)
    assert isinstance(tiers, dict), "command_catalog.COMMAND_TIERS is missing"
    return tiers


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _command_path(invocation: str) -> tuple[str, ...]:
    """Return the command path tokens of one generated table row."""
    tokens = invocation.split()[1:]
    path: list[str] = []
    for token in tokens:
        if token.startswith(("<", "-")):
            break
        path.append(token)
    return tuple(path)


def _rows(block: str) -> list[tuple[tuple[str, ...], str]]:
    return [(_command_path(match.group(1)), match.group(2)) for match in _ROW.finditer(block)]


def _cli_block() -> str:
    text = _read(CLI_DOC)
    assert _BEGIN in text, "docs/cli.md lost its cli-commands begin sentinel"
    assert _END in text, "docs/cli.md lost its cli-commands end sentinel"
    return text.split(_BEGIN, 1)[1].split(_END, 1)[0]


def _split_tables(block: str) -> tuple[str, str]:
    match = _EXPERIMENTAL_HEADING.search(block)
    assert match, "docs/cli.md has no 'Experimental commands' table"
    return block[: match.start()], block[match.end() :]


def _live_leaves(root_name: str) -> set[tuple[str, ...]]:
    """Return the non-hidden leaf paths below one root command, as the generator walks."""
    from typer import _click
    from typer.core import TyperGroup
    from typer.main import get_command

    from mergecraft.cli.app import app

    root = get_command(app)
    assert isinstance(root, TyperGroup)
    leaves: set[tuple[str, ...]] = set()

    def walk(group: Any, path: tuple[str, ...]) -> None:
        context = _click.Context(group)
        for name in group.list_commands(context):
            command = group.get_command(context, name)
            if command is None or command.hidden:
                continue
            if isinstance(command, TyperGroup):
                walk(command, (*path, name))
            elif path:
                leaves.add((*path, name))

    with _click.Context(root) as ctx:
        command = root.get_command(ctx, root_name)
    if not isinstance(command, TyperGroup):
        return {(root_name,)}
    walk(command, (root_name,))
    return leaves


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_cli_reference_has_core_and_experimental_tables() -> None:
    """Core leaves and experimental leaves are in their own generated tables."""
    tiers = _tiers()
    core_part, experimental_part = _split_tables(_cli_block())
    core_rows = _rows(core_part)
    experimental_rows = _rows(experimental_part)

    assert core_rows, "the core commands table is empty"
    assert experimental_rows, "the experimental commands table is empty"

    core_misfiled = [path for path, _ in core_rows if tiers[path[0]] != "core"]
    experimental_misfiled = [
        path for path, _ in experimental_rows if tiers[path[0]] != "experimental"
    ]
    unprefixed = [
        path
        for path, description in experimental_rows
        if not description.startswith("Experimental.")
    ]
    assert not core_misfiled, f"rows in the core table: {core_misfiled}"
    assert not experimental_misfiled, f"rows in the experimental table: {experimental_misfiled}"
    assert not unprefixed, f"experimental rows without the prefix: {unprefixed}"

    documented_roots = {path[0] for path, _ in core_rows + experimental_rows}
    internal = {name for name, tier in tiers.items() if tier == "internal"}
    assert documented_roots.isdisjoint(internal)


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_cli_reference_keeps_every_leaf_of_the_live_cli() -> None:
    """No documented leaf disappears when the tables split by tier."""
    tiers = _tiers()
    block = _cli_block()
    documented = {path for path, _ in _rows(block)}
    problems: list[str] = []
    for root_name, tier in tiers.items():
        documented_for_root = {path for path in documented if path[0] == root_name}
        live = set() if tier == "internal" else _live_leaves(root_name)
        if documented_for_root != live:
            problems.append(
                f"{root_name}: missing {sorted(live - documented_for_root)}, "
                f"unexpected {sorted(documented_for_root - live)}"
            )
    assert not problems, problems


def _sentences(text: str) -> list[str]:
    """Split prose into sentences, treating a line break as a boundary."""
    pieces = re.split(r"(?<=[.!?])\s+|\n\s*\n", text)
    return [piece for piece in pieces if piece.strip()]


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_readme_and_llms_name_only_core_commands() -> None:
    """A non-core root command is named only in an experimental sentence."""
    tiers = _tiers()
    problems: list[str] = []
    for path in (README, LLMS):
        text = _read(path)
        for sentence in _sentences(text):
            for name in _MENTION.findall(sentence):
                if (
                    name in tiers
                    and tiers[name] != "core"
                    and "experimental" not in sentence.lower()
                ):
                    problems.append(
                        f"{path.name} names non-core command {name!r} outside an "
                        f"experimental sentence: {sentence.strip()!r}"
                    )
    assert not problems, problems


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_readme_points_to_help_all() -> None:
    """The README tells a reader how to see the experimental commands."""
    text = _read(README)
    assert "mergecraft --help-all" in text
    assert "docs/cli.md#experimental-commands" in text


def _line_with(path: Path, *needles: str) -> str:
    for line in _read(path).splitlines():
        lowered = line.lower()
        if all(needle in lowered for needle in needles):
            return lowered
    raise AssertionError(f"{path.name} has no line with {needles}")


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_telemetry_opt_out_documented_as_off() -> None:
    """``opt-out`` is documented as the same behaviour as ``off``."""
    line = _line_with(TRACING, "opt-out", "off")
    assert any(word in line for word in ("same", "alias", "spelling"))


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_audit_log_documented_as_local() -> None:
    """The docs say the Action does not keep the audit log."""
    candidates = [_read(TROUBLESHOOTING), _read(ARCHITECTURE)]
    for text in candidates:
        for line in text.lower().splitlines():
            if "audit log" not in line:
                continue
            if "action" in line and any(
                phrase in line for phrase in ("does not keep", "not kept", "never keeps")
            ):
                return
    raise AssertionError("no doc says the Action does not keep the audit log")


def test_opt_out_and_off_disable_export() -> None:
    """``opt-out`` and ``off`` both disable telemetry export."""
    from mergecraft.enterprise.telemetry import (
        is_telemetry_export_enabled,
        resolve_telemetry_mode,
    )

    for value in ("opt-out", "off"):
        mode = resolve_telemetry_mode(explicit=value)
        assert is_telemetry_export_enabled(mode) is False, value
