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

import sqlite3
import stat
from contextlib import closing
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal

from mergecraft.history.index import create_index, read_meta
from mergecraft.history.record import HISTORY_SCHEMA_VERSION

if TYPE_CHECKING:
    from pathlib import Path

MAX_INDEX_BYTES: Final[int] = 200 * 1024 * 1024
_SQLITE_HEADER: Final[bytes] = b"SQLite format 3\x00"
_RECOVERY_SUFFIXES: Final[tuple[str, ...]] = ("-journal", "-wal", "-shm")
# FTS5 creates these itself, and their SQL may differ between SQLite versions.
_FTS_SHADOW_PREFIX: Final[str] = "history_fts_"

RejectReason = Literal[
    "not_a_file",
    "too_large",
    "not_sqlite",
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

    A valid file is never written to. A rejected one is removed together with any
    SQLite recovery file beside it.

    Args:
        path (Path): The index file.
        repository (str): ``owner/name`` the index must describe.
        max_bytes (int, optional): Largest accepted file. Defaults to 200 MB.

    Returns:
        IndexCheck: What was found.

    Raises:
        OSError: A rejected file could not be removed, so the path is not safe to read.
    """
    try:
        found = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return IndexCheck("absent", None, str(path))
    reason = _reject_reason(path, found.st_mode, found.st_size, repository, max_bytes)
    if reason is None:
        return IndexCheck("valid", None, str(path))
    path.unlink()
    for sibling in _recovery_files(path):
        sibling.unlink(missing_ok=True)
    return IndexCheck("rejected", reason, str(path))


def _recovery_files(path: Path) -> list[Path]:
    """Return where SQLite would look for changes to replay into ``path``."""
    return [path.with_name(path.name + suffix) for suffix in _RECOVERY_SUFFIXES]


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
        if any(sibling.exists() for sibling in _recovery_files(path)):
            return "recovery_file"
        # ``immutable`` keeps SQLite from locking the file or creating one beside it.
        uri = f"{path.absolute().as_uri()}?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            return _content_reason(connection, repository)
    except (sqlite3.Error, OSError, ValueError):
        # Metadata that should be a number and is not raises ``ValueError``.
        return "damaged"


def _content_reason(connection: sqlite3.Connection, repository: str) -> RejectReason | None:
    """Compare the schema before any query names a table the file defines."""
    connection.execute("PRAGMA trusted_schema = OFF")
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


def _schema(connection: sqlite3.Connection) -> set[tuple[str, str, str | None]]:
    """Return every object the database defines, with its SQL where that is ours."""
    return {
        (kind, name, None if name.startswith(_FTS_SHADOW_PREFIX) else sql)
        for kind, name, sql in connection.execute("SELECT type, name, sql FROM sqlite_master")
    }
