#!/usr/bin/env python3
"""Regenerate CLI and Action reference tables in dedicated docs pages.

Module: scripts.gen_reference_docs
Depends: argparse, difflib, inspect, re, sys, typing, pathlib, yaml,
    mergecraft.cli.app

Derives action-input/output tables from ``action.yml`` and the CLI command
table from the live Typer ``app`` object, splicing them into
``docs/action-reference.md`` and ``docs/cli.md`` between HTML sentinel
comments. The landing ``README.md`` keeps pointer links only (RD1).

Exports:
    main — regenerate (default) or ``--check`` the reference doc pages.
"""

from __future__ import annotations

import argparse
import difflib
import inspect
import re
import sys
import typing
from pathlib import Path
from typing import Any

import typer
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
ACTION_YML_PATH = REPO_ROOT / "action.yml"
README_PATH = REPO_ROOT / "README.md"
CLI_DOC_PATH = REPO_ROOT / "docs" / "cli.md"
ACTION_DOC_PATH = REPO_ROOT / "docs" / "action-reference.md"

_ACTION_INPUTS_BEGIN = "<!-- BEGIN:action-inputs -->"
_ACTION_INPUTS_END = "<!-- END:action-inputs -->"
_ACTION_OUTPUTS_BEGIN = "<!-- BEGIN:action-outputs -->"
_ACTION_OUTPUTS_END = "<!-- END:action-outputs -->"
_CLI_COMMANDS_BEGIN = "<!-- BEGIN:cli-commands -->"
_CLI_COMMANDS_END = "<!-- END:cli-commands -->"

CommandPath = tuple[str, ...]

# ---------------------------------------------------------------------------
# shared text helpers
# ---------------------------------------------------------------------------


def _first_paragraph(text: str) -> str:
    """Return the first blank-line-delimited paragraph of ``text``, collapsed to one line."""
    paragraph = text.strip().split("\n\n", 1)[0]
    return " ".join(paragraph.split())


_DOC_ROOT_PREFIX = re.compile(r"(?<![A-Za-z0-9_/])docs/(?=[A-Za-z0-9_./-]+\.md(?:[#)`|\s]|$))")


def _rewrite_doc_paths_for_docs_dir(text: str) -> str:
    """Rewrite repo-root ``docs/…`` paths when the page itself lives under ``docs/``."""
    return _DOC_ROOT_PREFIX.sub("", text)


def _md_cell(text: str) -> str:
    """Make ``text`` safe as one markdown table cell: single backticks, no bare pipes."""
    collapsed = _first_paragraph(text).replace("``", "`")
    sanitized = collapsed.replace("|", "\\|")
    return _rewrite_doc_paths_for_docs_dir(sanitized)


# ---------------------------------------------------------------------------
# action.yml -> action-inputs / action-outputs tables
# ---------------------------------------------------------------------------


def _load_action_yml() -> dict[str, Any]:
    data = yaml.safe_load(ACTION_YML_PATH.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        msg = f"{ACTION_YML_PATH}: did not parse as a mapping"
        raise TypeError(msg)
    return data


def _render_default_cell(spec: dict[str, Any]) -> str:
    """Render the literal ``action.yml`` ``default:`` value, not any behavioural default.

    ``_(unset)_`` means the input has no ``default:`` key at all (required prose
    default lives only in the description, if anywhere). ``_(empty)_`` means an
    explicit ``default: ""`` — distinct from having no default key.
    """
    if "default" not in spec:
        return "_(unset)_"
    default = str(spec["default"])
    if default == "":
        return "_(empty)_"
    return f"`{default}`"


def _render_action_inputs(inputs: dict[str, dict[str, Any]]) -> str:
    lines = [
        "The full input list:",
        "",
        "| Input | Default | Description |",
        "|-------|---------|-------------|",
    ]
    for name in sorted(inputs):
        spec = inputs[name] or {}
        default_cell = _render_default_cell(spec)
        description = _md_cell(str(spec.get("description", "")))
        lines.append(f"| `{name}` | {default_cell} | {description} |")
    lines.append("")
    return "\n".join(lines)


def _render_action_outputs(outputs: dict[str, dict[str, Any]]) -> str:
    lines = [
        "| Output | Description |",
        "|--------|-------------|",
    ]
    for name in sorted(outputs):
        spec = outputs[name] or {}
        description = _md_cell(str(spec.get("description", "")))
        lines.append(f"| `{name}` | {description} |")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# live Typer app -> CLI command table
# ---------------------------------------------------------------------------


def _root_tier(name: str) -> str | None:
    """Return the catalog tier of a root command, or ``None`` when unknown."""
    from mergecraft.cli.command_catalog import COMMAND_TIERS

    return COMMAND_TIERS.get(name)


def _walk_typer_commands(
    app: typer.Typer, prefix: CommandPath = ()
) -> list[tuple[CommandPath, Any]]:
    """Collect leaf callbacks through Click's lazy-command resolution API.

    At the root the catalog tier decides what is public: ``core`` and
    ``experimental`` commands are collected, ``internal`` ones are not, and
    only a subcommand's own ``hidden`` flag filters deeper levels.
    """
    from typer import _click
    from typer.core import TyperGroup
    from typer.main import get_group

    def walk(group: TyperGroup, path: CommandPath) -> list[tuple[CommandPath, Any]]:
        commands: list[tuple[CommandPath, Any]] = []
        context = _click.Context(group)
        for name in group.list_commands(context):
            command = group.get_command(context, name)
            if command is None:
                continue
            if not path and _root_tier(name) == "internal":
                continue
            if path and command.hidden:
                continue
            if isinstance(command, TyperGroup):
                commands.extend(walk(command, (*path, name)))
            else:
                commands.append(((*path, name), inspect.unwrap(command.callback)))
        return commands

    return walk(get_group(app), prefix)


def _typer_info(param: inspect.Parameter, hint: Any) -> Any:
    """Return the ``ArgumentInfo``/``OptionInfo`` behind a Typer parameter.

    Handles both the legacy ``name: T = typer.Option(...)`` style (the info
    object *is* the parameter default) and the modern
    ``name: Annotated[T, typer.Option(...)]`` style (the info object is
    embedded in the annotation's metadata instead — ``hint`` is the
    *resolved* annotation from ``typing.get_type_hints``, since
    ``from __future__ import annotations`` leaves ``param.annotation`` as an
    unresolved string in some, but not all, observed cases).
    """
    if isinstance(param.default, (typer.models.ArgumentInfo, typer.models.OptionInfo)):
        return param.default
    for arg in typing.get_args(hint):
        if isinstance(arg, (typer.models.ArgumentInfo, typer.models.OptionInfo)):
            return arg
    return None


def _is_required(param: inspect.Parameter, info: Any) -> bool:
    if param.default is inspect.Parameter.empty:
        return True
    return bool(
        isinstance(info, (typer.models.ArgumentInfo, typer.models.OptionInfo))
        and info.default is ...
    )


def _invocation_suffix(callback: Any) -> str:
    """Best-effort trailing placeholder tokens for a command's required params.

    Only ever appends a token pattern the README test's parser
    (``_parse_cli_invocation``) can strip back off cleanly: a run of required
    positional ``<placeholder>`` tokens, or a single ``--flag PLACEHOLDER``
    when there is exactly one required option and no required positional
    argument. Commands with several required options (e.g. ``eval add``) are
    documented bare — the parser only strips *one* trailing flag+value pair,
    so chaining several would leave a bogus token stuck to the command path.
    """
    sig = inspect.signature(callback)
    try:
        hints = typing.get_type_hints(callback, include_extras=True)
    except Exception:  # pragma: no cover - defensive; every real command resolves cleanly
        hints = {}
    arg_placeholders: list[str] = []
    required_options: list[tuple[Any, inspect.Parameter, Any]] = []
    for name, param in sig.parameters.items():
        hint = hints.get(name, param.annotation)
        info = _typer_info(param, hint)
        if info is None or not _is_required(param, info):
            continue
        if isinstance(info, typer.models.ArgumentInfo):
            arg_placeholders.append(f"<{name.replace('_', '-')}>")
        else:
            required_options.append((info, param, hint))
    if arg_placeholders:
        return " " + " ".join(arg_placeholders)
    if len(required_options) == 1:
        info, param, hint = required_options[0]
        flag = info.param_decls[0] if info.param_decls else f"--{param.name.replace('_', '-')}"
        placeholder = "N" if "int" in str(hint) else param.name.upper()
        return f" {flag} {placeholder}"
    return ""


def _cli_row(path: CommandPath, callback: Any, *, description_prefix: str = "") -> str:
    invocation = "mergecraft " + " ".join(path) + _invocation_suffix(callback)
    summary = _md_cell(callback.__doc__ or "") if callback is not None else ""
    return f"| `{invocation}` | {description_prefix}{summary} |"


def _render_cli_table(
    commands: list[tuple[CommandPath, Any]], *, description_prefix: str = ""
) -> str:
    lines = ["| Command | Description |", "|---------|-------------|"]
    for path, callback in sorted(commands, key=lambda item: item[0]):
        lines.append(_cli_row(path, callback, description_prefix=description_prefix))
    lines.append("")
    return "\n".join(lines)


def _render_cli_section(commands: list[tuple[CommandPath, Any]]) -> str:
    """Render the core table, then the experimental table, from one catalog."""
    core = [item for item in commands if _root_tier(item[0][0]) == "core"]
    experimental = [item for item in commands if _root_tier(item[0][0]) == "experimental"]
    lines = [_render_cli_table(core), "### Experimental commands", ""]
    lines.append(_render_cli_table(experimental, description_prefix="Experimental. "))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# sentinel splicing
# ---------------------------------------------------------------------------


def _splice(text: str, begin: str, end: str, content: str, *, doc_path: Path) -> str:
    """Replace the text between a ``<!-- BEGIN:x -->`` / ``<!-- END:x -->`` pair.

    Every sentinel pair is mandatory: a removed pair must fail the generator
    loudly (``--check`` as well as default/write mode), not silently leave a
    now-unmanaged table in place.
    """
    pattern = re.compile(re.escape(begin) + r"\n.*?" + re.escape(end), re.DOTALL)
    if not pattern.search(text):
        msg = f"{doc_path}: sentinel pair not found: {begin} / {end}"
        raise SystemExit(msg)
    replacement = f"{begin}\n{content}{end}"
    return pattern.sub(lambda _match: replacement, text, count=1)


def _generate_reference_docs(
    action_data: dict[str, Any],
    action_doc_text: str,
    cli_doc_text: str,
    commands: list[tuple[CommandPath, Any]],
) -> tuple[str, str]:
    inputs = dict(action_data.get("inputs") or {})
    outputs = dict(action_data.get("outputs") or {})
    action_doc = _splice(
        action_doc_text,
        _ACTION_INPUTS_BEGIN,
        _ACTION_INPUTS_END,
        _render_action_inputs(inputs),
        doc_path=ACTION_DOC_PATH,
    )
    action_doc = _splice(
        action_doc,
        _ACTION_OUTPUTS_BEGIN,
        _ACTION_OUTPUTS_END,
        _render_action_outputs(outputs),
        doc_path=ACTION_DOC_PATH,
    )
    cli_doc = _splice(
        cli_doc_text,
        _CLI_COMMANDS_BEGIN,
        _CLI_COMMANDS_END,
        _render_cli_section(commands),
        doc_path=CLI_DOC_PATH,
    )
    return action_doc, cli_doc


def _display_path(path: Path) -> str:
    try:
        return str(path.relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def _emit_check_diff(path: Path, current: str, generated: str) -> None:
    diff = difflib.unified_diff(
        current.splitlines(keepends=True),
        generated.splitlines(keepends=True),
        fromfile=str(path),
        tofile=f"{path} (generated)",
    )
    sys.stdout.writelines(diff)


# ---------------------------------------------------------------------------
# CLI entrypoint
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    """Regenerate (default) or ``--check`` the action/CLI reference doc pages."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help=(
            "Exit non-zero (with a unified diff) when reference pages drift from "
            "action.yml / the live CLI."
        ),
    )
    args = parser.parse_args(argv)

    from mergecraft.cli.app import app as root_app

    action_data = _load_action_yml()
    commands = _walk_typer_commands(root_app)
    action_doc_text = ACTION_DOC_PATH.read_text(encoding="utf-8")
    cli_doc_text = CLI_DOC_PATH.read_text(encoding="utf-8")
    generated_action, generated_cli = _generate_reference_docs(
        action_data, action_doc_text, cli_doc_text, commands
    )

    if args.check:
        drifted = False
        if generated_action != action_doc_text:
            _emit_check_diff(ACTION_DOC_PATH, action_doc_text, generated_action)
            drifted = True
        if generated_cli != cli_doc_text:
            _emit_check_diff(CLI_DOC_PATH, cli_doc_text, generated_cli)
            drifted = True
        if drifted:
            print(
                "reference docs drifted from action.yml / the live CLI (run: make docs)",
                file=sys.stderr,
            )
            return 1
        print("reference docs match action.yml / the live CLI")
        return 0

    ACTION_DOC_PATH.write_text(generated_action, encoding="utf-8")
    CLI_DOC_PATH.write_text(generated_cli, encoding="utf-8")
    print(f"wrote {_display_path(ACTION_DOC_PATH)}")
    print(f"wrote {_display_path(CLI_DOC_PATH)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
