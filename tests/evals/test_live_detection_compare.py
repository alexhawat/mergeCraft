"""Compare gate for single learnings changes."""

from __future__ import annotations

from pathlib import Path

import pytest

from mergecraft.evals.live_detection.compare import (
    CompareRefused,
    assert_single_learnings_change,
    compare_against_baseline,
    measure_noise_floor,
)
from mergecraft.evals.live_detection.scoring import DetectionScoringReport


def _report(recall: float, fp: float) -> DetectionScoringReport:
    return DetectionScoringReport(
        mode="stub",
        line_slack=3,
        repeats=1,
        per_repeat=(),
        recall=recall,
        recall_wilson_95=(recall, recall),
        clean_fp_rate=fp,
        clean_fp_bootstrap_95=(fp, fp),
        false_positives_on_clean=0,
        recall_run_stdev=None,
        model_pin="stub",
        config_pin="stub",
    )


def test_refuses_multiple_learnings_hunks(tmp_path: Path) -> None:
    base = tmp_path / "base.md"
    cand = tmp_path / "cand.md"
    base.write_text("top\n" + ("padding\n" * 30) + "bottom\n", encoding="utf-8")
    cand.write_text("TOP\n" + ("padding\n" * 30) + "BOTTOM\n", encoding="utf-8")
    with pytest.raises(CompareRefused):
        assert_single_learnings_change(base, cand)


def test_rejects_clean_fp_regression() -> None:
    verdict = compare_against_baseline(
        baseline_runs=(_report(0.5, 0.1), _report(0.52, 0.11)),
        candidate=_report(0.7, 0.2),
    )
    assert not verdict.accepted
    assert "false positives rose" in verdict.reason


def test_noise_floor_and_acceptance() -> None:
    floor = measure_noise_floor((_report(0.5, 0.1), _report(0.52, 0.11)))
    verdict = compare_against_baseline(
        baseline_runs=(_report(0.5, 0.1), _report(0.52, 0.11)),
        candidate=_report(0.7, 0.1),
    )
    assert verdict.accepted
    assert floor.recall_stdev >= 0.0
