"""Append-only control log for bank uploads and experiment runs."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path  # noqa: TC003 — append log path
from typing import Any

from pydantic import BaseModel, ConfigDict


class ControlLogEntry(BaseModel):
    """One audited bank operation."""

    model_config = ConfigDict(extra="forbid")

    recorded_at: str
    action: str
    dataset_name: str
    item_count: int
    dry_run: bool
    details: dict[str, Any]


def append_control_log(
    path: Path,
    *,
    action: str,
    dataset_name: str,
    item_count: int,
    dry_run: bool,
    details: dict[str, Any] | None = None,
) -> ControlLogEntry:
    """Append one JSON line to the control log (creates parent dirs)."""
    entry = ControlLogEntry(
        recorded_at=datetime.now(tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        action=action,
        dataset_name=dataset_name,
        item_count=item_count,
        dry_run=dry_run,
        details=details or {},
    )
    if not dry_run:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry.model_dump(mode="json"), sort_keys=True) + "\n")
    return entry


__all__ = ["ControlLogEntry", "append_control_log"]
