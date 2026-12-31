"""Compare one learnings change against a noise floor."""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from mergecraft.evals.live_detection.scoring import DetectionScoringReport


class CompareRefused(RuntimeError):
    """Raised when a compare request violates single-change rules."""


@dataclass(frozen=True)
class NoiseFloor:
    recall_stdev: float | None
    clean_fp_stdev: float | None


@dataclass(frozen=True)
class CompareVerdict:
    accepted: bool
    reason: str
    noise_floor: NoiseFloor
    baseline_recall: float | None
    candidate_recall: float | None
    baseline_clean_fp: float | None
    candidate_clean_fp: float | None


def count_learnings_changes(baseline_text: str, candidate_text: str) -> int:
    import difflib

    diff = difflib.unified_diff(
        baseline_text.splitlines(keepends=True),
        candidate_text.splitlines(keepends=True),
        fromfile="baseline",
        tofile="candidate",
    )
    hunks = [line for line in diff if line.startswith("@@")]
    return len(hunks)


def assert_single_learnings_change(baseline: Path, candidate: Path) -> None:
    base = baseline.read_text(encoding="utf-8")
    cand = candidate.read_text(encoding="utf-8")
    hunks = count_learnings_changes(base, cand)
    if hunks != 1:
        msg = (
            f"compare refuses {hunks} learnings hunks; "
            "exactly one `.mergecraft` learnings change is required"
        )
        raise CompareRefused(msg)


def measure_noise_floor(
    baseline_runs: Sequence[DetectionScoringReport],
) -> NoiseFloor:
    if len(baseline_runs) < 2:
        msg = "noise floor requires two baseline runs without learnings changes"
        raise ValueError(msg)
    recalls = [row.recall for row in baseline_runs]
    fps = [row.clean_fp_rate for row in baseline_runs]

    def _stdev(values: list[float | None]) -> float | None:
        if any(value is None for value in values):
            return None
        numeric = [value for value in values if value is not None]
        return statistics.stdev(numeric) if len(numeric) > 1 else 0.0

    return NoiseFloor(recall_stdev=_stdev(recalls), clean_fp_stdev=_stdev(fps))


def compare_against_baseline(
    *,
    baseline_runs: Sequence[DetectionScoringReport],
    candidate: DetectionScoringReport,
) -> CompareVerdict:
    floor = measure_noise_floor(baseline_runs)

    def _mean_or_none(values: list[float | None]) -> float | None:
        if not values or any(value is None for value in values):
            return None
        return statistics.mean([value for value in values if value is not None])

    baseline_recall = _mean_or_none([row.recall for row in baseline_runs])
    baseline_fp = _mean_or_none([row.clean_fp_rate for row in baseline_runs])
    if (
        baseline_recall is None
        or baseline_fp is None
        or candidate.recall is None
        or candidate.clean_fp_rate is None
        or floor.recall_stdev is None
        or floor.clean_fp_stdev is None
    ):
        return CompareVerdict(
            accepted=False,
            reason="no data: recall or clean FP rate is missing; comparison refused",
            noise_floor=floor,
            baseline_recall=baseline_recall,
            candidate_recall=candidate.recall,
            baseline_clean_fp=baseline_fp,
            candidate_clean_fp=candidate.clean_fp_rate,
        )
    recall_gain = candidate.recall - baseline_recall
    fp_delta = candidate.clean_fp_rate - baseline_fp
    accepted = recall_gain > floor.recall_stdev and fp_delta <= 0.0
    if accepted:
        reason = "recall rose more than the noise floor without raising clean FP rate"
    elif recall_gain <= floor.recall_stdev:
        reason = "recall gain did not exceed the duplicated-baseline noise floor"
    else:
        reason = "clean PR false positives rose relative to the baseline"
    return CompareVerdict(
        accepted=accepted,
        reason=reason,
        noise_floor=floor,
        baseline_recall=baseline_recall,
        candidate_recall=candidate.recall,
        baseline_clean_fp=baseline_fp,
        candidate_clean_fp=candidate.clean_fp_rate,
    )


__all__ = [
    "CompareRefused",
    "CompareVerdict",
    "NoiseFloor",
    "assert_single_learnings_change",
    "compare_against_baseline",
    "count_learnings_changes",
    "measure_noise_floor",
]
