"""Docs surfaces read the root command catalog.

``docs/cli.md`` (generated), ``README.md`` and ``llms.txt`` must agree with
``command_catalog.COMMAND_TIERS``: core commands in the main table and the
landing text, experimental commands in their own table and sentence, internal
commands nowhere. The audit-log and telemetry wording of the enterprise
surface is pinned here too.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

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
# The name may be on the next line, also inside a blockquote.
_MENTION = re.compile(r"mergecraft(?:[ \t]+|[ \t]*\n[ \t>]*)([a-z][a-z0-9-]*)")


def _tiers() -> Mapping[str, str]:
    """Return the catalog's tier map."""
    from mergecraft.cli.command_catalog import COMMAND_TIERS

    return COMMAND_TIERS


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


def test_telemetry_opt_out_documented_as_off() -> None:
    """``opt-out`` is documented as the same behaviour as ``off``."""
    line = _line_with(TRACING, "opt-out", "off")
    assert any(word in line for word in ("same", "alias", "spelling"))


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


def _experimental_mention_files() -> list[Path]:
    """Return tracked product docs, skills and integrations that mention the CLI.

    Process documents under ``docs/test-plans/``, the historical changelog
    archive and the former ``docs/dev/``/``docs/plans/`` working trees are
    historical records, not product documentation, and are excluded here.
    """
    files = sorted(
        path
        for folder in ("skills", "integrations", "commands")
        for path in (REPO_ROOT / folder).rglob("*.md")
        if path.is_file() and "node_modules" not in path.parts
    )
    files.extend(
        sorted(
            path
            for path in (REPO_ROOT / "docs").rglob("*.md")
            if path.is_file()
            and not path.relative_to(REPO_ROOT)
            .as_posix()
            .startswith(("docs/dev/", "docs/plans/", "docs/test-plans/"))
            and path.relative_to(REPO_ROOT).as_posix() != "docs/changelog-archive.md"
        )
    )
    files.extend([README, LLMS, REPO_ROOT / "AGENTS-mergecraft.md"])
    return files


def _d8_sentences(text: str) -> list[str]:
    """Split prose into sentences while keeping each markdown table row separate."""
    segments: list[str] = []
    for block in re.split(r"\n\s*\n", text):
        lines = block.splitlines()
        if any(line.lstrip().startswith("|") for line in lines):
            segments.extend(line for line in lines if line.strip())
        else:
            segments.extend(_sentences(block))
    return segments


def test_experimental_command_mentions_are_labelled_experimental() -> None:
    """Every mention of a kept experimental command says so in the same sentence."""
    experimental = {name for name, tier in _tiers().items() if tier == "experimental"}
    problems: list[str] = []
    for path in _experimental_mention_files():
        text = _read(path)
        for sentence in _d8_sentences(text):
            for name in _MENTION.findall(sentence):
                if name in experimental and "experimental" not in sentence.lower():
                    problems.append(
                        f"{path.relative_to(REPO_ROOT).as_posix()} names experimental "
                        f"command {name!r} without the label: {sentence.strip()!r}"
                    )
    assert not problems, problems


def test_opt_out_and_off_disable_export() -> None:
    """``opt-out`` and ``off`` both disable telemetry export."""
    from mergecraft.enterprise.telemetry import (
        is_telemetry_export_enabled,
        resolve_telemetry_mode,
    )

    for value in ("opt-out", "off"):
        mode = resolve_telemetry_mode(explicit=value)
        assert is_telemetry_export_enabled(mode) is False, value
