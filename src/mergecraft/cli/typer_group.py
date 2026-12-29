"""Typer group that bootstraps colour and TTY interactive sessions."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

import typer
from typer.core import TyperGroup

from mergecraft.cli.global_surface import bootstrap_cli_surface_from_argv
from mergecraft.config.yaml_unique import ConfigParseError, YamlLimitError

if TYPE_CHECKING:
    from typer import _click


class MergecraftTyperGroup(TyperGroup):
    """Apply #342 colour policy before Rich help, and open a TTY session.

    It also maps a repo config that cannot be parsed or is not valid, raised by
    any subcommand, to the configuration exit code. It prints the file, the key
    and the reason, and never a value from the config.

    A group invoked with no subcommand (``mergecraft provider``,
    ``mergecraft config``) prints help for scripts and CI. On a TTY it
    offers an interactive menu of the group's commands instead.
    """

    def make_context(
        self,
        info_name: str | None,
        args: list[str],
        parent: _click.Context | None = None,
        **extra: Any,
    ) -> _click.Context:
        bootstrap_cli_surface_from_argv(args, env=os.environ)
        from mergecraft.cli.help_text import install_terminal_help

        install_terminal_help(self)
        return super().make_context(info_name, args, parent=parent, **extra)

    def get_command(self, ctx: _click.Context, cmd_name: str) -> _click.Command | None:
        command = super().get_command(ctx, cmd_name)
        if command is None:
            return None
        from mergecraft.cli.interactive import install_missing_param_prompts
        from mergecraft.cli.machine_output import install_root_format_guard
        from mergecraft.cli.target_dir import install_implicit_repo_root

        install_missing_param_prompts(command)
        install_implicit_repo_root(command)
        install_root_format_guard(command)
        return command

    def parse_args(self, ctx: _click.Context, args: list[str]) -> list[str]:
        # Click 8.4 raises NoArgsIsHelpError in parse_args before invoke.
        # Clear the flag so empty TTY invocations can open a session.
        saved = self.no_args_is_help
        if saved and not args and not ctx.resilient_parsing:
            self.no_args_is_help = False
            try:
                return super().parse_args(ctx, args)
            finally:
                self.no_args_is_help = saved
        return super().parse_args(ctx, args)

    def invoke(self, ctx: _click.Context) -> Any:
        if _is_empty_group_invocation(self, ctx):
            from mergecraft.cli.exits import CLI_SUCCESS_EXIT_CODE
            from mergecraft.cli.interactive import (
                command_was_invoked_bare,
                is_interactive_session,
                run_group_session,
            )

            if is_interactive_session() and command_was_invoked_bare(ctx):
                run_group_session(ctx)
                return None
            if self.no_args_is_help:
                typer.echo(ctx.get_help())
                raise typer.Exit(CLI_SUCCESS_EXIT_CODE)
        try:
            return super().invoke(ctx)
        except ValueError as exc:
            # A config that cannot be used is a configuration error (exit 30),
            # whichever command loaded it, never a traceback with exit 1. The
            # message never holds a value: a mistyped key can hold a credential.
            message = _config_error_message(exc)
            if message is None:
                raise
            from mergecraft.cli.consoles import err_console
            from mergecraft.cli.exits import CLI_CONFIGURATION_EXIT_CODE

            err_console.print(message, style="red", markup=False, highlight=False, soft_wrap=True)
            raise typer.Exit(CLI_CONFIGURATION_EXIT_CODE) from None


def _config_error_message(exc: ValueError) -> str | None:
    """Return what to print for a config error, or ``None`` for any other error."""
    if isinstance(exc, (ConfigParseError, YamlLimitError)):
        return str(exc)
    # Imported here: help and completion must not load pydantic.
    from pydantic import ValidationError

    from mergecraft.config.agent_roster import AgentRosterError
    from mergecraft.config.validation_errors import config_error_text

    if isinstance(exc, AgentRosterError):
        return "config.yaml: agents: invalid roster, check role and dependency settings"

    return config_error_text(exc) if isinstance(exc, ValidationError) else None


def _is_empty_group_invocation(group: TyperGroup, ctx: _click.Context) -> bool:
    """True when a group was invoked with no subcommand and no leftover args."""
    if group.invoke_without_command:
        return False
    if ctx.invoked_subcommand is not None:
        return False
    if ctx.args:
        return False
    protected = getattr(ctx, "_protected_args", None)
    return not protected


def mergecraft_typer(**kwargs: Any) -> typer.Typer:
    """Build a Typer app that uses :class:`MergecraftTyperGroup`."""
    kwargs.setdefault("cls", MergecraftTyperGroup)
    return typer.Typer(**kwargs)


__all__ = ["MergecraftTyperGroup", "mergecraft_typer"]
