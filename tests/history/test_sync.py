"""Incremental sync: reads only, watermark, overlap, bound and resumption."""

from __future__ import annotations

import multiprocessing
import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING

import pytest

from mergecraft.history.sync import writer_lock
from tests.history.support import (
    RETRY_FP,
    FakeHistoryScm,
    FakePull,
    run_sync,
    write_packet,
)

if TYPE_CHECKING:
    from pathlib import Path


def _day(day: int, hour: int = 0) -> str:
    return f"2026-02-{day:02d}T{hour:02d}:00:00Z"


def _many(count: int) -> FakeHistoryScm:
    return FakeHistoryScm([FakePull(n, updated_at=_day(n)) for n in range(1, count + 1)])


async def test_sync_makes_only_read_calls(scm: FakeHistoryScm, index_path: Path) -> None:
    summary = await run_sync(scm, index_path)
    assert summary.synced == 3
    assert {name for name, _ in scm.calls} == {
        "list_issues",
        "get_pull",
        "list_check_runs_for_ref",
        "list_reviews",
        "graphql",
    }
    assert scm.pulls_read() == [8, 7, 9]
    for name in ("post", "patch", "put", "delete", "create_issue", "update_pull", "request"):
        with pytest.raises(AssertionError, match=name):
            getattr(scm, name)


async def test_incremental_stops_at_watermark_minus_overlap(index_path: Path) -> None:
    scm = _many(20)
    first = await run_sync(scm, index_path)
    assert first.watermark == _day(20)
    scm.pulls[21] = FakePull(21, updated_at=_day(21))
    scm.calls.clear()
    second = await run_sync(scm, index_path)
    # 21 is new; 20 and 19 lie within one day of the watermark and are read again.
    assert scm.pulls_read() == [21, 20, 19]
    listing = next(arg for name, arg in scm.calls if name == "list_issues" and "since" in arg)
    assert listing["since"] == _day(19)
    assert (second.synced, second.remaining, second.watermark) == (3, 0, _day(21))


async def test_change_made_inside_the_overlap_is_picked_up(index_path: Path) -> None:
    scm = _many(3)
    await run_sync(scm, index_path)
    scm.pulls[2].title = "Edited without a new timestamp"
    await run_sync(scm, index_path)
    with closing(sqlite3.connect(index_path)) as connection:
        [(title,)] = connection.execute("SELECT title FROM pull_request WHERE number = 2")
    assert title == "Edited without a new timestamp"


async def test_max_prs_bound_reports_remaining(index_path: Path) -> None:
    """A bounded run leaves the rest for the next one instead of losing it."""
    scm = _many(7)
    first = await run_sync(scm, index_path, max_prs=3)
    assert (first.synced, first.remaining, first.watermark) == (3, 4, None)
    assert scm.pulls_read() == [7, 6, 5]
    scm.calls.clear()
    second = await run_sync(scm, index_path, max_prs=3)
    assert scm.pulls_read() == [4, 3, 2]
    assert (second.remaining, second.watermark) == (1, None)
    third = await run_sync(scm, index_path, max_prs=3)
    assert (third.synced, third.remaining, third.watermark) == (1, 0, _day(7))
    assert third.pull_requests == 7


async def test_overlap_never_starves_and_is_never_dropped(index_path: Path) -> None:
    """New work goes first; the overlap follows, and holds the watermark until it is read."""
    scm = FakeHistoryScm([FakePull(n, updated_at=_day(1, n)) for n in range(1, 6)])
    await run_sync(scm, index_path)
    scm.pulls[6] = FakePull(6, updated_at=_day(1, 6))
    scm.calls.clear()
    runs = [await run_sync(scm, index_path, max_prs=2) for _ in range(3)]
    assert scm.pulls_read() == [6, 5, 4, 3, 2, 1]
    assert [run.remaining for run in runs] == [4, 2, 0]
    assert [run.watermark for run in runs] == [_day(1, 5), _day(1, 5), _day(1, 6)]
    scm.calls.clear()
    # The pass is over, so the next run starts the overlap again.
    again = await run_sync(scm, index_path, max_prs=2)
    assert scm.pulls_read() == [6, 5]
    assert again.watermark == _day(1, 6)


async def test_bounded_since_reaches_everything_when_run_again(index_path: Path) -> None:
    scm = _many(6)
    await run_sync(scm, index_path)
    scm.calls.clear()
    runs = [await run_sync(scm, index_path, since=_day(1), max_prs=2) for _ in range(3)]
    assert scm.pulls_read() == [6, 5, 4, 3, 2, 1]
    assert [run.remaining for run in runs] == [4, 2, 0]


async def test_plain_run_between_bounded_since_runs_does_not_restart_them(
    index_path: Path,
) -> None:
    scm = _many(6)
    await run_sync(scm, index_path)
    await run_sync(scm, index_path, since=_day(1), max_prs=2)
    await run_sync(scm, index_path)
    scm.calls.clear()
    await run_sync(scm, index_path, since=_day(1), max_prs=4)
    assert scm.pulls_read() == [4, 3, 2, 1]


async def test_since_inside_the_overlap_does_not_drop_its_older_part(index_path: Path) -> None:
    scm = FakeHistoryScm([FakePull(n, updated_at=_day(1, n)) for n in range(1, 6)])
    await run_sync(scm, index_path)
    scm.pulls[6] = FakePull(6, updated_at=_day(1, 6))
    summary = await run_sync(scm, index_path, since=_day(1, 4))
    assert summary.watermark == _day(1, 5)


async def test_interrupted_run_keeps_what_it_read(index_path: Path) -> None:
    scm = _many(4)
    scm.fail_on_pull = 2
    with pytest.raises(ConnectionError, match="synthetic"):
        await run_sync(scm, index_path)
    scm.fail_on_pull = None
    scm.calls.clear()
    summary = await run_sync(scm, index_path)
    assert scm.pulls_read() == [2, 1]
    assert summary.pull_requests == 4
    assert summary.watermark == _day(4)


async def test_named_pull_requests_are_read_without_moving_the_watermark(
    index_path: Path,
) -> None:
    scm = _many(5)
    first = await run_sync(scm, index_path, pulls=(2,))
    assert scm.pulls_read() == [2]
    assert (first.synced, first.watermark, first.pull_requests) == (1, None, 1)
    full = await run_sync(scm, index_path)
    assert full.pull_requests == 5


async def test_since_limits_the_listing_and_keeps_older_work_pending(index_path: Path) -> None:
    scm = _many(5)
    first = await run_sync(scm, index_path, since=_day(4))
    assert scm.pulls_read() == [5, 4]
    assert first.watermark is None
    scm.calls.clear()
    second = await run_sync(scm, index_path)
    assert scm.pulls_read() == [3, 2, 1]
    assert second.watermark == _day(5)


async def test_since_reads_again_what_changed_without_a_timestamp(index_path: Path) -> None:
    scm = _many(9)
    await run_sync(scm, index_path)
    scm.calls.clear()
    summary = await run_sync(scm, index_path, since=_day(3))
    assert scm.pulls_read() == [9, 8, 7, 6, 5, 4, 3]
    assert summary.watermark == _day(9)


async def test_listing_cut_short_never_moves_the_watermark(
    index_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("mergecraft.history.sources._PAGE_SIZE", 2)
    monkeypatch.setattr("mergecraft.history.sources._MAX_LISTING_PAGES", 2)
    summary = await run_sync(_many(6), index_path)
    assert summary.listing_incomplete is True
    assert (summary.synced, summary.watermark) == (4, None)


async def test_incomplete_record_is_reported(scm: FakeHistoryScm, index_path: Path) -> None:
    scm.pulls[8].threads_total = 500
    summary = await run_sync(scm, index_path)
    assert summary.incomplete == [8]
    with closing(sqlite3.connect(index_path)) as connection:
        rows = connection.execute("SELECT number, incomplete FROM pull_request ORDER BY number")
        assert rows.fetchall() == [(7, 0), (8, 1), (9, 0)]


async def test_packets_directory_fills_the_index(
    scm: FakeHistoryScm, index_path: Path, tmp_path: Path
) -> None:
    write_packet(tmp_path / "packets")
    await run_sync(scm, index_path, packets_dir=tmp_path / "packets")
    with closing(sqlite3.connect(index_path)) as connection:
        [(severity,)] = connection.execute(
            "SELECT severity FROM finding WHERE fingerprint = ?", (RETRY_FP,)
        )
        [(source,)] = connection.execute("SELECT source FROM packet_ref")
    assert severity == "Major"
    assert source == "acme-demo-7-merge-evidence-packet.json"


def _try_lock(path: str, queue: multiprocessing.Queue[bool]) -> None:
    import fcntl
    from pathlib import Path

    with Path(path).open("a+b") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            queue.put(True)
        else:
            queue.put(False)


async def test_only_one_writer_at_a_time(index_path: Path) -> None:
    context = multiprocessing.get_context("spawn")
    queue: multiprocessing.Queue[bool] = context.Queue()
    with writer_lock(index_path) as lock_path:
        process = context.Process(target=_try_lock, args=(str(lock_path), queue))
        process.start()
        assert queue.get(timeout=60) is True
        process.join(timeout=60)
