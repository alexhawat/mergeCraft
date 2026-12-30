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

    from mergecraft.history.sources import ListedPull
    from mergecraft.scm.protocol import ScmProvider

DEFAULT_MAX_PRS: Final[int] = 200
_OVERLAP: Final[timedelta] = timedelta(days=1)


@dataclass(frozen=True, slots=True)
class SyncOptions:
    """What one run should read.

    Attributes:
        pulls: Read exactly these pull requests and list nothing.
        since: Read again everything updated since this time (ISO 8601, UTC).
        full: Rebuild the index from nothing; the old file stays until that succeeds.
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
    must_read: int = 0
    watermark: str | None = None
    reached: str | None = None
    listing_incomplete: bool = False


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
) -> tuple[sqlite3.Connection, str | None]:
    """Return a writable index and the reason it was rebuilt, if it was.

    A requested rebuild happens in memory, so the old index survives a failure.
    An index that cannot be used is replaced by an empty one at once: there is
    nothing to keep, and each pull request read is then kept if the run stops.
    """
    if full:
        return create_index(repository), "requested"
    reason: str | None = None
    try:
        return open_index(index_path, repository=repository, read_only=False), None
    except IndexMissingError:
        pass
    except IndexSchemaError as err:
        reason = "schema_version"
        logger.warning("history sync: rebuilding: {}", err)
    except IndexUnreadableError as err:
        reason = "unreadable"
        logger.warning("history sync: rebuilding: {}", err)
    with closing(create_index(repository)) as empty:
        save_index(empty, index_path)
    return open_index(index_path, repository=repository, read_only=False), reason


def _utc(moment: datetime) -> str:
    """Format a moment the way GitHub does."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _plan(
    listed: list[ListedPull],
    *,
    stored: dict[int, str],
    watermark: str | None,
    since: str | None,
) -> _Plan:
    """Decide what to read from the listing, newest first.

    A pull request whose stored update time differs from the listed one must be
    read. One that is current is read again only when it was updated before the
    watermark, inside the overlap, or when the caller named a start date:
    resolving a thread does not move a pull request's update time.

    The watermark moves only when nothing older is left out. A start date later
    than the watermark leaves such a gap.
    """
    changed = [pull for pull in listed if stored.get(pull.number) != pull.updated_at]
    current = [pull for pull in listed if stored.get(pull.number) == pull.updated_at]
    again = [
        pull
        for pull in current
        if since is not None or (watermark is not None and pull.updated_at <= watermark)
    ]
    gap = since is not None and (watermark is None or since > watermark)
    newest = max(
        [pull.updated_at for pull in listed] + ([watermark] if watermark else []), default=None
    )
    return _Plan(
        pulls=[(pull.number, pull.updated_at) for pull in [*changed, *again]],
        must_read=len(changed),
        watermark=watermark,
        reached=watermark if gap else newest,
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
    watermark = read_meta(connection).watermark
    if options.pulls:
        return _Plan(
            pulls=[(number, None) for number in dict.fromkeys(options.pulls)],
            watermark=watermark,
            reached=watermark,
        )
    floor = options.since
    if floor is None and watermark is not None:
        floor = _utc(datetime.fromisoformat(watermark) - _OVERLAP)
    listing = await list_pull_requests(scm, owner, repo, since=floor)
    stored = dict(connection.execute("SELECT number, updated_at FROM pull_request").fetchall())
    plan = _plan(listing.pulls, stored=stored, watermark=watermark, since=options.since)
    plan.listing_incomplete = listing.incomplete
    if listing.incomplete:
        plan.reached = watermark
    return plan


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
        HistoryIndexError: The index describes another repository or cannot be opened.
    """
    repository = f"{owner}/{repo}"
    synced_at = _utc(datetime.now(UTC))
    with writer_lock(index_path):
        connection, rebuilt = _open_for_sync(index_path, repository=repository, full=options.full)
        with closing(connection):
            plan = await _plan_run(scm, owner, repo, connection=connection, options=options)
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
            caught_up = len(batch) >= plan.must_read
            watermark = plan.reached if caught_up else plan.watermark
            content_hash = finish_sync(connection, synced_at=synced_at, watermark=watermark)
            if options.full:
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
