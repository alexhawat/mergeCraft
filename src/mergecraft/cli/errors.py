"""Shared CLI error helpers."""

from __future__ import annotations

import sys
from typing import NoReturn

import typer

from mergecraft.cli.consoles import err_console as console
from mergecraft.cli.exits import CLI_CONFIGURATION_EXIT_CODE, CLI_USAGE_EXIT_CODE


def cli_bail(msg: str, *, code: int = CLI_CONFIGURATION_EXIT_CODE) -> NoReturn:
    """Print a red error line and exit with a named CLI code."""
    console.print(f"[red]{msg}[/red]")
    raise typer.Exit(code)


def credential_option(value: str | None, *, option: str, alternative: str) -> str | None:
    """Read one credential from stdin, leaving environment credentials to the caller."""
    if value is None:
        return None
    if value != "-" or sys.stdin.isatty():
        cli_bail(
            f"Pipe the credential into {option} - or use {alternative}.",
            code=CLI_USAGE_EXIT_CODE,
        )
    line = sys.stdin.readline().rstrip("\r\n")
    if not line.strip():
        cli_bail(f"Standard input contained no credential for {option}.", code=CLI_USAGE_EXIT_CODE)
    return line


__all__ = ["cli_bail", "credential_option"]
