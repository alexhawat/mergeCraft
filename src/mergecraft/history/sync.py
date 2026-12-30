"""Incremental, read-only sync of review history into the local index.

Module: mergecraft.history.sync
Depends: mergecraft.history.{index,record,sources}, mergecraft.utils.file_lock, loguru

Exports:
    Classes:
        SyncOptions — What one run should read.
        SyncSummary — What one run did.
    Functions:
        sync_history — Bring the index up to date with GitHub.
        writer_lock — Hold the index's single-writer lock.
"""

from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

from loguru import logger

from mergecraft.history.index import (
    IncompleteRebuildError,
    IndexMissingError,
    IndexSchemaError,
    IndexUnreadableError,
    create_index,
    finish_sync,
    open_index,
    read_meta,
    replace_record,
    save_index,
    write_records,
)
from mergecraft.history.sources import (
    fetch_carryover_issues,
    list_pull_requests,
    load_packets,
    read_history_record,
)
from mergecraft.utils.file_lock import acquire_file_lock

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Iterator
    from pathlib import Path

    from mergecraft.history.index import IndexMeta
    from mergecraft.history.sources import ListedPull, PullListing
    from mergecraft.scm.protocol import ScmProvider

DEFAULT_MAX_PRS: Final[int] = 200
_OVERLAP: Final[timedelta] = timedelta(days=1)


@dataclass(frozen=True, slots=True)
class SyncOptions:
    """What one run should read.

    Attributes:
        pulls: Read exactly these pull requests and list nothing.
        since: Read again everything updated since this time (ISO 8601, UTC). A
            bounded run continues where the one before stopped.
        full: Rebuild the index from nothing. A usable old file is replaced only by a
            complete rebuild, so one that would not fit in this run is refused.
        max_prs: Most pull requests to read in this run.
        packets_dir: Directory of evidence packets.
        records_out: Also write every stored record here as JSON lines.
    """

    pulls: tuple[int, ...] = ()
    since: str | None = None
    full: bool = False
    max_prs: int = DEFAULT_MAX_PRS
    packets_dir: Path | None = None
    records_out: Path | None = None


@dataclass(frozen=True, slots=True)
class SyncSummary:
    """What one run did and what the index holds now.

    Attributes:
        repository: ``owner/name``.
        index: The index file.
        rebuilt: Why the index was rebuilt: ``requested``, ``schema_version``,
            ``unreadable``, or ``None``.
        synced: Pull requests read in this run.
        remaining: Pull requests listed and left for the next run.
        incomplete: Pull requests read in this run that reached a page cap.
        listing_incomplete: Whether older pull requests were not even listed.
        watermark: Everything updated up to this time has been read.
        pull_requests: Pull requests in the index.
        rounds: Review rounds in the index.
        findings: Findings in the index.
        content_hash: Hash over the indexed data.
    """

    repository: str
    index: str
    rebuilt: str | None
    synced: int
    remaining: int
    incomplete: list[int]
    listing_incomplete: bool
    watermark: str | None
    pull_requests: int
    rounds: int
    findings: int
    content_hash: str


@dataclass(slots=True)
class _Plan:
    """The pull requests to read, in order, and the watermark to store after them."""

    pulls: list[tuple[int, str | None]] = field(default_factory=list)
    watermark: str | None = None
    reached: str | None = None
    listing_incomplete: bool = False
    ends_pass: bool = False


@contextmanager
def writer_lock(index_path: Path) -> Iterator[Path]:
    """Hold the exclusive lock that keeps a second writer waiting.

    Args:
        index_path (Path): The index file; its directory is created.

    Yields:
        Path: The lock file, a sibling of the index.
    """
    index_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = index_path.with_name(f"{index_path.name}.lock")
    with lock_path.open("a+b") as handle:
        acquire_file_lock(handle.fileno())
        yield lock_path


def _open_for_sync(
    index_path: Path, *, repository: str, full: bool
) -> tuple[sqlite3.Connection, str | None, bool]:
    """Return a writable index, why it was rebuilt if it was, and whether it is in memory.

    A requested rebuild of a usable index happens in memory, so the old one stays
    until it is replaced. An index that is missing or cannot be used is replaced
    by an empty one at once: there is nothing to keep, and each pull request read
    is then kept if the run stops.
    """
    reason: str | None = None
    try:
        # A rebuild may replace the index of another repository, once it is complete.
        current = open_index(index_path, repository=None if full else repository, read_only=False)
    except IndexMissingError:
        reason = "requested" if full else None
    except IndexSchemaError as err:
        reason = "schema_version"
        logger.warning("history sync: rebuilding: {}", err)
    except IndexUnreadableError as err:
        reason = "unreadable"
        logger.warning("history sync: rebuilding: {}", err)
    else:
        if not full:
            return current, None, False
        current.close()
        return create_index(repository), "requested", True
    with closing(create_index(repository)) as empty:
        save_index(empty, index_path)
    return open_index(index_path, repository=repository, read_only=False), reason, False


def _require_complete_rebuild(plan: _Plan, *, options: SyncOptions, index_path: Path) -> None:
    """Refuse, before reading anything, a rebuild that would leave pull requests out."""
    if options.since is not None or options.pulls:
        problem = "a full rebuild cannot be limited to a date or to named pull requests"
    elif plan.listing_incomplete:
        problem = "the repository has more pull requests than one listing can return"
    elif len(plan.pulls) > options.max_prs:
        problem = (
            f"a full rebuild reads {len(plan.pulls)} pull requests in one run; "
            f"pass --max-prs {len(plan.pulls)}, or delete the file to build it in steps"
        )
    else:
        return
    msg = f"{problem}. The review history at {index_path} is unchanged"
    raise IncompleteRebuildError(msg)


def _utc(moment: datetime) -> str:
    """Format a moment the way GitHub does."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _plan(
    listing: PullListing,
    *,
    stored: dict[int, tuple[str, int]],
    meta: IndexMeta,
    floor: str | None,
    since: str | None,
) -> _Plan:
    """Decide what to read from the listing.

    A pull request whose stored update time differs from the listed one comes
    first, newest first. One that is current is read again when it was updated
    before the watermark, inside the overlap, or when the caller named a start
    date: resolving a thread does not move a pull request's update time. Those
    read longest ago come first, and one already read in this pass is left out,
    so bounded runs work through all of them instead of repeating the newest.

    The watermark moves only once nothing listed is left, and never when a start
    date left out changes a plain run would have listed.
    """

    def current(pull: ListedPull) -> bool:
        return pull.number in stored and stored[pull.number][0] == pull.updated_at

    changed = [pull for pull in listing.pulls if not current(pull)]
    again = [
        pull
        for pull in listing.pulls
        if current(pull)
        and stored[pull.number][1] < meta.sync_pass
        and (
            since is not None or (meta.watermark is not None and pull.updated_at <= meta.watermark)
        )
    ]
    again.sort(key=lambda pull: stored[pull.number][1])
    newest = max(
        (
            *(pull.updated_at for pull in listing.pulls),
            *([meta.watermark] if meta.watermark else []),
        ),
        default=None,
    )
    gap = since is not None and (floor is None or since > floor)
    return _Plan(
        pulls=[(pull.number, pull.updated_at) for pull in [*changed, *again]],
        watermark=meta.watermark,
        reached=meta.watermark if gap or listing.incomplete else newest,
        listing_incomplete=listing.incomplete,
        ends_pass=True,
    )


async def _plan_run(
    scm: ScmProvider,
    owner: str,
    repo: str,
    *,
    connection: sqlite3.Connection,
    options: SyncOptions,
) -> _Plan:
    """List pull requests unless some are named, and plan the run."""
    meta = read_meta(connection)
    if options.pulls:
        return _Plan(
            pulls=[(number, None) for number in dict.fromkeys(options.pulls)],
            watermark=meta.watermark,
            reached=meta.watermark,
        )
    floor = (
        _utc(datetime.fromisoformat(meta.watermark) - _OVERLAP)
        if meta.watermark is not None
        else None
    )
    listing = await list_pull_requests(scm, owner, repo, since=options.since or floor)
    stored = {
        number: (updated_at, sync_pass)
        for number, updated_at, sync_pass in connection.execute(
            "SELECT number, updated_at, sync_pass FROM pull_request "
            "JOIN last_read ON pr_number = number"
        )
    }
    return _plan(listing, stored=stored, meta=meta, floor=floor, since=options.since)


async def sync_history(
    scm: ScmProvider,
    owner: str,
    repo: str,
    *,
    index_path: Path,
    options: SyncOptions,
) -> SyncSummary:
    """Bring the index up to date with GitHub, reading only.

    Each pull request is stored in its own transaction, so a run that stops
    half-way keeps what it read and the next run continues behind it.

    Args:
        scm (ScmProvider): GitHub reads. No write method is called.
        owner (str): Repository owner.
        repo (str): Repository name.
        index_path (Path): The index file.
        options (SyncOptions): What to read.

    Returns:
        SyncSummary: What was read, what is left and what the index holds.

    Raises:
        IncompleteRebuildError: A full rebuild would not read everything.
        HistoryIndexError: The index describes another repository or cannot be opened.
    """
    repository = f"{owner}/{repo}"
    synced_at = _utc(datetime.now(UTC))
    with writer_lock(index_path):
        connection, rebuilt, in_memory = _open_for_sync(
            index_path, repository=repository, full=options.full
        )
        with closing(connection):
            plan = await _plan_run(scm, owner, repo, connection=connection, options=options)
            if in_memory:
                _require_complete_rebuild(plan, options=options, index_path=index_path)
            batch = plan.pulls[: options.max_prs]
            packets = (
                load_packets(options.packets_dir, repository=repository)
                if options.packets_dir
                else []
            )
            carryover_issues = await fetch_carryover_issues(scm, owner, repo) if batch else None
            incomplete: list[int] = []
            for number, updated_at in batch:
                record = await read_history_record(
                    scm,
                    owner,
                    repo,
                    number,
                    synced_at=synced_at,
                    packets=packets,
                    carryover_issues=carryover_issues,
                    updated_at=updated_at,
                )
                replace_record(connection, record)
                if record.pull_request.incomplete:
                    incomplete.append(number)
                logger.debug("history sync: stored PR #{}", number)
            finished = len(batch) == len(plan.pulls)
            watermark = plan.reached if finished else plan.watermark
            content_hash = finish_sync(
                connection,
                synced_at=synced_at,
                watermark=watermark,
                pass_finished=finished and plan.ends_pass,
            )
            if in_memory:
                save_index(connection, index_path)
            if options.records_out:
                write_records(connection, options.records_out)
            pulls, rounds, findings = connection.execute(
                "SELECT (SELECT COUNT(*) FROM pull_request), (SELECT COUNT(*) FROM review_round), "
                "(SELECT COUNT(*) FROM finding)"
            ).fetchone()
    return SyncSummary(
        repository=repository,
        index=str(index_path),
        rebuilt=rebuilt,
        synced=len(batch),
        remaining=len(plan.pulls) - len(batch),
        incomplete=sorted(incomplete),
        listing_incomplete=plan.listing_incomplete,
        watermark=watermark,
        pull_requests=pulls,
        rounds=rounds,
        findings=findings,
        content_hash=content_hash,
    )
