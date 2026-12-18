"""JSONL trace loading shared by the tracing helpers."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from mergecraft.tracing.trace_jsonl import (
    default_trace_dir,
    load_trace_jsonl_events,
    session_ids_in_trace_order,
)

if TYPE_CHECKING:
    import pytest


def test_default_trace_dir_reads_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Happy: ``default_trace_dir`` honors ``MERGECRAFT_TRACE_DIR``."""
    target = tmp_path / "custom-traces"
    monkeypatch.setenv("MERGECRAFT_TRACE_DIR", str(target))
    assert default_trace_dir() == target


def test_default_trace_dir_falls_back_to_mergecraft_traces(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Edge: unset env uses ``.mergecraft/traces``."""
    monkeypatch.delenv("MERGECRAFT_TRACE_DIR", raising=False)
    assert default_trace_dir() == Path(".mergecraft/traces")


def test_load_trace_jsonl_events_skips_malformed_lines(tmp_path: Path) -> None:
    """Edge: malformed JSONL lines are skipped; valid objects are kept."""
    trace_dir = tmp_path / "traces"
    trace_dir.mkdir()
    (trace_dir / "run.jsonl").write_text(
        '{"session_id":"ok","kind":"span"}\nnot-json\n{"session_id":"two"}\n',
        encoding="utf-8",
    )
    events = load_trace_jsonl_events(trace_dir)
    assert [event.get("session_id") for event in events] == ["ok", "two"]


def test_load_trace_jsonl_events_missing_dir_returns_empty(tmp_path: Path) -> None:
    """Edge: a missing trace directory is an empty list, not OSError."""
    assert load_trace_jsonl_events(tmp_path / "missing-traces") == []


def test_session_ids_order_by_timestamp_not_lexicographic_ids() -> None:
    """Unit: non-monotonic session ids default to chronological, not string sort."""
    events = [
        {"session_id": "aaa", "ts_start_ns": 200},
        {"session_id": "zzz", "ts_start_ns": 100},
    ]
    assert session_ids_in_trace_order(events) == ["zzz", "aaa"]
