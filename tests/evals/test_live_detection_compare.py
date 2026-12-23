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


def _empty_report() -> DetectionScoringReport:
    from mergecraft.evals.live_detection.scoring import (
        RepeatRunMetrics,
        aggregate_repeats,
        score_detection_cases,
    )

    suite = score_detection_cases([], {}, line_slack=3, mode="stub", pipeline_test_only=True)
    return aggregate_repeats(
        (RepeatRunMetrics(1, suite),),
        line_slack=3,
        mode="stub",
        model_pin="stub",
        config_pin="stub",
    )


@pytest.mark.xfail(reason="green after W3: compare fails closed on no data", strict=True)
def test_compare_fails_closed_when_a_rate_has_no_data() -> None:
    empty = _empty_report()
    error: str | None = None
    verdict = None
    try:
        verdict = compare_against_baseline(
            baseline_runs=(empty, _report(0.5, 0.1)),
            candidate=_report(0.7, 0.1),
        )
    except (TypeError, ValueError, AttributeError) as exc:
        error = repr(exc)
    assert error is None, error
    assert verdict is not None
    assert not verdict.accepted
    assert "no data" in verdict.reason.lower()
