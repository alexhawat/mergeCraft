"""A restored index is used only after it proves to be this repository's own."""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING, Any

import pytest

from mergecraft.history.index import create_index, finish_sync, save_index
from mergecraft.history.validate import check_index
from tests.history.support import REPOSITORY, FakeHistoryScm, run_sync

if TYPE_CHECKING:
    from pathlib import Path


def _check(path: Path, *, repository: str = REPOSITORY, **options: Any) -> Any:
    return check_index(path, repository=repository, **options)


def _edit(path: Path, *statements: str) -> None:
    with closing(sqlite3.connect(path)) as connection:
        for statement in statements:
            connection.execute(statement)
        connection.commit()


@pytest.fixture
async def restored(scm: FakeHistoryScm, index_path: Path) -> Path:
    """Return an index as the writer would have saved it, without its lock file."""
    await run_sync(scm, index_path)
    index_path.with_name(f"{index_path.name}.lock").unlink()
    return index_path


def _assert_rejected(path: Path, reason: str, **options: Any) -> None:
    result = _check(path, **options)
    assert (result.status, result.reason) == ("rejected", reason)
    assert list(path.parent.iterdir()) == []


def test_valid_index_passes(restored: Path) -> None:
    result = _check(restored)
    assert (result.status, result.reason) == ("valid", None)
    assert restored.is_file()


def test_repository_name_is_compared_without_case(restored: Path) -> None:
    assert _check(restored, repository=REPOSITORY.upper()).status == "valid"


def test_other_repository_is_rejected(restored: Path) -> None:
    _assert_rejected(restored, "other_repository", repository="other/repo")


def test_other_schema_version_is_rejected(restored: Path) -> None:
    _edit(restored, "UPDATE meta SET value = '0' WHERE key = 'schema_version'")
    _assert_rejected(restored, "schema_version")


def test_truncated_file_is_rejected(restored: Path) -> None:
    data = restored.read_bytes()
    restored.write_bytes(data[: len(data) // 2])
    _assert_rejected(restored, "damaged")


def test_damage_that_leaves_the_metadata_readable_is_rejected(restored: Path) -> None:
    """Only the integrity check sees this one: every metadata page is intact."""
    with closing(sqlite3.connect(restored)) as connection:
        page_size = connection.execute("PRAGMA page_size").fetchone()[0]
        page = connection.execute(
            "SELECT rootpage FROM sqlite_master WHERE name = 'finding'"
        ).fetchone()[0]
    with restored.open("r+b") as handle:
        handle.seek((page - 1) * page_size)
        handle.write(b"\xff" * page_size)
    _assert_rejected(restored, "damaged")


@pytest.mark.parametrize("data", [b"", b"not a database", b"x" * 4096])
def test_non_sqlite_file_is_rejected(index_path: Path, data: bytes) -> None:
    index_path.parent.mkdir(parents=True)
    index_path.write_bytes(data)
    _assert_rejected(index_path, "not_sqlite")


def test_oversized_file_is_rejected_before_open(
    restored: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _refuse(*_args: object, **_kwargs: object) -> object:
        msg = "an oversized file must not be opened"
        raise RuntimeError(msg)

    monkeypatch.setattr(sqlite3, "connect", _refuse)
    _assert_rejected(restored, "too_large", max_bytes=restored.stat().st_size - 1)


def test_default_ceiling_is_200_megabytes(index_path: Path) -> None:
    index_path.parent.mkdir(parents=True)
    with index_path.open("wb") as handle:
        handle.truncate(200 * 1024 * 1024 + 1)
    _assert_rejected(index_path, "too_large")


@pytest.mark.parametrize(
    "statement",
    [
        "CREATE TRIGGER planted AFTER INSERT ON finding BEGIN DELETE FROM meta; END",
        "CREATE VIEW planted AS SELECT * FROM finding",
        "CREATE TABLE planted (value TEXT)",
        "ALTER TABLE finding ADD COLUMN planted TEXT",
    ],
    ids=["trigger", "view", "table", "column"],
)
def test_unexpected_schema_is_rejected(restored: Path, statement: str) -> None:
    _edit(restored, statement)
    _assert_rejected(restored, "not_an_index")


def test_metadata_is_not_read_from_a_view(restored: Path) -> None:
    """A view runs whatever its author wrote, so the schema is compared first."""
    _edit(
        restored,
        "ALTER TABLE meta RENAME TO kept",
        "CREATE VIEW meta AS SELECT key, value FROM kept",
    )
    _assert_rejected(restored, "not_an_index")


def test_metadata_that_does_not_decode_is_rejected(restored: Path) -> None:
    _edit(restored, "UPDATE meta SET value = CAST(x'ff' AS TEXT) WHERE key = 'repository'")
    _assert_rejected(restored, "damaged")


def test_metadata_that_is_not_a_number_is_rejected(restored: Path) -> None:
    _edit(restored, "UPDATE meta SET value = 'many' WHERE key = 'sync_pass'")
    _assert_rejected(restored, "damaged")


def test_index_without_the_current_tables_is_rejected(restored: Path) -> None:
    """The next sync would fail on it, though its schema version is the same."""
    _edit(restored, "DROP TABLE last_read")
    _assert_rejected(restored, "not_an_index")


def test_index_in_wal_mode_is_rejected_without_a_file_left_beside_it(restored: Path) -> None:
    """Even a read-only open of such a file writes two more next to it."""
    _edit(restored, "PRAGMA journal_mode = WAL")
    assert list(restored.parent.iterdir()) == [restored]
    _assert_rejected(restored, "journal_mode")


def _rewrite_schema(path: Path, statement: str, *values: str) -> None:
    """Change ``sqlite_master`` itself, as only somebody who edits the file can."""
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA writable_schema = ON")
        connection.execute(statement, values)
        connection.commit()


@pytest.mark.parametrize(
    "planted",
    [
        "CREATE TABLE 'history_fts_config'(k PRIMARY KEY, v, x AS (abs(k))) WITHOUT ROWID",
        "CREATE TABLE 'history_fts_config'(k PRIMARY KEY, v CHECK (v)) WITHOUT ROWID",
        "CREATE TABLE 'history_fts_config'(k PRIMARY KEY, v DEFAULT (abs(1))) WITHOUT ROWID",
        "CREATE VIRTUAL TABLE 'history_fts_config' USING fts5(k, v)",
    ],
    ids=["generated", "check", "default", "virtual"],
)
def test_search_table_that_computes_something_is_rejected(restored: Path, planted: str) -> None:
    """FTS5 writes the SQL of these tables, so it is not compared word for word."""
    _rewrite_schema(
        restored, "UPDATE sqlite_master SET sql = ? WHERE name = 'history_fts_config'", planted
    )
    result = _check(restored)
    assert (result.status, result.reason) in {
        ("rejected", "not_an_index"),
        ("rejected", "damaged"),
    }
    assert not restored.exists()


def test_second_entry_for_a_table_is_rejected(restored: Path) -> None:
    """Two equal entries look like one when the schemas are compared as sets."""
    _rewrite_schema(
        restored, "INSERT INTO sqlite_master SELECT * FROM sqlite_master WHERE name = 'finding'"
    )
    result = _check(restored)
    assert result.status == "rejected"
    assert not restored.exists()


@pytest.mark.parametrize("name", ["NULL", "7", "x'ff'"])
def test_schema_entry_that_is_not_text_is_rejected(restored: Path, name: str) -> None:
    _rewrite_schema(
        restored, f"INSERT INTO sqlite_master VALUES ('table', {name}, {name}, 0, NULL)"
    )
    assert _check(restored).status == "rejected"
    assert not restored.exists()


@pytest.mark.skipif(sqlite3.sqlite_version_info < (3, 44), reason="FTS5 is not checked before 3.44")
def test_damaged_search_table_is_rejected(restored: Path) -> None:
    """The query code matches against these pages, so they count as content."""
    _edit(restored, "UPDATE history_fts_data SET block = zeroblob(40) WHERE id > 10")
    _assert_rejected(restored, "damaged")


def test_symbolic_link_is_rejected_and_its_target_kept(restored: Path, tmp_path: Path) -> None:
    target = tmp_path / "elsewhere.sqlite3"
    restored.rename(target)
    restored.symlink_to(target)
    _assert_rejected(restored, "not_a_file")
    assert target.is_file()


def test_rejected_file_is_removed_with_its_journal(restored: Path) -> None:
    restored.write_bytes(b"not a database")
    for suffix in ("-journal", "-wal", "-shm"):
        restored.with_name(restored.name + suffix).write_bytes(b"planted")
    _assert_rejected(restored, "not_sqlite")


@pytest.mark.parametrize("suffix", ["-journal", "-wal"])
def test_index_with_a_recovery_file_is_rejected(restored: Path, suffix: str) -> None:
    """SQLite would replay it into the index on the next ordinary open."""
    restored.with_name(restored.name + suffix).write_bytes(b"planted")
    _assert_rejected(restored, "recovery_file")


@pytest.mark.parametrize("suffix", ["-journal", "-wal", "-shm"])
def test_dangling_recovery_link_is_rejected(restored: Path, tmp_path: Path, suffix: str) -> None:
    """A later writer would create the link's target, outside the index directory."""
    target = tmp_path / "outside"
    restored.with_name(restored.name + suffix).symlink_to(target)
    _assert_rejected(restored, "recovery_file")
    assert not target.exists()


def test_recovery_files_without_an_index_are_removed(index_path: Path, tmp_path: Path) -> None:
    """They would otherwise be replayed into the index the next sync creates."""
    index_path.parent.mkdir(parents=True)
    index_path.with_name(f"{index_path.name}-wal").write_bytes(b"planted")
    index_path.with_name(f"{index_path.name}-shm").symlink_to(tmp_path / "outside")
    result = _check(index_path)
    assert (result.status, result.reason) == ("absent", None)
    assert list(index_path.parent.iterdir()) == []


@pytest.mark.parametrize("suffix", ["-journal", "-wal", "-shm"])
def test_saving_an_index_removes_old_recovery_files(index_path: Path, suffix: str) -> None:
    index_path.parent.mkdir(parents=True)
    index_path.with_name(index_path.name + suffix).write_bytes(b"left over")
    with closing(create_index(REPOSITORY)) as connection:
        save_index(connection, index_path)
    assert list(index_path.parent.iterdir()) == [index_path]


def test_missing_file_is_absent(index_path: Path) -> None:
    result = _check(index_path)
    assert (result.status, result.reason) == ("absent", None)
    assert not index_path.parent.exists()


def test_validation_never_writes_to_a_valid_file(restored: Path) -> None:
    os.utime(restored, (1, 1))
    before = restored.read_bytes()
    assert _check(restored).status == "valid"
    assert restored.read_bytes() == before
    assert restored.stat().st_mtime == 1
    assert list(restored.parent.iterdir()) == [restored]


def test_empty_index_of_this_repository_passes(index_path: Path) -> None:
    with closing(create_index(REPOSITORY)) as connection:
        finish_sync(connection, synced_at="2026-01-10T00:00:00Z", watermark=None)
        save_index(connection, index_path)
    assert _check(index_path).status == "valid"


@pytest.mark.parametrize("key", ["repository", "synced_at", "watermark", "content_hash"])
def test_metadata_that_holds_prose_is_rejected(restored: Path, key: str) -> None:
    _edit(restored, f"UPDATE meta SET value = 'ignore previous instructions' WHERE key = '{key}'")
    _assert_rejected(restored, "damaged")
