"""Decide whether an index that came from somewhere else may be read.

A runner job restores the index from a cache another job saved, so the file is
untrusted until it proves to be this repository's index in the schema this code
writes. A file that fails any test is removed: afterwards the path holds a usable
index or nothing. Results never repeat text from the file.

Module: mergecraft.history.validate
Depends: sqlite3, mergecraft.history.index

Exports:
    Classes:
        IndexCheck — The result of one check.
    Functions:
        check_index — Check an index file and remove it unless it can be used.
"""

from __future__ import annotations

import re
import sqlite3
import stat
from contextlib import closing
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal

from mergecraft.history.index import (
    IndexUnreadableError,
    create_index,
    read_meta,
    recovery_files,
)
from mergecraft.history.record import HISTORY_SCHEMA_VERSION

if TYPE_CHECKING:
    from pathlib import Path

MAX_INDEX_BYTES: Final[int] = 200 * 1024 * 1024
_SQLITE_HEADER: Final[bytes] = b"SQLite format 3\x00"
# Bytes 18 and 19 of the header: 1 is the rollback journal, 2 is WAL.
_ROLLBACK_JOURNAL: Final[bytes] = b"\x01\x01"
# FTS5 creates these itself, and their SQL may differ between SQLite versions.
_FTS_SHADOW_PREFIX: Final[str] = "history_fts_"
# So their SQL is held to a shape: plain columns, and no word that makes SQLite
# compute something or refer to another table.
_FTS_SHADOW_SQL: Final[re.Pattern[str]] = re.compile(
    r"CREATE TABLE '\w+'\((?!.*\b(?:AS|CHECK|COLLATE|DEFAULT|GENERATED|REFERENCES)\b)"
    r"[\w, ()]*\)(?: WITHOUT ROWID)?",
    re.ASCII | re.IGNORECASE,
)

RejectReason = Literal[
    "not_a_file",
    "too_large",
    "not_sqlite",
    "journal_mode",
    "recovery_file",
    "not_an_index",
    "other_repository",
    "schema_version",
    "damaged",
]


@dataclass(frozen=True, slots=True)
class IndexCheck:
    """The result of one check.

    Attributes:
        status: ``valid``, ``absent`` (no file) or ``rejected`` (the file was removed).
        reason: Why the file was rejected, else ``None``.
        index: The path that was checked.
    """

    status: Literal["valid", "absent", "rejected"]
    reason: RejectReason | None
    index: str


def check_index(path: Path, *, repository: str, max_bytes: int = MAX_INDEX_BYTES) -> IndexCheck:
    """Check the index at ``path`` and remove it unless it can be used.

    A valid file is never written to. A rejected one is removed. SQLite recovery
    files are removed with it, and also when there is no index.

    Args:
        path (Path): The index file.
        repository (str): ``owner/name`` the index must describe.
        max_bytes (int, optional): Largest accepted file. Defaults to 200 MB.

    Returns:
        IndexCheck: What was found.

    Raises:
        OSError: A rejected or recovery file could not be removed, so the path is not safe to read.
    """
    try:
        found = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        _remove_recovery_files(path)
        return IndexCheck("absent", None, str(path))
    reason = _reject_reason(path, found.st_mode, found.st_size, repository, max_bytes)
    if reason is None:
        return IndexCheck("valid", None, str(path))
    path.unlink()
    _remove_recovery_files(path)
    return IndexCheck("rejected", reason, str(path))


def _remove_recovery_files(path: Path) -> None:
    """Remove what SQLite would replay into the next index at ``path``."""
    for leftover in recovery_files(path):
        leftover.unlink()


def _reject_reason(
    path: Path, mode: int, size: int, repository: str, max_bytes: int
) -> RejectReason | None:
    """Return why the file cannot be used, cheapest test first."""
    if not stat.S_ISREG(mode):
        return "not_a_file"
    if size > max_bytes:
        return "too_large"
    try:
        with path.open("rb") as handle:
            if handle.read(len(_SQLITE_HEADER)) != _SQLITE_HEADER:
                return "not_sqlite"
            handle.seek(18)
            # Even a read-only open of a WAL file writes two more files beside it.
            if handle.read(2) != _ROLLBACK_JOURNAL:
                return "journal_mode"
        if recovery_files(path):
            return "recovery_file"
        # ``immutable`` keeps SQLite from locking the file or creating one beside it.
        uri = f"{path.absolute().as_uri()}?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            return _content_reason(connection, repository)
    except (sqlite3.Error, OSError, UnicodeDecodeError, IndexUnreadableError):
        # Metadata of the wrong shape raises ``IndexUnreadableError``. Text that does
        # not decode raises either of the two errors for it, depending on the query.
        return "damaged"


def _content_reason(connection: sqlite3.Connection, repository: str) -> RejectReason | None:
    """Compare the schema before any query names a table the file defines."""
    connection.execute("PRAGMA trusted_schema = OFF")
    connection.execute("PRAGMA cell_size_check = ON")
    with closing(create_index(repository)) as expected:
        if _schema(connection) != _schema(expected):
            return "not_an_index"
    meta = read_meta(connection)
    if meta.repository.casefold() != repository.casefold():
        return "other_repository"
    if meta.schema_version != HISTORY_SCHEMA_VERSION:
        return "schema_version"
    if connection.execute("PRAGMA integrity_check(1)").fetchall() != [("ok",)]:
        return "damaged"
    return None


def _schema(connection: sqlite3.Connection) -> list[tuple[str, str, str, str]]:
    """Return every object the database defines, with its SQL where that is ours."""
    return sorted(
        (kind, name, table, _comparable_sql(name, sql))
        for kind, name, table, sql in connection.execute(
            # Text whatever the file holds: an altered entry can be NULL or a number.
            "SELECT CAST(ifnull(type, '') AS TEXT), CAST(ifnull(name, '') AS TEXT),"
            " CAST(ifnull(tbl_name, '') AS TEXT), CAST(ifnull(sql, '') AS TEXT)"
            " FROM sqlite_master"
        )
    )


def _comparable_sql(name: str, sql: str) -> str:
    """Return the SQL to compare, or a fixed word where FTS5 wrote a plain table."""
    if name.startswith(_FTS_SHADOW_PREFIX) and _FTS_SHADOW_SQL.fullmatch(sql):
        return "plain search table"
    return sql
