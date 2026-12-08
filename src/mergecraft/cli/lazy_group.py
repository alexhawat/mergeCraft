"""Resolve only the selected root command while keeping help import-free.

Exports:
    LazyRootGroup: Typer group with lazy root-command resolution.
"""

from __future__ import annotations

from importlib import import_module
from importlib.util import find_spec
from typing import TYPE_CHECKING, Any

import typer
from typer import _click
from typer.core import TyperCommand, TyperGroup
from typer.main import get_command, get_group

from mergecraft.cli.command_catalog import (
    COMMAND_TIERS,
    COMMANDS,
    experimental_help_prefix,
)
from mergecraft.cli.typer_group import MergecraftTyperGroup

if TYPE_CHECKING:
    from typer._click.shell_completion import CompletionItem


class LazyRootGroup(MergecraftTyperGroup):
    """Load command implementations on demand; advertise metadata for discovery."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._loaded: set[str] = set()
        self._discovery = False
        # ``--help-all`` renders the experimental commands beside the core ones.
        self.show_all = False
        for name, entry in COMMANDS.items():
            if name == "eval" and find_spec("mergecraft.cli.eval_cmd") is None:
                continue
            command_type = TyperGroup if entry.group else TyperCommand
            panel = "Experimental" if COMMAND_TIERS[name] == "experimental" else None
            self.commands[name] = command_type(
                name=name,
                help=entry.help,
                hidden=entry.hidden,
                rich_help_panel=panel,
            )

    def _experimental_names(self) -> list[str]:
        # Only catalog entries get a placeholder; ``version`` is registered by Typer.
        return [name for name in COMMANDS if COMMAND_TIERS[name] == "experimental"]

    def _show_experimental(self) -> list[str]:
        """Unhide experimental placeholders for one render; return what changed."""
        changed: list[str] = []
        for name in self._experimental_names():
            command = self.commands.get(name)
            if command is not None and command.hidden:
                command.hidden = False
                changed.append(name)
        return changed

    def _restore_hidden(self, names: list[str]) -> None:
        for name in names:
            command = self.commands.get(name)
            if command is not None:
                command.hidden = True

    def get_command(self, ctx: _click.Context, cmd_name: str) -> _click.Command | None:
        if self._discovery:
            return self.commands.get(cmd_name)
        if cmd_name in self.commands and cmd_name in COMMANDS and cmd_name not in self._loaded:
            entry = COMMANDS[cmd_name]
            module = import_module(f"mergecraft.cli.{entry.module}")
            target = getattr(module, entry.attribute)
            if cmd_name == "config":
                from mergecraft.cli import config_surface_cmd

                # Build a fresh wrapper: repeated root conversion must not append
                # the same config commands to the module-owned Typer object.
                wrapper = typer.Typer()
                wrapper.add_typer(target, name="config")
                command = get_command(wrapper)
                assert isinstance(command, TyperGroup)
                group = command.commands["config"]
                assert isinstance(group, TyperGroup)
                additions = typer.Typer()
                for verb in ("show", "explain", "set", "validate"):
                    additions.command(verb)(getattr(config_surface_cmd, f"config_{verb}"))
                extra = get_command(additions)
                assert isinstance(extra, TyperGroup)
                group.commands.update(extra.commands)
                command = group
            elif entry.group:
                command = get_group(target)
            else:
                wrapper = typer.Typer(add_completion=False)
                wrapper.command(cmd_name, hidden=entry.hidden)(target)
                command = get_command(wrapper)
            command.name = cmd_name
            command.hidden = entry.hidden
            prefix = experimental_help_prefix(cmd_name)
            if prefix and command.help and not command.help.startswith(prefix):
                command.help = prefix + command.help
            self.commands[cmd_name] = command
            self._loaded.add(cmd_name)
            from mergecraft.cli.help_text import install_terminal_help

            install_terminal_help(command)
        return super().get_command(ctx, cmd_name)

    def format_help(self, ctx: _click.Context, formatter: _click.HelpFormatter) -> None:
        self._discovery = True
        changed = self._show_experimental() if self.show_all else []
        try:
            super().format_help(ctx, formatter)
            if not self.show_all:
                formatter.write_paragraph()
                formatter.write_text("Experimental commands: mergecraft --help-all")
        finally:
            self._restore_hidden(changed)
            self._discovery = False

    def shell_complete(self, ctx: _click.Context, incomplete: str) -> list[CompletionItem]:
        self._discovery = True
        changed = self._show_experimental()
        try:
            return super().shell_complete(ctx, incomplete)
        finally:
            self._restore_hidden(changed)
            self._discovery = False
