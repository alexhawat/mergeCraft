"""Recorded findings for model-free replay."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path


def load_stub_findings(
    stub_dir: Path,
    case_id: str,
    *,
    repeat_index: int,
) -> list[dict[str, Any]]:
    specific = stub_dir / f"{case_id}-repeat-{repeat_index}.json"
    generic = stub_dir / f"{case_id}.json"
    path = specific if specific.is_file() else generic
    if not path.is_file():
        return []
    payload = json.loads(path.read_text(encoding="utf-8"))
    rows = payload.get("findings", []) if isinstance(payload, dict) else []
    return [row for row in rows if isinstance(row, dict)]


__all__ = ["load_stub_findings"]
