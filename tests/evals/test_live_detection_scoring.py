"""Scoring math for live detection eval."""

from __future__ import annotations

from mergecraft.evals.live_detection.confidence import wilson_interval
from mergecraft.evals.live_detection.schema import BugLocation, DetectionCaseRecord
from mergecraft.evals.live_detection.scoring import (
    RepeatRunMetrics,
    aggregate_repeats,
    hit_within_tolerance,
    score_detection_cases,
)
from mergecraft.evals.scoring import ReportedFinding


def _bug_case() -> DetectionCaseRecord:
    return DetectionCaseRecord(
        case_id="ld-bug-1",
        kind="bug",
        repo="r/r",
        pr_number=1,
        merge_sha="a" * 40,
        fix_or_revert_sha="b" * 40,
        locations=[BugLocation(path="src/a.py", start_line=10, end_line=12)],
        human_confirmed=False,
    )


def _clean_case() -> DetectionCaseRecord:
    return DetectionCaseRecord(
        case_id="ld-clean-1",
        kind="clean",
        repo="r/r",
        pr_number=2,
        merge_sha="c" * 40,
        human_confirmed=False,
    )


def test_hit_within_tolerance_respects_slack() -> None:
    finding = ReportedFinding(
        path="src/a.py",
        start_line=14,
        end_line=14,
        message="",
        severity="Critical",
        category="Functional Correctness",
    )
    assert hit_within_tolerance(
        finding, path="src/a.py", start_line=10, end_line=12, slack=3
    )
    assert not hit_within_tolerance(
        finding, path="src/a.py", start_line=10, end_line=12, slack=1
    )


def test_recall_and_clean_fp_counts() -> None:
    cases = [_bug_case(), _clean_case()]
    findings = {
        "ld-bug-1": [
            {
                "path": "src/a.py",
                "start_line": 10,
                "end_line": 10,
                "severity": "Critical",
                "category": "Functional Correctness",
            }
        ],
        "ld-clean-1": [
            {
                "path": "other.py",
                "start_line": 1,
                "end_line": 1,
                "severity": "Major",
                "category": "Functional Correctness",
            }
        ],
    }
    suite = score_detection_cases(
        cases,
        findings,
        line_slack=3,
        mode="stub",
        pipeline_test_only=True,
    )
    assert suite.recall == 1.0
    assert suite.false_positives_on_clean == 1
    assert suite.clean_case_fp_rate == 1.0


def test_wilson_and_aggregate_spread() -> None:
    cases = [_bug_case()]
    hit = score_detection_cases(
        cases,
        {
            "ld-bug-1": [
                {
                    "path": "src/a.py",
                    "start_line": 11,
                    "end_line": 11,
                    "severity": "Critical",
                    "category": "Functional Correctness",
                }
            ]
        },
        line_slack=3,
        mode="stub",
        pipeline_test_only=True,
    )
    miss = score_detection_cases(cases, {"ld-bug-1": []}, line_slack=3, mode="stub", pipeline_test_only=True)
    report = aggregate_repeats(
        (
            RepeatRunMetrics(1, hit),
            RepeatRunMetrics(2, miss),
        ),
        line_slack=3,
        mode="stub",
        model_pin="stub",
        config_pin="stub",
    )
    assert report.recall == 0.5
    lo, hi = wilson_interval(1, 2)
    assert report.recall_wilson_95 == (lo, hi)
    assert report.recall_run_stdev is not None
