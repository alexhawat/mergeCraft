"""``mergecraft history`` — a local index of past reviews.

``sync`` reads GitHub and writes one local SQLite file. It never writes to
GitHub, and nothing that decides a review reads the file.

Module: mergecraft.cli.history_cmd
Depends: typer, httpx, mergecraft.history

Exports:
    Functions:
        sync — Build or update the index.
        check — Check a restored index and remove it unless it can be used.
"""

from __future__ import annotations

import asyncio
import sqlite3
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import httpx
import typer

from mergecraft.cli.errors import cli_bail
from mergecraft.cli.exits import (
    CLI_CONFIGURATION_EXIT_CODE,
    CLI_INFRA_EXIT_CODE,
    CLI_USAGE_EXIT_CODE,
)
from mergecraft.cli.global_surface import emit_cli_json, wants_json_output
from mergecraft.cli.target_dir import implicit_repo_root
from mergecraft.cli.typer_group import MergecraftTyperGroup
from mergecraft.history.index import HistoryIndexError
from mergecraft.history.location import history_index_path
from mergecraft.history.sync import DEFAULT_MAX_PRS, SyncOptions, SyncSummary, sync_history
from mergecraft.history.validate import check_index
from mergecraft.scm.github import GitHubScmAdapter
from mergecraft.utils.github import GitHubClient, parse_repo_context
from mergecraft.utils.token import get_job_token

if TYPE_CHECKING:
    from mergecraft.scm.protocol import ScmProvider

app = typer.Typer(
    help="Build a local index of past reviews and what became of their findings.",
    no_args_is_help=True,
    cls=MergecraftTyperGroup,
)


@app.callback()
def _history_root() -> None:
    """Build a local index of past reviews and what became of their findings."""


def _scm() -> ScmProvider:
    """Return an authenticated GitHub adapter, or exit when no token is set."""
    try:
        return GitHubScmAdapter(GitHubClient(get_job_token()))
    except ValueError as err:
        cli_bail(str(err), code=CLI_CONFIGURATION_EXIT_CODE)


def _since(value: str | None) -> str | None:
    """Return ``--since`` as the UTC timestamp GitHub compares with."""
    if value is None:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        cli_bail("--since must be a date such as 2026-01-31", code=CLI_USAGE_EXIT_CODE)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _render(summary: SyncSummary) -> str:
    """Return the text summary of one run."""
    lines = [
        f"Read {summary.synced} pull request(s) of {summary.repository}; "
        f"{summary.remaining} remaining.",
        f"The index holds {summary.pull_requests} pull request(s), {summary.rounds} review "
        f"round(s) and {summary.findings} finding(s).",
        f"Index: {summary.index}",
    ]
    if summary.rebuilt:
        lines.append(f"Rebuilt: {summary.rebuilt}")
    if summary.incomplete:
        numbers = ", ".join(f"#{number}" for number in summary.incomplete)
        lines.append(f"Incomplete, a page cap was reached: {numbers}")
    if summary.listing_incomplete:
        lines.append("Older pull requests were not listed: the listing reached its page cap.")
    if summary.remaining:
        lines.append("Run `mergecraft history sync` again, without --full, to continue.")
    if summary.pull_requests and not summary.rounds:
        lines.append(
            "No review by mergeCraft's own account was found. Set reviewerBotLogin or "
            "MERGECRAFT_REVIEWER_BOT_LOGIN to the reviewer App's login."
        )
    return "\n".join(lines)


@app.command("sync")
def sync(
    ctx: typer.Context,
    repo: Annotated[
        str | None,
        typer.Option("--repo", help="Repository as owner/name. Defaults to $GITHUB_REPOSITORY."),
    ] = None,
    pr: Annotated[
        list[int] | None,
        typer.Option("--pr", min=1, help="Read only this pull request. Repeatable."),
    ] = None,
    since: Annotated[
        str | None,
        typer.Option("--since", help="Read again everything updated since this date (UTC)."),
    ] = None,
    full: Annotated[bool, typer.Option("--full", help="Rebuild the index from nothing.")] = False,
    max_prs: Annotated[
        int, typer.Option("--max-prs", min=1, help="Most pull requests to read in one run.")
    ] = DEFAULT_MAX_PRS,
    packets: Annotated[
        Path | None,
        typer.Option(
            "--packets",
            exists=True,
            file_okay=False,
            help="Directory of evidence packets that supply category, severity and rule.",
        ),
    ] = None,
    records_out: Annotated[
        Path | None,
        typer.Option(
            "--records-out",
            dir_okay=False,
            help="Also write every indexed record to this file as JSON lines.",
        ),
    ] = None,
    index: Annotated[
        Path | None,
        typer.Option("--index", dir_okay=False, help="Index file to use instead of the default."),
    ] = None,
    json_output: Annotated[bool, typer.Option("--json", help="Emit JSON.")] = False,
) -> None:
    """Read reviews and findings from GitHub into the local index. Never writes to GitHub."""
    if full and (pr or since):
        cli_bail(
            "--full rebuilds everything; do not combine it with --pr or --since",
            code=CLI_USAGE_EXIT_CODE,
        )
    options = SyncOptions(
        pulls=tuple(pr or ()),
        since=_since(since),
        full=full,
        max_prs=max_prs,
        packets_dir=packets,
        records_out=records_out,
    )
    try:
        target = parse_repo_context(repo)
    except ValueError as err:
        cli_bail(str(err), code=CLI_USAGE_EXIT_CODE)
    index_path = index or history_index_path(implicit_repo_root())

    async def _run() -> SyncSummary:
        scm = _scm()
        try:
            return await sync_history(
                scm, target.owner, target.name, index_path=index_path, options=options
            )
        finally:
            await scm.aclose()

    try:
        summary = asyncio.run(_run())
    except HistoryIndexError as err:
        cli_bail(str(err), code=CLI_CONFIGURATION_EXIT_CODE)
    except httpx.HTTPError as err:
        kept = "the previous index is unchanged" if full else "pull requests already read are kept"
        cli_bail(
            f"GitHub could not be read ({type(err).__name__}); {kept}, so run it again",
            code=CLI_INFRA_EXIT_CODE,
        )
    except (sqlite3.Error, OSError) as err:
        cli_bail(f"the history files could not be written: {err}", code=CLI_INFRA_EXIT_CODE)
    if wants_json_output(ctx, json_flag=json_output):
        emit_cli_json(asdict(summary))
        return
    typer.echo(_render(summary))


@app.command("check")
def check(
    ctx: typer.Context,
    repo: Annotated[
        str | None,
        typer.Option("--repo", help="Repository as owner/name. Defaults to $GITHUB_REPOSITORY."),
    ] = None,
    index: Annotated[
        Path | None,
        typer.Option("--index", help="Index file to check instead of the default."),
    ] = None,
    json_output: Annotated[bool, typer.Option("--json", help="Emit JSON.")] = False,
) -> None:
    """Check an index copied from elsewhere. Deletes the file when it cannot be used."""
    try:
        target = parse_repo_context(repo)
    except ValueError as err:
        cli_bail(str(err), code=CLI_USAGE_EXIT_CODE)
    index_path = index or history_index_path(implicit_repo_root())
    try:
        result = check_index(index_path, repository=f"{target.owner}/{target.name}")
    except OSError as err:
        cli_bail(
            f"{index_path} cannot be used and could not be removed: {err}",
            code=CLI_INFRA_EXIT_CODE,
        )
    if wants_json_output(ctx, json_flag=json_output):
        emit_cli_json(asdict(result))
    elif result.status == "valid":
        typer.echo(f"{index_path} can be used.")
    elif result.status == "absent":
        typer.echo(f"No review history at {index_path}.")
    else:
        typer.echo(f"{index_path} cannot be used ({result.reason}) and was removed.")
