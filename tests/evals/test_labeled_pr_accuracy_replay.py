"""Replay-mode pipeline test for the labeled PR accuracy harness."""

from __future__ import annotations

from evals.labeled_pr_accuracy.harness import run_replay
from evals.labeled_pr_accuracy.schema import load_corpus


def test_replay_corpus_perfect_pipeline_scores() -> None:
    """Hand-recorded outputs should score perfectly — pipeline validation only."""
    metrics = run_replay(load_corpus())
    assert metrics.pipeline_test_only is True
    assert metrics.total_cases == 20
    assert metrics.precision == 1.0
    assert metrics.recall == 1.0
    assert metrics.f1 == 1.0
    assert metrics.false_positives_on_clean == 0
    assert metrics.clean_case_fp_rate == 0.0
