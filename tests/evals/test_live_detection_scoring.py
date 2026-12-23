"""Scoring math for live detection eval."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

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
        human_confirmed=True,
    )


def _clean_case() -> DetectionCaseRecord:
    return DetectionCaseRecord(
        case_id="ld-clean-1",
        kind="clean",
        repo="r/r",
        pr_number=2,
        merge_sha="c" * 40,
        human_confirmed=True,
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
    assert hit_within_tolerance(finding, path="src/a.py", start_line=10, end_line=12, slack=3)
    assert not hit_within_tolerance(finding, path="src/a.py", start_line=10, end_line=12, slack=1)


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
    miss = score_detection_cases(
        cases, {"ld-bug-1": []}, line_slack=3, mode="stub", pipeline_test_only=True
    )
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


def test_hit_within_tolerance_path_mismatch() -> None:
    finding = ReportedFinding(
        path="src/other.py",
        start_line=10,
        end_line=10,
        message="",
        severity="Critical",
        category="Functional Correctness",
    )
    assert not hit_within_tolerance(finding, path="src/a.py", start_line=10, end_line=12, slack=3)


def test_rows_without_line_numbers_are_skipped() -> None:
    cases = [_clean_case()]
    suite = score_detection_cases(
        cases,
        {"ld-clean-1": [{"path": "src/a.py"}]},
        line_slack=3,
        mode="stub",
        pipeline_test_only=True,
    )
    _, report = suite.per_case[0]
    assert report.total_reported == 0


def test_clean_fp_indicator_flags_unmatched_finding() -> None:
    cases = [_clean_case()]
    noisy = score_detection_cases(
        cases,
        {
            "ld-clean-1": [
                {
                    "path": "src/a.py",
                    "start_line": 3,
                    "end_line": 3,
                    "severity": "Minor",
                    "category": "Style",
                }
            ]
        },
        line_slack=3,
        mode="stub",
        pipeline_test_only=True,
    )
    report = aggregate_repeats(
        (RepeatRunMetrics(1, noisy),),
        line_slack=3,
        mode="stub",
        model_pin="stub",
        config_pin="stub",
    )
    assert report.false_positives_on_clean == 1
    assert report.clean_fp_rate == 1.0


def test_aggregate_repeats_requires_one_repeat() -> None:
    import pytest

    with pytest.raises(ValueError, match="at least one repeat"):
        aggregate_repeats((), line_slack=3, mode="stub", model_pin="m", config_pin="c")


@pytest.mark.xfail(reason="green after W3: no defect case has no recall", strict=True)
def test_no_defect_case_reports_no_data(tmp_path: Path) -> None:
    from mergecraft.evals.live_detection.results import write_run_results

    suite = score_detection_cases(
        [_clean_case()], {}, line_slack=3, mode="stub", pipeline_test_only=True
    )
    assert suite.recall is None
    report = aggregate_repeats(
        (RepeatRunMetrics(1, suite),),
        line_slack=3,
        mode="stub",
        model_pin="stub",
        config_pin="stub",
    )
    assert report.recall is None
    assert report.recall_wilson_95 is None
    assert report.clean_fp_rate == 0.0
    json_path, md_path = write_run_results(report, results_dir=tmp_path / "results")
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["report"]["recall"] is None
    assert payload["report"]["recall_wilson_95"] is None
    assert "recall: no data" in md_path.read_text(encoding="utf-8")


@pytest.mark.xfail(reason="green after W3: no clean case has no FP rate", strict=True)
def test_no_clean_case_reports_no_data(tmp_path: Path) -> None:
    from mergecraft.evals.live_detection.results import write_run_results

    suite = score_detection_cases(
        [_bug_case()], {}, line_slack=3, mode="stub", pipeline_test_only=True
    )
    assert suite.clean_case_fp_rate is None
    report = aggregate_repeats(
        (RepeatRunMetrics(1, suite),),
        line_slack=3,
        mode="stub",
        model_pin="stub",
        config_pin="stub",
    )
    assert report.clean_fp_rate is None
    assert report.clean_fp_bootstrap_95 is None
    assert report.recall == 0.0
    json_path, md_path = write_run_results(report, results_dir=tmp_path / "results")
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["report"]["clean_fp_rate"] is None
    assert payload["report"]["clean_fp_bootstrap_95"] is None
    assert "clean FP rate: no data" in md_path.read_text(encoding="utf-8")


@pytest.mark.xfail(reason="green after W3: no cases give null rates and intervals", strict=True)
def test_no_cases_reports_no_data(tmp_path: Path) -> None:
    from mergecraft.evals.live_detection.results import write_run_results

    suite = score_detection_cases([], {}, line_slack=3, mode="stub", pipeline_test_only=True)
    assert suite.recall is None
    assert suite.precision is None
    assert suite.f1 is None
    assert suite.clean_case_fp_rate is None
    report = aggregate_repeats(
        (RepeatRunMetrics(1, suite),),
        line_slack=3,
        mode="stub",
        model_pin="stub",
        config_pin="stub",
    )
    assert report.recall is None
    assert report.recall_wilson_95 is None
    assert report.clean_fp_rate is None
    assert report.clean_fp_bootstrap_95 is None
    json_path, md_path = write_run_results(report, results_dir=tmp_path / "results")
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    for key in ("recall", "recall_wilson_95", "clean_fp_rate", "clean_fp_bootstrap_95"):
        assert payload["report"][key] is None
    markdown = md_path.read_text(encoding="utf-8")
    assert "recall: no data" in markdown
    assert "clean FP rate: no data" in markdown


@pytest.mark.xfail(reason="green after W3: unconfirmed cases are not measured", strict=True)
def test_confirmed_and_unconfirmed_cases_are_counted_apart(tmp_path: Path) -> None:
    from mergecraft.evals.live_detection.results import write_run_results

    unconfirmed_bug = DetectionCaseRecord(
        case_id="ld-bug-unconfirmed",
        kind="bug",
        repo="r/r",
        pr_number=3,
        merge_sha="d" * 40,
        fix_or_revert_sha="e" * 40,
        locations=[BugLocation(path="src/a.py", start_line=10, end_line=12)],
        human_confirmed=False,
    )
    suite = score_detection_cases(
        [_clean_case(), unconfirmed_bug],
        {},
        line_slack=3,
        mode="stub",
        pipeline_test_only=True,
    )
    assert getattr(suite, "confirmed_cases", None) == 1
    assert getattr(suite, "unconfirmed_cases", None) == 1
    assert suite.recall is None
    report = aggregate_repeats(
        (RepeatRunMetrics(1, suite),),
        line_slack=3,
        mode="stub",
        model_pin="stub",
        config_pin="stub",
    )
    assert getattr(report, "confirmed_cases", None) == 1
    assert getattr(report, "unconfirmed_cases", None) == 1
    json_path, md_path = write_run_results(report, results_dir=tmp_path / "results")
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["report"].get("confirmed_cases") == 1
    assert payload["report"].get("unconfirmed_cases") == 1
    markdown = md_path.read_text(encoding="utf-8")
    assert "1 confirmed" in markdown
    assert "1 unconfirmed" in markdown


@pytest.mark.xfail(reason="green after W3: a run with none confirmed says so first", strict=True)
def test_a_run_with_no_confirmed_cases_says_so_first(tmp_path: Path) -> None:
    from mergecraft.evals.live_detection.results import write_run_results

    unconfirmed_clean = DetectionCaseRecord(
        case_id="ld-clean-unconfirmed",
        kind="clean",
        repo="r/r",
        pr_number=4,
        merge_sha="f" * 40,
        human_confirmed=False,
    )
    suite = score_detection_cases(
        [unconfirmed_clean], {}, line_slack=3, mode="stub", pipeline_test_only=True
    )
    report = aggregate_repeats(
        (RepeatRunMetrics(1, suite),),
        line_slack=3,
        mode="stub",
        model_pin="stub",
        config_pin="stub",
    )
    json_path, md_path = write_run_results(report, results_dir=tmp_path / "results")
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["report"].get("confirmed_cases") == 0
    assert payload["report"].get("unconfirmed_cases") == 1
    lines = md_path.read_text(encoding="utf-8").splitlines()
    content = [line for line in lines if line.strip() and not line.startswith("#")]
    assert content[0].lower().startswith("no human-confirmed cases")
    markdown = "\n".join(lines)
    assert "0 confirmed" in markdown
    assert "1 unconfirmed" in markdown
