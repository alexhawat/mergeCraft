"""``mergecraft config tracing`` and ``mergecraft traces`` commands (W8.4 / W7.4 / W7.6).

The two commands ship in Batch D:

- ``mergecraft config tracing`` — render the resolved tracing settings with
  the logfire token redacted (D5). The operator can verify wiring without
  leaking the secret into terminal scrollback.
- ``mergecraft traces show <run-id>`` (or ``traces <run-id>``) — read back local JSONL traces for the
  given run id. Reuses :func:`mergecraft.tracing.read_jsonl_events` so the
  read path is one line.

Both commands rely on :func:`mergecraft.cli.tracing_precedence.resolve_tracing_settings`
to honour the CLI / env / config / default precedence (W7.6).

Exports:
    config_app -- ``mergecraft config`` Typer group with the ``tracing`` subcommand.
    app -- ``mergecraft traces`` Typer group (``show <run-id>``; a bare ``<run-id>`` is a synonym).
    render_resolved -- plain-text helper used by ``config tracing``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

import typer
from rich.table import Table

from mergecraft.cli.consoles import err_console as console
from mergecraft.cli.tracing_gh_visibility import detect_github_action_tracing
from mergecraft.cli.tracing_precedence import resolve_tracing_settings, tracing_config_sources
from mergecraft.cli.typer_group import MergecraftTyperGroup, mergecraft_typer
from mergecraft.config.env import ConfigLocatorEnv
from mergecraft.config.env.tracing import TracingEnv
from mergecraft.tracing.redaction import redact_attrs
from mergecraft.tracing.sinks import read_jsonl_events

if TYPE_CHECKING:
    from rich.console import Console
    from typer import _click

    from mergecraft.config.layered import ConfigSources


class _TracesGroup(MergecraftTyperGroup):
    """``traces`` group that routes a bare run id to the ``show`` subcommand.

    A positional argument on the group callback would swallow the subcommand
    name (``traces show X`` parsed ``show`` as the run id), so the synonym is
    resolved here instead: when the first token is not a subcommand or a
    help flag, ``show`` is inserted in front of the arguments.
    """

    def parse_args(self, ctx: _click.Context, args: list[str]) -> list[str]:
        """Insert ``show`` before *args* unless they already name a subcommand.

        Args:
            ctx (_click.Context): The group's parse context.
            args (list[str]): Raw arguments after ``traces``.

        Returns:
            list[str]: The remaining arguments, as Click's group parser returns them.
        """
        if args and args[0] not in self.commands and args[0] not in ctx.help_option_names:
            args = ["show", *args]
        return super().parse_args(ctx, args)


app = mergecraft_typer(
    cls=_TracesGroup,
    help=(
        "Read back local JSONL traces: mergecraft traces show RUN_ID "
        "(mergecraft traces RUN_ID is a synonym)."
    ),
    no_args_is_help=True,
)


_TOKEN_REDACTED_MARKER = "***"
_REDACTION_INDICATORS = ("redact", "***")

#: Display name -> :class:`TracingEnv` field. The model owns the reads; this
#: table only keeps the variable names the two renderers print.
_TRACE_ENV_FIELDS: tuple[tuple[str, str], ...] = (
    ("MERGECRAFT_TRACING", "tracing_enabled"),
    ("MERGECRAFT_TRACING_TO", "tracing_to"),
    ("MERGECRAFT_LOGFIRE_TOKEN", "logfire_token"),
    ("MERGECRAFT_TRACING_PROJECT", "tracing_project"),
    ("MERGECRAFT_TRACING_REGION", "tracing_region"),
    ("MERGECRAFT_OTEL_ENDPOINT", "otel_endpoint"),
    ("MERGECRAFT_TRACE_DIR", "trace_dir"),
)


def _present_trace_env_vars() -> list[str]:
    """Return the tracing variable names currently set, in display order.

    The values are read through :class:`TracingEnv` — the one owner of the
    family — so this listing never parses ``os.environ`` itself.
    """
    env = TracingEnv()
    return [name for name, field in _TRACE_ENV_FIELDS if getattr(env, field) is not None]


def _is_redacted(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    return any(token in value.lower() for token in _REDACTION_INDICATORS)


# ---------------------------------------------------------------------------
# ``mergecraft config tracing`` (Typer group with the ``tracing`` subcommand)
# ---------------------------------------------------------------------------


config_app = mergecraft_typer(
    help="Inspect resolved mergeCraft settings.",
    no_args_is_help=True,
)


def _config_source_lines(sources: ConfigSources, *, explicit: str | None) -> list[tuple[str, str]]:
    """Rows naming the config files that contributed, worded as ``doctor`` words them."""
    rows: list[tuple[str, str]] = []
    if sources.env_config_missing:
        missing = ConfigLocatorEnv().config_path or ""
        rows.append(("config note", f"MERGECRAFT_CONFIG={missing} does not exist"))
    if sources.files:
        rows.append(("config files", ", ".join(str(path) for path in sources.files)))
    elif explicit:
        rows.append(("config files", f"{explicit} does not exist"))
    else:
        rows.append(("config files", "(none — defaults apply)"))
    return rows


def _print_tracing_next_steps(console: Console) -> None:
    """Print the disabled-state remediation hints (sevn: ``show_tracing_config``).

    sevn hard-codes this block in its ``show_tracing_config`` command so the
    operator is never left with a bare ``disabled`` status and no remedy. We
    mirror it: list the two symmetric commands (``mergecraft tracing logfire
    enable`` for the remote Logfire sink, and the local/env path) so the
    operator knows exactly how to turn tracing on.
    """
    console.print(
        "\n[bold]next steps[/bold]\n"
        "  - enable the Logfire sink interactively:\n"
        "      [cyan]mergecraft tracing logfire enable[/cyan]\n"
        "  - or set it up non-interactively (token + project):\n"
        "      [cyan]mergecraft tracing logfire enable --project Y (using MERGECRAFT_LOGFIRE_TOKEN)[/cyan]\n"
        "  - or disable remote tracing and keep a local JSONL file sink:\n"
        "      [cyan]export MERGECRAFT_TRACING=true[/cyan]\n"
        "      [cyan]export MERGECRAFT_TRACING_TO=local_files[/cyan]\n"
        "      [cyan]export MERGECRAFT_TRACE_DIR=.mergecraft/traces/[/cyan]\n"
        "  - to push spans to any OTLP endpoint instead:\n"
        "      [cyan]export MERGECRAFT_TRACING_TO=otel[/cyan]\n"
        "      [cyan]export MERGECRAFT_OTEL_ENDPOINT=http://127.0.0.1:4318/v1/traces[/cyan]\n"
        "  - verify after enabling: [cyan]mergecraft config tracing[/cyan]"
    )


@config_app.command("tracing")
def config_tracing(
    config: Path | None = typer.Option(
        None,
        "--config",
        "-c",
        help="Path to .mergecraft/config.yaml (default: $MERGECRAFT_CONFIG or ./).",
    ),
) -> None:
    """Render the resolved tracing config — sinks, retention, redaction, token redacted."""
    # Only an explicit ``--config`` bypasses the shared resolver. ``MERGECRAFT_CONFIG``
    # is the resolver's business, so this view agrees with ``doctor`` and
    # ``config explain`` about which files contribute (#919).
    config_path = str(config) if config else None
    root = Path.cwd()
    resolved = resolve_tracing_settings(
        cli_args=[],
        env=dict(os.environ),
        config_path=config_path,
        cwd=root,
        config_root=root,
        warn_unknown_sink=True,
    )
    sources = tracing_config_sources(config_path=config_path, root=root)

    table = Table(title="mergecraft config tracing", show_header=True, header_style="bold")
    table.add_column("Setting", style="cyan")
    table.add_column("Value")

    enabled = resolved.get("enabled", False)
    table.add_row("enabled", "[green]true[/green]" if enabled else "[yellow]false[/yellow]")

    tracing_to = resolved.get("tracing_to")
    if tracing_to:
        table.add_row("to", tracing_to)

    if "trace_dir" in resolved:
        table.add_row("trace_dir", resolved["trace_dir"])

    if "otel_endpoint" in resolved:
        table.add_row("otel_endpoint", resolved["otel_endpoint"])

    if "tracing_project" in resolved:
        table.add_row("project", resolved["tracing_project"])

    region = resolved.get("region")
    if region:
        table.add_row("region", region)

    logfire_token = resolved.get("logfire_token")
    if logfire_token is not None:
        table.add_row("logfire_token", f"{_TOKEN_REDACTED_MARKER} [dim](redacted)[/dim]")
    elif "logfire_token" in resolved:
        # The reference was set but resolved to None — still show the env var name.
        table.add_row("logfire_token", "[dim]unset[/dim]")

    # Local sinks — sevn's ``show_tracing_config`` prints this even when disabled
    # so the operator can see at a glance whether a local JSONL file sink is on.
    # When tracing is off, no sink (local or remote) is attached, so the row is
    # ``none``. When on and a local dir is configured, it echoes the trace_dir.
    if enabled and resolved.get("trace_dir"):
        table.add_row("local sinks", resolved["trace_dir"])
    else:
        table.add_row("local sinks", "[dim]none[/dim]")

    # Trace env — the env var names that drive tracing. Surfaced so an operator
    # reading ``config tracing`` while disabled can see exactly which keys to
    # set (or which are currently present in the environment). sevn's
    # ``show_tracing_config`` lists the equivalent ``sevn.json`` fields; here
    # the canonical knobs are the ``MERGECRAFT_*`` env vars.
    present = _present_trace_env_vars()
    table.add_row(
        "trace env",
        ", ".join(present) if present else "[dim](none set)[/dim]",
    )

    if not enabled:
        table.add_row("status", "[yellow]disabled[/yellow]")
    else:
        table.add_row("status", "[green]enabled[/green]")

    for label, text in _config_source_lines(sources, explicit=config_path):
        table.add_row(label, text)

    # GitHub Action tracing visibility — a local ``.env`` cannot see the
    # Action's runtime env, but the workflow file tells the operator whether
    # tracing is enabled *for the GitHub Action*. Only shown when a workflow
    # file was found (don't noise the local-only case).
    gh = detect_github_action_tracing()
    if gh.get("source") != "not found":
        gh_value = (
            "[green]enabled[/green]"
            if gh.get("github_action_tracing")
            else "[dim]not configured[/dim]"
        )
        gh_detail = f" [dim]({gh.get('detail', '')})[/dim]"
        table.add_row("github action", gh_value + gh_detail)

    console.print(table)

    # Next-step hints — sevn hard-codes these in ``show_tracing_config`` so the
    # operator is never left staring at "disabled" with no remedy. Print the
    # block only when tracing is off; when on, the table is self-explanatory.
    if not enabled:
        _print_tracing_next_steps(console)


# ---------------------------------------------------------------------------
# ``mergecraft traces <run-id>`` (Typer group with the positional arg)
# ---------------------------------------------------------------------------


@app.command("show")
def traces_show(
    run_id: str = typer.Argument(..., help="Run id to read back (the TraceEvent.session_id)."),
    trace_dir: Path | None = typer.Option(
        None,
        "--trace-dir",
        help="Override $MERGECRAFT_TRACE_DIR for this invocation.",
    ),
) -> None:
    """Read back the local JSONL traces for the given run id (re-redacts on render)."""
    target_dir = trace_dir
    if target_dir is None:
        env_dir = TracingEnv().trace_dir
        if env_dir:
            target_dir = Path(env_dir)
    if target_dir is None:
        target_dir = Path(".mergecraft/traces/")

    if not target_dir.exists():
        console.print(f"[yellow]No traces found under {target_dir}[/yellow]")
        return

    matched = 0
    table = Table(title=f"mergecraft traces {run_id}", show_header=True, header_style="bold")
    table.add_column("kind", style="cyan")
    table.add_column("span_id")
    table.add_column("duration_ms")

    for jsonl_path in sorted(target_dir.glob("*.jsonl")):
        for event in read_jsonl_events(jsonl_path):
            if event.get("session_id") != run_id:
                continue
            redact_attrs(event.get("attrs", {}))
            matched += 1
            duration_ns = max(0, event.get("ts_end_ns", 0) - event.get("ts_start_ns", 0))
            table.add_row(
                str(event.get("kind", "")),
                str(event.get("span_id", "")),
                str(duration_ns // 1_000_000),
            )

    if matched == 0:
        console.print(f"[yellow]No spans found for run id {run_id} under {target_dir}[/yellow]")
        return

    console.print(table)


@app.callback()
def traces_callback() -> None:
    """Keep ``traces`` a group so ``show`` stays a named subcommand."""


# ---------------------------------------------------------------------------
# Render helper — used by the ``config tracing`` command and the unit tests.
# ---------------------------------------------------------------------------


def render_resolved(resolved: dict[str, Any], *, sources: ConfigSources | None = None) -> str:
    """Return a plain-text render of the resolved tracing state."""
    parts: list[str] = ["mergecraft tracing"]
    parts.append(f"  enabled: {'true' if resolved.get('enabled') else 'false'}")
    if resolved.get("tracing_to"):
        parts.append(f"  to: {resolved['tracing_to']}")
    if "trace_dir" in resolved:
        parts.append(f"  trace_dir: {resolved['trace_dir']}")
    if "otel_endpoint" in resolved:
        parts.append(f"  otel_endpoint: {resolved['otel_endpoint']}")
    if "tracing_project" in resolved:
        parts.append(f"  project: {resolved['tracing_project']}")
    if resolved.get("region"):
        parts.append(f"  region: {resolved['region']}")
    if "logfire_token" in resolved:
        token = resolved["logfire_token"]
        if token is not None and not _is_redacted(str(token)):
            parts.append("  logfire_token: *** (redacted)")
        else:
            parts.append(f"  logfire_token: {token}")
    # Mirror ``config_tracing``: always surface the local-sink state and the
    # trace env vars, and append next-step hints when tracing is disabled.
    if resolved.get("enabled") and resolved.get("trace_dir"):
        parts.append(f"  local sinks: {resolved['trace_dir']}")
    else:
        parts.append("  local sinks: none")
    present = _present_trace_env_vars()
    parts.append("  trace env: " + (", ".join(present) if present else "(none set)"))
    if not resolved.get("enabled"):
        parts.append(
            "  next steps: mergecraft tracing logfire enable "
            "[--project Y] with MERGECRAFT_LOGFIRE_TOKEN | or set MERGECRAFT_TRACING=true "
            "MERGECRAFT_TRACING_TO=local_files"
        )
    if sources is not None:
        parts.extend(
            f"  {label}: {text}" for label, text in _config_source_lines(sources, explicit=None)
        )
    # GitHub Action tracing visibility — surfaced even though a local render
    # cannot see the Action's runtime env. Skipped when no workflow was found.
    gh = detect_github_action_tracing()
    if gh.get("source") != "not found":
        gh_line = "enabled" if gh.get("github_action_tracing") else "not configured"
        parts.append(f"  github action: {gh_line}")
    return "\n".join(parts)


__all__ = [
    "app",
    "config_app",
    "config_tracing",
    "render_resolved",
    "traces_callback",
    "traces_show",
]
