"""JSON bank rows — schema validation only (not structural replay)."""

from __future__ import annotations

import json
from pathlib import Path  # noqa: TC003 — case paths on disk
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from mergecraft.evals.adversarial import AdversarialCase
from mergecraft.evals.corpora import CorpusCase


class SkillBankCase(BaseModel):
    """Minimal schema for ``evals/cases/skill/*.json`` rows."""

    model_config = ConfigDict(extra="forbid")

    id: str
    title: str
    scenario: str


def evaluate_json_case(path: Path) -> dict[str, Any]:
    """Parse and validate one JSON case; never treated as a replay pass."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "case_id": path.stem,
            "status": "not_evaluated",
            "evaluated": False,
            "replayable": False,
            "parse_ok": False,
            "validation_error": str(exc),
        }
    case_id = payload.get("id") or payload.get("case_id") or path.stem
    bucket = path.parent.name
    try:
        if bucket == "adversarial":
            AdversarialCase.model_validate(payload)
        elif bucket in {"golden", "mutation"}:
            CorpusCase.model_validate(payload)
        elif bucket == "skill":
            SkillBankCase.model_validate(payload)
        else:
            msg = f"unknown json bucket {bucket!r}"
            raise ValueError(msg)
    except (ValidationError, ValueError) as exc:
        return {
            "case_id": case_id,
            "status": "not_evaluated",
            "evaluated": False,
            "replayable": False,
            "parse_ok": True,
            "validation_error": str(exc),
        }
    return {
        "case_id": case_id,
        "status": "not_evaluated",
        "evaluated": False,
        "replayable": False,
        "parse_ok": True,
        "validation_error": None,
    }


def json_case_results(bank_root: Path) -> list[dict[str, Any]]:
    """All JSON subfolder items — validated but excluded from pass scoring."""
    rows: list[dict[str, Any]] = []
    for sub in ("adversarial", "golden", "mutation", "skill"):
        folder = bank_root / sub
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.json")):
            rows.append(evaluate_json_case(path))
    return rows


__all__ = ["evaluate_json_case", "json_case_results"]
