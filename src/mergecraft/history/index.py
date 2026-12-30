"""The SQLite index of review-history records.

One file describes one repository. It holds normalized tables and an FTS5 table
over redacted text, and it is derived: a file of another schema version is
rebuilt, never migrated. Only :class:`HistoryRecord` values are written, and
every statement binds its values.

Module: mergecraft.history.index
Depends: sqlite3, mergecraft.history.record, mergecraft.utils.atomic_write

Exports:
    Classes:
        HistoryIndexError — Base of every index failure a caller can report.
        IndexMissingError — No index file exists.
        IndexUnreadableError — The file is not a history index.
        IndexSchemaError — The index was written by another schema version.
        IncompleteRebuildError — A full rebuild would not read everything.
        IndexRepositoryError — The index describes another repository.
        IndexMeta — The index's own metadata.
    Functions:
        open_index — Open and check an existing index, read-only by default.
        create_index — Create an empty index in memory.
        recovery_files — List SQLite recovery entries beside an index.
        save_index — Replace the index file atomically.
        replace_record — Replace one pull request's rows in one transaction.
        finish_sync — Store the sync's metadata and the content hash.
        read_meta — Read the index's metadata.
        read_records — Rebuild every stored record.
        write_records — Write the stored records as JSON lines.
        build_index_from_records — Build an index file from such JSON lines.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from pydantic import ValidationError

from mergecraft.history.record import (
    HISTORY_SCHEMA_VERSION,
    REPOSITORY_PATTERN,
    TIMESTAMP_PATTERN,
    FindingReply,
    HistoryFinding,
    HistoryRecord,
    PacketRef,
    PullRequestPart,
    ReviewRound,
)
from mergecraft.utils.atomic_write import write_bytes_atomically, write_text_atomically

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_SCHEMA: Final[str] = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT) WITHOUT ROWID;
CREATE TABLE pull_request (
    number INTEGER PRIMARY KEY, title TEXT NOT NULL, state TEXT NOT NULL,
    merged INTEGER NOT NULL, merged_at TEXT, base_ref TEXT NOT NULL, head_sha TEXT NOT NULL,
    author_login TEXT NOT NULL, url TEXT NOT NULL, updated_at TEXT NOT NULL,
    incomplete INTEGER NOT NULL
);
CREATE TABLE review_round (
    review_id INTEGER PRIMARY KEY, pr_number INTEGER NOT NULL, round_index INTEGER NOT NULL,
    submitted_at TEXT NOT NULL, verdict TEXT NOT NULL, commit_sha TEXT NOT NULL, url TEXT NOT NULL
);
CREATE TABLE finding (
    pr_number INTEGER NOT NULL, fingerprint TEXT NOT NULL, path TEXT NOT NULL, line INTEGER,
    text TEXT NOT NULL, url TEXT NOT NULL, thread_id TEXT NOT NULL, state TEXT NOT NULL,
    outcome TEXT, outcome_reason TEXT NOT NULL, first_round INTEGER, last_round INTEGER,
    category TEXT, severity TEXT, rule_id TEXT, carryover_issue INTEGER,
    PRIMARY KEY (pr_number, fingerprint)
);
CREATE TABLE thread_reply (
    pr_number INTEGER NOT NULL, fingerprint TEXT NOT NULL, position INTEGER NOT NULL,
    author_login TEXT NOT NULL, author_kind TEXT NOT NULL, created_at TEXT NOT NULL,
    text TEXT NOT NULL,
    PRIMARY KEY (pr_number, fingerprint, position)
);
CREATE TABLE packet_ref (
    pr_number INTEGER NOT NULL, position INTEGER NOT NULL, reviewed_head_sha TEXT NOT NULL,
    schema_version TEXT NOT NULL, decision TEXT, source TEXT NOT NULL,
    PRIMARY KEY (pr_number, reviewed_head_sha)
);
CREATE TABLE last_read (pr_number INTEGER PRIMARY KEY, sync_pass INTEGER NOT NULL);
CREATE VIRTUAL TABLE history_fts USING fts5(
    title, path, text, replies, kind UNINDEXED, pr_number UNINDEXED, fingerprint UNINDEXED,
    tokenize = 'unicode61'
);
CREATE INDEX review_round_pr ON review_round (pr_number, round_index);
CREATE INDEX finding_path ON finding (path);
CREATE INDEX finding_fingerprint ON finding (fingerprint);
CREATE INDEX finding_state ON finding (state);
CREATE INDEX finding_outcome ON finding (outcome);
CREATE INDEX pull_request_merged_at ON pull_request (merged_at);
"""

_RECOVERY_SUFFIXES: Final[tuple[str, ...]] = ("-journal", "-wal", "-shm")
_DELETE_PULL: Final[tuple[str, ...]] = (
    "DELETE FROM pull_request WHERE number = ?",
    "DELETE FROM review_round WHERE pr_number = ?",
    "DELETE FROM finding WHERE pr_number = ?",
    "DELETE FROM thread_reply WHERE pr_number = ?",
    "DELETE FROM packet_ref WHERE pr_number = ?",
    "DELETE FROM history_fts WHERE pr_number = ?",
    "DELETE FROM last_read WHERE pr_number = ?",
)
_INSERT_PULL: Final[str] = """
INSERT INTO pull_request VALUES (:number, :title, :state, :merged, :merged_at, :base_ref,
    :head_sha, :author_login, :url, :updated_at, :incomplete)
"""
_INSERT_ROUND: Final[str] = """
INSERT INTO review_round VALUES (:review_id, :pr_number, :round_index, :submitted_at, :verdict,
    :commit_sha, :url)
"""
_INSERT_FINDING: Final[str] = """
INSERT INTO finding VALUES (:pr_number, :fingerprint, :path, :line, :text, :url, :thread_id,
    :state, :outcome, :outcome_reason, :first_round, :last_round, :category, :severity, :rule_id,
    :carryover_issue)
"""
_INSERT_REPLY: Final[str] = """
INSERT INTO thread_reply VALUES (:pr_number, :fingerprint, :position, :author_login,
    :author_kind, :created_at, :text)
"""
_INSERT_PACKET: Final[str] = """
INSERT INTO packet_ref VALUES (:pr_number, :position, :reviewed_head_sha, :schema_version,
    :decision, :source)
"""
_INSERT_LAST_READ: Final[str] = """
INSERT INTO last_read SELECT ?, CAST(value AS INTEGER) FROM meta WHERE key = 'sync_pass'
"""
_INSERT_FTS: Final[str] = """
INSERT INTO history_fts VALUES (:title, :path, :text, :replies, :kind, :pr_number, :fingerprint)
"""

# The data tables in a fixed order. ``meta`` and ``last_read`` are left out of the
# content hash: they describe the syncs, which differ between two equal indexes.
_CONTENT_QUERIES: Final[tuple[tuple[str, str], ...]] = (
    ("pull_request", "SELECT * FROM pull_request ORDER BY number"),
    ("review_round", "SELECT * FROM review_round ORDER BY pr_number, round_index, review_id"),
    ("finding", "SELECT * FROM finding ORDER BY pr_number, fingerprint"),
    ("thread_reply", "SELECT * FROM thread_reply ORDER BY pr_number, fingerprint, position"),
    ("packet_ref", "SELECT * FROM packet_ref ORDER BY pr_number, position"),
)
_NOT_AN_INDEX: Final[frozenset[int]] = frozenset(
    {sqlite3.SQLITE_ERROR, sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB}
)

# What each metadata value may look like. A value goes into answers and messages
# as mergeCraft's own words, so prose in one means the file was altered.
_META_SHAPES: Final[dict[str, str]] = {
    "schema_version": r"[0-9]{1,6}",
    "repository": REPOSITORY_PATTERN,
    "synced_at": TIMESTAMP_PATTERN,
    "watermark": TIMESTAMP_PATTERN,
    "content_hash": r"[0-9a-f]{64}",
    "sync_pass": r"[0-9]{1,18}",
}


class HistoryIndexError(RuntimeError):
    """The history index cannot be used; the message says what to do."""


class IndexMissingError(HistoryIndexError):
    """No index exists at the configured path."""


class IndexUnreadableError(HistoryIndexError):
    """The file exists but is not a history index."""


class IndexSchemaError(HistoryIndexError):
    """The index was written by another schema version."""


class IncompleteRebuildError(HistoryIndexError):
    """A full rebuild would replace a usable index with a partial one."""


class IndexRepositoryError(HistoryIndexError):
    """The index describes another repository."""


@dataclass(frozen=True, slots=True)
class IndexMeta:
    """What an index says about itself.

    Attributes:
        schema_version: Record schema version the file was built with.
        repository: ``owner/name`` the file describes.
        synced_at: Time of the last finished sync, or ``""``.
        watermark: Every pull request updated up to this time has been read;
            ``None`` until a sync has caught up once.
        content_hash: Hash over the data tables; ``None`` while a sync is unfinished.
        sync_pass: Number of the current pass. A pass ends when a run leaves nothing
            unread, and ``last_read`` says in which pass each pull request was read.
    """

    schema_version: str
    repository: str
    synced_at: str
    watermark: str | None
    content_hash: str | None
    sync_pass: int


def _connect(target: str, *, uri: bool = False) -> sqlite3.Connection:
    """Open a connection with explicit transactions and named rows."""
    connection = sqlite3.connect(target, uri=uri, isolation_level=None)
    connection.row_factory = sqlite3.Row
    return connection


def read_meta(connection: sqlite3.Connection) -> IndexMeta:
    """Return the metadata of an open index.

    Args:
        connection (sqlite3.Connection): An open index.

    Returns:
        IndexMeta: Values of the expected shape.

    Raises:
        IndexUnreadableError: A value has another shape. The message names the
            field and never quotes the value.
    """
    values = dict(connection.execute("SELECT key, value FROM meta").fetchall())
    for key, shape in _META_SHAPES.items():
        value = values.get(key)
        if value is not None and re.fullmatch(shape, str(value)) is None:
            msg = (
                f"the review history has a damaged {key} field; "
                "run `mergecraft history sync --full` to rebuild it"
            )
            raise IndexUnreadableError(msg)
    return IndexMeta(
        schema_version=str(values.get("schema_version") or ""),
        repository=str(values.get("repository") or ""),
        synced_at=str(values.get("synced_at") or ""),
        watermark=values.get("watermark"),
        content_hash=values.get("content_hash"),
        sync_pass=int(values.get("sync_pass") or 0),
    )


def open_index(
    path: Path, *, repository: str | None = None, read_only: bool = True
) -> sqlite3.Connection:
    """Open an existing index after checking that it is one this code can use.

    Args:
        path (Path): The index file.
        repository (str | None, optional): ``owner/name`` the index must describe.
        read_only (bool, optional): Refuse every write at the SQLite level. Defaults to True.

    Returns:
        sqlite3.Connection: Rows are :class:`sqlite3.Row`. The caller closes it.

    Raises:
        IndexMissingError: Nothing exists at ``path``.
        IndexUnreadableError: The file is damaged or is not a history index.
        IndexRepositoryError: The index describes another repository.
        IndexSchemaError: Another schema version wrote the index.
        HistoryIndexError: SQLite could not open the file for another reason.
    """
    if not path.is_file():
        msg = f"no review history at {path}; run `mergecraft history sync` to build it"
        raise IndexMissingError(msg)
    mode = "ro" if read_only else "rw"
    connection = _connect(f"{path.resolve().as_uri()}?mode={mode}", uri=True)
    try:
        meta = read_meta(connection)
        _check_meta(meta, path=path, repository=repository)
    except sqlite3.DatabaseError as err:
        connection.close()
        # Text that does not decode is raised without a code, and is damage too.
        code = getattr(err, "sqlite_errorcode", sqlite3.SQLITE_CORRUPT)
        if code & 0xFF in _NOT_AN_INDEX:
            msg = f"{path} is not a readable review history; run `mergecraft history sync --full`"
            raise IndexUnreadableError(msg) from err
        msg = f"could not open the review history at {path}: {err}"
        raise HistoryIndexError(msg) from err
    except HistoryIndexError:
        connection.close()
        raise
    return connection


def _check_meta(meta: IndexMeta, *, path: Path, repository: str | None) -> None:
    """Raise when the index belongs to another repository or schema version."""
    if repository is not None and meta.repository.casefold() != repository.casefold():
        msg = (
            f"{path} holds the history of {meta.repository}, not {repository}; "
            "choose another --index, or rebuild this one with --full"
        )
        raise IndexRepositoryError(msg)
    if meta.schema_version != HISTORY_SCHEMA_VERSION:
        msg = (
            f"{path} has schema version {meta.schema_version!r}, expected "
            f"{HISTORY_SCHEMA_VERSION!r}; run `mergecraft history sync` to rebuild it"
        )
        raise IndexSchemaError(msg)


def create_index(repository: str) -> sqlite3.Connection:
    """Return an empty in-memory index for ``repository``."""
    connection = _connect(":memory:")
    connection.executescript(_SCHEMA)
    connection.executemany(
        "INSERT INTO meta VALUES (?, ?)",
        [
            ("schema_version", HISTORY_SCHEMA_VERSION),
            ("repository", repository),
            ("synced_at", None),
            ("watermark", None),
            ("content_hash", None),
            ("sync_pass", "0"),
        ],
    )
    return connection


def recovery_files(path: Path) -> list[Path]:
    """Return what lies where SQLite looks for changes to replay into ``path``.

    A link counts even when its target is missing: SQLite would create the target.
    """
    candidates = [path.with_name(path.name + suffix) for suffix in _RECOVERY_SUFFIXES]
    return [item for item in candidates if os.path.lexists(item)]


def save_index(connection: sqlite3.Connection, path: Path) -> None:
    """Replace the index file with the content of ``connection``.

    A reader sees the old file or the new one. Recovery files left by an
    interrupted write belong to the old file and are removed first: SQLite would
    otherwise replay them into the new one.

    Args:
        connection (sqlite3.Connection): Usually an index from :func:`create_index`.
        path (Path): Destination; its directory is created.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    data = connection.serialize()
    for leftover in recovery_files(path):
        leftover.unlink()
    write_bytes_atomically(path, data)


def replace_record(connection: sqlite3.Connection, record: HistoryRecord) -> None:
    """Replace everything stored about one pull request, or change nothing.

    Args:
        connection (sqlite3.Connection): A writable index.
        record (HistoryRecord): The new record.

    Raises:
        sqlite3.Error: The write failed; the previous rows are still there.
    """
    number = record.pull_request.number
    findings: list[dict[str, Any]] = [
        item.model_dump() | {"pr_number": number} for item in record.findings
    ]
    connection.execute("BEGIN IMMEDIATE")
    try:
        for statement in _DELETE_PULL:
            connection.execute(statement, (number,))
        connection.execute(_INSERT_PULL, record.pull_request.model_dump())
        connection.executemany(
            _INSERT_ROUND, [item.model_dump() | {"pr_number": number} for item in record.rounds]
        )
        connection.executemany(_INSERT_FINDING, findings)
        connection.executemany(
            _INSERT_REPLY,
            [
                reply
                | {"pr_number": number, "fingerprint": item["fingerprint"], "position": position}
                for item in findings
                for position, reply in enumerate(item["replies"])
            ],
        )
        connection.executemany(
            _INSERT_PACKET,
            [
                item.model_dump() | {"pr_number": number, "position": position}
                for position, item in enumerate(record.packets)
            ],
        )
        connection.executemany(_INSERT_FTS, _fts_rows(record))
        connection.execute(_INSERT_LAST_READ, (number,))
        connection.execute("UPDATE meta SET value = NULL WHERE key = 'content_hash'")
        connection.execute("COMMIT")
    except BaseException:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise


def _fts_rows(record: HistoryRecord) -> Iterator[dict[str, Any]]:
    """Yield the searchable rows: one for the title, one per finding."""
    number = record.pull_request.number
    yield {
        "kind": "pull_request",
        "pr_number": number,
        "fingerprint": "",
        "title": record.pull_request.title,
        "path": "",
        "text": "",
        "replies": "",
    }
    for finding in record.findings:
        yield {
            "kind": "finding",
            "pr_number": number,
            "fingerprint": finding.fingerprint,
            "title": "",
            "path": finding.path,
            "text": finding.text,
            "replies": "\n".join(reply.text for reply in finding.replies),
        }


def _content_hash(connection: sqlite3.Connection) -> str:
    """Return a hash over every data row in key order."""
    digest = hashlib.sha256()
    for table, query in _CONTENT_QUERIES:
        for row in connection.execute(query):
            digest.update(json.dumps([table, *row]).encode())
            digest.update(b"\n")
    return digest.hexdigest()


def finish_sync(
    connection: sqlite3.Connection,
    *,
    synced_at: str,
    watermark: str | None,
    pass_finished: bool = False,
) -> str:
    """Store the metadata of a finished sync.

    Args:
        connection (sqlite3.Connection): A writable index.
        synced_at (str): ISO 8601 time of the sync.
        watermark (str | None): The new watermark.
        pass_finished (bool, optional): Start a new pass. Defaults to False.

    Returns:
        str: The content hash, equal for two syncs of the same GitHub state.
    """
    content_hash = _content_hash(connection)
    connection.execute("BEGIN IMMEDIATE")
    connection.executemany(
        "UPDATE meta SET value = ? WHERE key = ?",
        [
            (synced_at, "synced_at"),
            (watermark, "watermark"),
            (content_hash, "content_hash"),
            (str(read_meta(connection).sync_pass + int(pass_finished)), "sync_pass"),
        ],
    )
    connection.execute("COMMIT")
    return content_hash


def read_records(connection: sqlite3.Connection) -> Iterator[HistoryRecord]:
    """Yield every stored record by pull request number.

    Args:
        connection (sqlite3.Connection): An open index.

    Yields:
        HistoryRecord: Equal to the record that was written, except that
        ``synced_at`` is the index's.
    """
    meta = read_meta(connection)

    def rows(query: str, *keys: object) -> list[dict[str, Any]]:
        found = [dict(row) for row in connection.execute(query, keys)]
        return [
            {name: value for name, value in row.items() if name not in {"pr_number", "position"}}
            for row in found
        ]

    for pull in rows("SELECT * FROM pull_request ORDER BY number"):
        number = pull["number"]
        findings = []
        for item in rows("SELECT * FROM finding WHERE pr_number = ? ORDER BY fingerprint", number):
            replies = rows(
                "SELECT position, author_login, author_kind, created_at, text FROM thread_reply "
                "WHERE pr_number = ? AND fingerprint = ? ORDER BY position",
                number,
                item["fingerprint"],
            )
            findings.append(
                HistoryFinding(**item, replies=[FindingReply(**reply) for reply in replies])
            )
        yield HistoryRecord(
            repository=meta.repository,
            synced_at=meta.synced_at,
            pull_request=PullRequestPart(**pull),
            rounds=[
                ReviewRound(**item)
                for item in rows(
                    "SELECT * FROM review_round WHERE pr_number = ? ORDER BY round_index", number
                )
            ],
            findings=findings,
            packets=[
                PacketRef(**item)
                for item in rows(
                    "SELECT * FROM packet_ref WHERE pr_number = ? ORDER BY position", number
                )
            ],
        )


def write_records(connection: sqlite3.Connection, path: Path) -> None:
    """Write every stored record to ``path`` as JSON lines, atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"{record.model_dump_json()}\n" for record in read_records(connection)]
    write_text_atomically(path, "".join(lines))


def build_index_from_records(records_path: Path, index_path: Path) -> str:
    """Build an index file from JSON lines of records, without any network call.

    The records pass the same validation and redaction as records built from
    GitHub. The new index has no watermark, so a later sync lists everything.

    Args:
        records_path (Path): File written by :func:`write_records`.
        index_path (Path): Index file to create or replace.

    Returns:
        str: The content hash.

    Raises:
        HistoryIndexError: The file is empty, a line is not a valid record, or the
            records do not describe one repository with each pull request once.
    """
    records: dict[int, HistoryRecord] = {}
    repository = ""
    with records_path.open(encoding="utf-8") as handle:
        for position, line in enumerate(handle, start=1):
            try:
                record = HistoryRecord.model_validate_json(line)
            except ValidationError as err:
                msg = f"{records_path} line {position} is not a valid history record: {err}"
                raise HistoryIndexError(msg) from err
            repository = repository or record.repository
            number = record.pull_request.number
            if record.repository != repository or number in records:
                msg = (
                    f"{records_path} line {position}: a records file holds one repository "
                    f"and each pull request once, found {record.repository}#{number}"
                )
                raise HistoryIndexError(msg)
            records[number] = record
    if not records:
        msg = f"{records_path} holds no history records"
        raise HistoryIndexError(msg)
    synced_at = max(record.synced_at for record in records.values())
    with closing(create_index(repository)) as connection:
        for record in records.values():
            replace_record(connection, record)
        content_hash = finish_sync(connection, synced_at=synced_at, watermark=None)
        save_index(connection, index_path)
    return content_hash
