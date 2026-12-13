"""``mergecraft audit`` — audit-log and usage/cost export CLI (#381)."""

from __future__ import annotations

from pathlib import Path

import typer

from mergecraft.cli.errors import cli_bail
from mergecraft.cli.exits import CLI_AUDIT_VERIFY_FAILED_EXIT_CODE, CLI_USAGE_EXIT_CODE
from mergecraft.cli.global_surface import cli_json_dumps
from mergecraft.cli.typer_group import mergecraft_typer
from mergecraft.enterprise.audit import (
    load_audit_events,
    resolve_audit_log_path,
    verify_audit_chain,
)

app = mergecraft_typer(
    name="audit",
    help="Experimental, CLI-only: Audit-log and usage/cost export.",
    no_args_is_help=True,
)

__all__ = ["app"]


@app.callback()
def _callback() -> None:
    """Audit-log and usage/cost export."""


@app.command("export")
def export(
    format: str = typer.Option(
        "json",
        "--format",
        help="Output format (only 'json' is supported).",
    ),
) -> None:
    """Export the audit log as a versioned JSON object with an events array."""
    if format.strip().casefold() != "json":
        cli_bail(
            f"unsupported audit export format {format!r}; only 'json' is supported",
            code=CLI_USAGE_EXIT_CODE,
        )
    typer.echo(cli_json_dumps({"events": load_audit_events()}))


@app.command("verify")
def verify(
    path: Path | None = typer.Argument(
        None,
        help="Audit JSONL path (defaults to the resolved workspace audit log).",
    ),
) -> None:
    """Verify the audit hash chain and print any broken line numbers."""
    audit_path = path if path is not None else resolve_audit_log_path()
    if not audit_path.is_file():
        cli_bail(
            f"audit log missing or not a regular file: {audit_path}",
            code=CLI_AUDIT_VERIFY_FAILED_EXIT_CODE,
        )
    breaks = verify_audit_chain(audit_path)
    if breaks:
        typer.echo(f"audit chain breaks at lines: {breaks}")
        raise typer.Exit(CLI_AUDIT_VERIFY_FAILED_EXIT_CODE)
    typer.echo("audit chain ok")
