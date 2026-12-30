"""``mergecraft history`` — a local index of past reviews.

``sync`` reads GitHub and writes one local SQLite file. It never writes to
GitHub, and nothing that decides a review reads the file. ``search``, ``show``
and ``similar`` answer from that file alone.

Module: mergecraft.cli.history_cmd
Depends: typer, httpx, mergecraft.history

Exports:
    Functions:
        sync — Build or update the index.
        search — Filter findings and rank them by text.
        show — One pull request's rounds and findings.
        similar — Earlier findings like one, and how they ended.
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
from pydantic import ValidationError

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
from mergecraft.history.query import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    HistoryQuery,
    HistoryQueryError,
    HistoryResult,
    PullRequestQuery,
    SimilarQuery,
    describe_invalid_query,
    pull_request_history,
    search_history,
    similar_findings,
)
from mergecraft.history.render import render_markdown, render_payload
from mergecraft.history.sync import DEFAULT_MAX_PRS, SyncOptions, SyncSummary, sync_history
from mergecraft.history.validate import check_index
from mergecraft.scm.github import GitHubScmAdapter
from mergecraft.utils.github import GitHubClient, parse_repo_context
from mergecraft.utils.token import get_job_token

if TYPE_CHECKING:
    from collections.abc import Callable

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


_IndexOption = Annotated[
    Path | None,
    typer.Option("--index", dir_okay=False, help="Index file to use instead of the default."),
]
_LimitOption = Annotated[
    int, typer.Option("--limit", min=1, max=MAX_LIMIT, help="Most records to return.")
]
_JsonOption = Annotated[bool, typer.Option("--json", help="Emit JSON.")]


def _answer(
    ctx: typer.Context,
    ask: Callable[[Path], HistoryResult],
    *,
    index: Path | None,
    json_output: bool,
) -> None:
    """Print the answer to one question, or exit with a stable code and message."""
    try:
        result = ask(index or history_index_path(implicit_repo_root()))
    except ValidationError as err:
        cli_bail(describe_invalid_query(err), code=CLI_USAGE_EXIT_CODE)
    except HistoryQueryError as err:
        missing = err.code == "index_missing"
        cli_bail(
            f"{err.code}: {err}",
            code=CLI_CONFIGURATION_EXIT_CODE if missing else CLI_USAGE_EXIT_CODE,
        )
    if wants_json_output(ctx, json_flag=json_output):
        emit_cli_json(render_payload(result))
        return
    typer.echo(render_markdown(result), nl=False)


@app.command("search")
def search(
    ctx: typer.Context,
    text: Annotated[
        str, typer.Argument(help="Words to look for. Quote several words as one argument.")
    ] = "",
    any_word: Annotated[
        bool, typer.Option("--any", help="Match records holding any of the words, not all.")
    ] = False,
    pr: Annotated[int | None, typer.Option("--pr", min=1, help="Only this pull request.")] = None,
    path: Annotated[
        str | None, typer.Option("--path", help="Only this file, or files under this directory.")
    ] = None,
    category: Annotated[
        str | None, typer.Option("--category", help="Only this finding category.")
    ] = None,
    severity: Annotated[
        str | None, typer.Option("--severity", help="Critical, Major, Minor or Trivial.")
    ] = None,
    state: Annotated[
        str | None, typer.Option("--state", help="Ledger state, such as open or disputed.")
    ] = None,
    outcome: Annotated[
        str | None,
        typer.Option("--outcome", help="fixed, rejected, intentional, ignored, stale or unknown."),
    ] = None,
    since: Annotated[
        str | None,
        typer.Option("--since", help="Merged, or else last updated, on this UTC day or later."),
    ] = None,
    until: Annotated[
        str | None, typer.Option("--until", help="The same, on this UTC day or earlier.")
    ] = None,
    limit: _LimitOption = DEFAULT_LIMIT,
    index: _IndexOption = None,
    json_output: _JsonOption = False,
) -> None:
    """Search past findings in the local index. Makes no network call."""
    filters = {
        "text": text,
        "any_word": any_word,
        "pull_number": pr,
        "path": path,
        "category": category,
        "severity": severity,
        "state": state,
        "outcome": outcome,
        "since": since,
        "until": until,
        "limit": limit,
    }
    _answer(
        ctx,
        lambda location: search_history(location, HistoryQuery.model_validate(filters)),
        index=index,
        json_output=json_output,
    )


@app.command("show")
def show(
    ctx: typer.Context,
    pr: Annotated[int, typer.Option("--pr", min=1, help="Pull request number.")],
    index: _IndexOption = None,
    json_output: _JsonOption = False,
) -> None:
    """Show one pull request's rounds, verdicts and findings from the local index."""
    _answer(
        ctx,
        lambda location: pull_request_history(location, PullRequestQuery(pull_number=pr)),
        index=index,
        json_output=json_output,
    )


@app.command("similar")
def similar(
    ctx: typer.Context,
    fingerprint: Annotated[
        str | None, typer.Option("--fingerprint", help="Fingerprint of an indexed finding.")
    ] = None,
    path: Annotated[
        str | None, typer.Option("--path", help="Path of a finding, together with --text.")
    ] = None,
    text: Annotated[
        str, typer.Option("--text", help="Text of a finding, together with --path.")
    ] = "",
    pr: Annotated[
        int | None,
        typer.Option("--pr", min=1, help="Pull request the finding belongs to; it is left out."),
    ] = None,
    include_same_pr: Annotated[
        bool,
        typer.Option("--include-same-pr", help="Also return other findings of that pull request."),
    ] = False,
    limit: _LimitOption = DEFAULT_LIMIT,
    index: _IndexOption = None,
    json_output: _JsonOption = False,
) -> None:
    """Find earlier findings like one, and count how they ended. Makes no network call."""
    if not fingerprint and not (path and text):
        cli_bail("give --fingerprint, or --path together with --text", code=CLI_USAGE_EXIT_CODE)
    source = {
        "fingerprint": fingerprint,
        "path": path,
        "text": text,
        "pull_number": pr,
        "include_same_pull": include_same_pr,
        "limit": limit,
    }
    _answer(
        ctx,
        lambda location: similar_findings(location, SimilarQuery.model_validate(source)),
        index=index,
        json_output=json_output,
    )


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
