"""Load and list detection cases under ``evals/live_detection/cases``."""

from __future__ import annotations

from pathlib import Path
from typing import Final

from mergecraft.evals.live_detection.schema import DetectionCaseRecord, load_case_file

DEFAULT_CASES_DIR: Final[Path] = Path("evals/live_detection/cases")


def list_detection_cases(cases_dir: Path | None = None) -> list[DetectionCaseRecord]:
    root = cases_dir if cases_dir is not None else DEFAULT_CASES_DIR
    if not root.is_dir():
        return []
    cases: list[DetectionCaseRecord] = []
    for path in sorted(root.glob("*.yaml")):
        cases.append(load_case_file(path))
    return cases


__all__ = ["DEFAULT_CASES_DIR", "list_detection_cases"]
