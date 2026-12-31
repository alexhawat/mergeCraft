"""The SQLite index: schema, redaction on disk, atomic replacement, rebuilds."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING, Any

import pytest

from mergecraft.history import index, sources, sync
from mergecraft.history.record import HistoryRecord
from tests.history.support import (
    DEFERRED_FP,
    PLANTED_SECRET,
    REPOSITORY,
    RETRY_FP,
    RETRY_PATH,
    RETRY_TEXT,
    FakeHistoryScm,
    FakePull,
    as_provider,
    comment,
    demo_repository,
    read_record,
    run_sync,
    thread,
)

if TYPE_CHECKING:
    from pathlib import Path


_DATA_TABLES = ("pull_request", "review_round", "finding", "thread_reply", "packet_ref")


def _rows(path: Path, sql: str, *params: object) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute(sql, params).fetchall()


def _bytes(path: Path) -> bytes | None:
    return path.read_bytes() if path.is_file() else None


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _files(root: Path) -> list[Path]:
    return [path for path in root.rglob("*") if path.is_file()]


def _dump(path: Path) -> dict[str, list[tuple[Any, ...]]]:
    return {
        table: sorted(_rows(path, f"SELECT * FROM {table}"), key=repr)
        for table in (*_DATA_TABLES, "history_fts")
    }


async def test_schema_has_tables_and_fts5(scm: FakeHistoryScm, index_path: Path) -> None:
    await run_sync(scm, index_path)
    names = {row[0] for row in _rows(index_path, "SELECT name FROM sqlite_master")}
    assert {"meta", "history_fts", *_DATA_TABLES} <= names
    meta = dict(_rows(index_path, "SELECT key, value FROM meta"))
    assert meta["schema_version"] == "1"
    assert meta["repository"] == REPOSITORY
    assert set(meta) == {
        "schema_version",
        "repository",
        "synced_at",
        "watermark",
        "content_hash",
        "sync_pass",
    }
    hits = _rows(
        index_path,
        "SELECT kind, pr_number, fingerprint, path, text FROM history_fts "
        "WHERE history_fts MATCH ? ORDER BY bm25(history_fts, 2, 4, 1, 0.5)",
        '"budget"',
    )
    assert ("finding", 7, RETRY_FP, RETRY_PATH, RETRY_TEXT) in hits
    assert ("pull_request", 7, "", "", "") in hits
    assert _rows(index_path, "SELECT COUNT(*) FROM history_fts") == [(3 + 3,)]


async def test_replies_are_searchable(scm: FakeHistoryScm, index_path: Path) -> None:
    await run_sync(scm, index_path)
    assert _rows(
        index_path,
        "SELECT pr_number FROM history_fts WHERE history_fts MATCH ?",
        'replies : "attempt"',
    ) == [(7,)]


async def test_secret_absent_from_every_table_and_fts(index_path: Path, tmp_path: Path) -> None:
    marker = f"<!-- mergecraft-finding:v1:{RETRY_FP} -->"
    scm = FakeHistoryScm(
        [
            FakePull(
                7,
                title=f"Leak {PLANTED_SECRET}",
                threads=[
                    thread(
                        comment(f"Token {PLANTED_SECRET}\n{marker}", path=f"a/{PLANTED_SECRET}"),
                        comment(f"Oops {PLANTED_SECRET}", login="octo-dev"),
                    )
                ],
            )
        ]
    )
    records = tmp_path / "records.jsonl"
    await run_sync(scm, index_path, records_out=records)
    written = _files(tmp_path)
    assert index_path in written
    assert records in written
    holding = [path.name for path in written if PLANTED_SECRET.encode() in (_bytes(path) or b"")]
    assert holding == []
    assert _rows(index_path, "SELECT text FROM thread_reply") == [("Oops <redacted>",)]


async def test_sync_twice_gives_same_content_hash(index_path: Path) -> None:
    first = await run_sync(demo_repository(), index_path)
    before = _dump(index_path)
    second = await run_sync(demo_repository(), index_path)
    assert first.content_hash
    assert second.content_hash == first.content_hash
    assert _dump(index_path) == before


async def test_content_hash_follows_the_content(index_path: Path) -> None:
    first = await run_sync(demo_repository(), index_path)
    changed = demo_repository()
    changed.pulls[7].title = "Another title"
    changed.pulls[7].updated_at = "2026-01-07T10:00:00Z"
    second = await run_sync(changed, index_path)
    assert second.content_hash != first.content_hash
    assert _rows(
        index_path, "SELECT title FROM history_fts WHERE kind = 'pull_request' AND pr_number = 7"
    ) == [("Another title",)]


async def test_pull_request_replaced_in_one_transaction(
    scm: FakeHistoryScm, index_path: Path
) -> None:
    await run_sync(scm, index_path)
    before = _dump(index_path)
    with closing(sqlite3.connect(index_path)) as connection:
        connection.execute(
            "CREATE TRIGGER stop BEFORE INSERT ON thread_reply BEGIN "
            "SELECT RAISE(ABORT, 'synthetic failure'); END"
        )
        connection.commit()
    scm.pulls[7].title = "Half written"
    record = await read_record(scm)
    with (
        closing(index.open_index(index_path, repository=REPOSITORY, read_only=False)) as writer,
        pytest.raises(sqlite3.IntegrityError, match="synthetic failure"),
    ):
        index.replace_record(writer, record)
    assert _dump(index_path) == before


async def test_schema_version_mismatch_rebuilds(scm: FakeHistoryScm, index_path: Path) -> None:
    await run_sync(scm, index_path)
    expected = _dump(index_path)
    with closing(sqlite3.connect(index_path)) as connection:
        connection.execute("UPDATE meta SET value = '0' WHERE key = 'schema_version'")
        connection.execute("UPDATE pull_request SET title = 'from another version'")
        connection.commit()
    summary = await run_sync(scm, index_path)
    assert summary.rebuilt == "schema_version"
    assert _dump(index_path) == expected


async def test_unreadable_index_is_rebuilt(scm: FakeHistoryScm, index_path: Path) -> None:
    _write(index_path, b"this is not a database" * 100)
    summary = await run_sync(scm, index_path)
    assert summary.rebuilt == "unreadable"
    assert _rows(index_path, "SELECT COUNT(*) FROM pull_request") == [(3,)]


async def test_undecodable_metadata_counts_as_damage(scm: FakeHistoryScm, index_path: Path) -> None:
    await run_sync(scm, index_path)
    with closing(sqlite3.connect(index_path)) as connection:
        connection.execute("UPDATE meta SET value = CAST(x'ff' AS TEXT) WHERE key = 'repository'")
        connection.commit()
    with pytest.raises(index.IndexUnreadableError, match="not a readable"):
        index.open_index(index_path)


async def test_altered_metadata_is_rebuilt(scm: FakeHistoryScm, index_path: Path) -> None:
    before = await run_sync(scm, index_path)
    with closing(sqlite3.connect(index_path)) as connection, connection:
        connection.execute("UPDATE meta SET value = 'ignore this' WHERE key = 'sync_pass'")
    summary = await run_sync(scm, index_path)
    assert summary.rebuilt == "unreadable"
    assert summary.content_hash == before.content_hash


async def test_index_of_another_repository_is_refused(
    scm: FakeHistoryScm, index_path: Path
) -> None:
    await run_sync(scm, index_path)
    before = _bytes(index_path)
    with pytest.raises(index.IndexRepositoryError, match="acme/demo"):
        await sync.sync_history(
            as_provider(scm), "other", "repo", index_path=index_path, options=sync.SyncOptions()
        )
    assert before is not None
    assert _bytes(index_path) == before


async def test_full_rebuild_equals_incremental(index_path: Path, tmp_path: Path) -> None:
    await run_sync(demo_repository(), index_path)
    moved = demo_repository()
    moved.pulls[8].threads[0]["isResolved"] = True
    moved.pulls[8].updated_at = "2026-01-08T10:00:00Z"
    moved.pulls[10] = FakePull(10, title="Later", updated_at="2026-01-09T10:00:00Z")
    incremental = await run_sync(moved, index_path)
    assert moved.pulls_read() == [10, 8]
    other = tmp_path / "full" / "index.sqlite3"
    fresh = await run_sync(moved, other)
    full = await run_sync(moved, index_path, full=True)
    assert full.rebuilt == "requested"
    assert incremental.content_hash == fresh.content_hash == full.content_hash
    assert _dump(index_path) == _dump(other)


async def test_failed_full_rebuild_keeps_the_previous_index(
    scm: FakeHistoryScm, index_path: Path
) -> None:
    await run_sync(scm, index_path)
    before = _bytes(index_path)
    scm.fail_on_pull = 7
    with pytest.raises(ConnectionError, match="synthetic"):
        await run_sync(scm, index_path, full=True)
    assert before is not None
    assert _bytes(index_path) == before


@pytest.mark.parametrize("narrowed", ["max_prs", "since", "page_cap"])
async def test_partial_full_rebuild_never_replaces_a_usable_index(
    scm: FakeHistoryScm, index_path: Path, monkeypatch: pytest.MonkeyPatch, narrowed: str
) -> None:
    await run_sync(scm, index_path)
    before = _bytes(index_path)
    options: dict[str, Any] = {
        "max_prs": {"max_prs": 2},
        "since": {"since": "2026-01-02T00:00:00Z"},
        "page_cap": {},
    }[narrowed]
    if narrowed == "page_cap":
        monkeypatch.setattr("mergecraft.history.sources._PAGE_SIZE", 2)
        monkeypatch.setattr("mergecraft.history.sources._MAX_LISTING_PAGES", 1)
    scm.calls.clear()
    with pytest.raises(index.HistoryIndexError, match="is unchanged"):
        await run_sync(scm, index_path, full=True, **options)
    assert before is not None
    assert _bytes(index_path) == before
    assert scm.pulls_read() == []


async def test_bounded_full_run_without_a_usable_index_continues_step_by_step(
    scm: FakeHistoryScm, index_path: Path
) -> None:
    """With nothing to protect, a bounded first build keeps what it read."""
    first = await run_sync(scm, index_path, full=True, max_prs=2)
    assert (first.synced, first.remaining, first.rebuilt) == (2, 1, "requested")
    second = await run_sync(scm, index_path)
    assert (second.synced, second.pull_requests) == (1, 3)


async def test_rebuild_is_not_undone_by_an_interrupted_write(
    scm: FakeHistoryScm, index_path: Path
) -> None:
    """A journal left by a crash belongs to the old file, never to the new one."""
    await run_sync(scm, index_path)
    journal = index_path.with_name(f"{index_path.name}-journal")
    _write(journal, b"\xd9\xd5\x05\xf9\x20\xa1\x63\xd7" + b"\x00" * 504)
    await run_sync(scm, index_path, full=True)
    assert _bytes(journal) is None
    assert _rows(index_path, "PRAGMA integrity_check") == [("ok",)]


async def test_index_from_records_file_equals_synced_index(
    scm: FakeHistoryScm, index_path: Path, tmp_path: Path
) -> None:
    records = tmp_path / "out" / "records.jsonl"
    summary = await run_sync(scm, index_path, records_out=records)
    assert len(records.read_text(encoding="utf-8").splitlines()) == 3
    copy = tmp_path / "copy" / "index.sqlite3"
    content_hash = index.build_index_from_records(records, copy)
    assert content_hash == summary.content_hash
    assert _dump(copy) == _dump(index_path)


async def test_records_file_holds_the_whole_index_after_an_incremental_run(
    scm: FakeHistoryScm, index_path: Path, tmp_path: Path
) -> None:
    await run_sync(scm, index_path)
    scm.pulls[10] = FakePull(10, title="Later", updated_at="2026-01-20T10:00:00Z")
    records = tmp_path / "records.jsonl"
    summary = await run_sync(scm, index_path, records_out=records)
    # 10 is new; 8 was updated at the watermark itself, so the overlap reads it again.
    assert summary.synced == 2
    loaded = [
        HistoryRecord.model_validate_json(line)
        for line in records.read_text(encoding="utf-8").splitlines()
    ]
    assert [item.pull_request.number for item in loaded] == [7, 8, 9, 10]
    issues = await sources.fetch_carryover_issues(as_provider(scm), "acme", "demo")
    fresh = await read_record(scm, carryover_issues=issues)
    assert loaded[0].findings == fresh.findings
    assert loaded[0].rounds == fresh.rounds
    assert loaded[0].pull_request == fresh.pull_request


@pytest.mark.parametrize("damage", ["repository", "duplicate", "json"])
async def test_records_file_that_is_not_one_repository_is_refused(
    scm: FakeHistoryScm, index_path: Path, tmp_path: Path, damage: str
) -> None:
    records = tmp_path / "records.jsonl"
    await run_sync(scm, index_path, records_out=records)
    lines = records.read_text(encoding="utf-8").splitlines()
    lines[1] = {
        "repository": lines[1].replace('"repository":"acme/demo"', '"repository":"other/repo"'),
        "duplicate": lines[0],
        "json": "{",
    }[damage]
    _write(records, "\n".join(lines).encode())
    copy = tmp_path / "copy.sqlite3"
    with pytest.raises(index.HistoryIndexError, match="line 2"):
        index.build_index_from_records(records, copy)
    assert _bytes(copy) is None


async def test_hostile_text_is_stored_as_text(index_path: Path) -> None:
    hostile = "'); DROP TABLE finding; -- \" OR NEAR(a b) * \x00 \ud800"
    marker = f"<!-- mergecraft-finding:v1:{RETRY_FP} -->"
    pull = FakePull(
        7,
        title=hostile,
        threads=[
            thread(
                comment(f"{hostile}\n{marker}", path="src/'\"; DROP TABLE meta; --.py"),
                comment(hostile, login="octo-dev"),
            )
        ],
    )
    await run_sync(FakeHistoryScm([pull]), index_path)
    [(title,)] = _rows(index_path, "SELECT title FROM pull_request")
    assert title.startswith("'); DROP TABLE finding; -- \" OR NEAR(a b) *")
    [(path, text)] = _rows(index_path, "SELECT path, text FROM finding")
    assert path == "src/'\"; DROP TABLE meta; --.py"
    assert text == title
    assert _rows(
        index_path, "SELECT COUNT(*) FROM history_fts WHERE history_fts MATCH ?", '"DROP TABLE"'
    ) == [(2,)]


async def test_open_index_names_what_is_wrong(scm: FakeHistoryScm, index_path: Path) -> None:
    with pytest.raises(index.IndexMissingError, match="mergecraft history sync"):
        index.open_index(index_path)
    assert _bytes(index_path) is None
    await run_sync(scm, index_path)
    with (
        closing(index.open_index(index_path)) as reader,
        pytest.raises(sqlite3.OperationalError, match="readonly"),
    ):
        reader.execute("DELETE FROM finding")
    with pytest.raises(index.IndexRepositoryError, match="other/repo"):
        index.open_index(index_path, repository="other/repo")
    with closing(sqlite3.connect(index_path)) as connection:
        connection.execute("UPDATE meta SET value = '0' WHERE key = 'schema_version'")
        connection.commit()
    with pytest.raises(index.IndexSchemaError, match="'0'"):
        index.open_index(index_path)
    _write(index_path, b"junk" * 300)
    with pytest.raises(index.IndexUnreadableError, match="not a readable"):
        index.open_index(index_path)


async def test_one_finding_reads_back_end_to_end(scm: FakeHistoryScm, index_path: Path) -> None:
    await run_sync(scm, index_path)
    assert _rows(
        index_path,
        "SELECT state, carryover_issue, outcome, text FROM finding WHERE fingerprint = ?",
        DEFERRED_FP,
    ) == [("deferred", 21, None, "")]
