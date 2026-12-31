"""Scoring for live detection cases (aligned with labeled PR accuracy semantics)."""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from mergecraft.evals.live_detection.confidence import bootstrap_rate_ci, wilson_interval
from mergecraft.evals.scoring import (
    BaselineIssue,
    ReportedFinding,
    ScoreReport,
    fold_score_reports,
    score_findings,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from mergecraft.evals.live_detection.schema import DetectionCaseRecord


@dataclass(frozen=True)
class SuiteMetrics:
    mode: str
    total_cases: int
    precision: float | None
    recall: float | None
    f1: float | None
    clean_case_fp_rate: float | None
    false_positives_on_clean: int
    pipeline_test_only: bool
    per_case: list[tuple[str, ScoreReport]]
    confirmed_cases: int = 0
    unconfirmed_cases: int = 0


@dataclass(frozen=True)
class RepeatRunMetrics:
    repeat_index: int
    suite: SuiteMetrics


@dataclass(frozen=True)
class DetectionScoringReport:
    mode: str
    line_slack: int
    repeats: int
    per_repeat: tuple[RepeatRunMetrics, ...]
    recall: float | None
    recall_wilson_95: tuple[float, float] | None
    clean_fp_rate: float | None
    clean_fp_bootstrap_95: tuple[float, float] | None
    false_positives_on_clean: int
    recall_run_stdev: float | None
    model_pin: str
    config_pin: str
    confirmed_cases: int = 0
    unconfirmed_cases: int = 0


def _baseline_for_case(case: DetectionCaseRecord) -> list[BaselineIssue]:
    if case.kind != "bug":
        return []
    return [
        BaselineIssue(
            id=f"{case.case_id}-{index}",
            path=loc.path,
            start_line=loc.start_line,
            end_line=loc.end_line,
            title="mined defect",
            severity="Critical",
            category="Functional Correctness",
            provenance="agent-mined",
        )
        for index, loc in enumerate(case.locations)
    ]


def reported_rows_to_findings(rows: list[dict[str, Any]]) -> list[ReportedFinding]:
    findings: list[ReportedFinding] = []
    for row in rows:
        start_raw = row.get("start_line") or row.get("line")
        end_raw = row.get("end_line") or start_raw
        start = int(start_raw) if isinstance(start_raw, int) else 0
        end = int(end_raw) if isinstance(end_raw, int) else start
        if start < 1:
            continue
        if end < start:
            end = start
        findings.append(
            ReportedFinding(
                path=str(row.get("path") or ""),
                start_line=start,
                end_line=end,
                message=str(row.get("message") or row.get("title") or ""),
                severity=str(row.get("severity") or ""),
                category=str(row.get("category") or ""),
            )
        )
    return findings


def score_detection_cases(
    cases: Sequence[DetectionCaseRecord],
    findings_by_case: dict[str, list[dict[str, Any]]],
    *,
    line_slack: int,
    mode: str,
    pipeline_test_only: bool,
) -> SuiteMetrics:
    confirmed = [case for case in cases if case.human_confirmed]
    unconfirmed_cases = len(cases) - len(confirmed)
    per_case: list[tuple[str, ScoreReport]] = []
    for case in confirmed:
        issues = _baseline_for_case(case)
        rows = findings_by_case.get(case.case_id, [])
        findings = reported_rows_to_findings(rows)
        closed_world = case.kind == "clean"
        report = score_findings(issues, findings, slack=line_slack, closed_world=closed_world)
        per_case.append((case.case_id, report))
    folded = fold_score_reports([report for _, report in per_case])
    clean_fps = sum(
        len(report.unmatched_finding_indexes)
        for _, report in per_case
        if report.total_issues == 0 and report.total_reported > 0
    )
    precision = None if folded.total_reported == 0 else folded.corpus_confirmed_precision
    recall = None if folded.total_issues == 0 else folded.recall
    if precision is None or recall is None:
        f1 = None
    elif precision + recall == 0:
        f1 = 0.0
    else:
        f1 = 2 * precision * recall / (precision + recall)
    has_clean_case = any(report.closed_world for _, report in per_case)
    return SuiteMetrics(
        mode=mode,
        total_cases=len(per_case),
        precision=precision,
        recall=recall,
        f1=f1,
        clean_case_fp_rate=folded.clean_case_fp_rate if has_clean_case else None,
        false_positives_on_clean=clean_fps,
        pipeline_test_only=pipeline_test_only,
        per_case=per_case,
        confirmed_cases=len(per_case),
        unconfirmed_cases=unconfirmed_cases,
    )


def _clean_fp_indicators(suite: SuiteMetrics) -> list[bool]:
    indicators: list[bool] = []
    for _, report in suite.per_case:
        if report.total_issues == 0:
            indicators.append(len(report.unmatched_finding_indexes) > 0)
    return indicators


def aggregate_repeats(
    per_repeat: Iterable[RepeatRunMetrics],
    *,
    line_slack: int,
    mode: str,
    model_pin: str,
    config_pin: str,
) -> DetectionScoringReport:
    repeats = tuple(per_repeat)
    if not repeats:
        msg = "at least one repeat is required"
        raise ValueError(msg)
    recalls = [row.suite.recall for row in repeats]
    bug_n = sum(1 for row in repeats for _, report in row.suite.per_case if report.total_issues > 0)
    bug_success = 0
    for row in repeats:
        for _, report in row.suite.per_case:
            if report.total_issues > 0 and not report.missed_issue_ids:
                bug_success += 1
    recall: float | None = bug_success / bug_n if bug_n else None
    recall_ci = wilson_interval(bug_success, bug_n, alpha=0.05) if bug_n else None

    clean_indicators: list[bool] = []
    for row in repeats:
        clean_indicators.extend(_clean_fp_indicators(row.suite))
    fp_rate: float | None = (
        sum(1 for x in clean_indicators if x) / len(clean_indicators) if clean_indicators else None
    )
    fp_ci = bootstrap_rate_ci(clean_indicators, alpha=0.05) if clean_indicators else None
    fps = sum(
        len(report.unmatched_finding_indexes)
        for row in repeats
        for _, report in row.suite.per_case
        if report.total_issues == 0 and report.total_reported > 0
    )
    numeric_recalls = [value for value in recalls if value is not None]
    stdev = (
        statistics.stdev(numeric_recalls)
        if len(recalls) > 1 and len(numeric_recalls) == len(recalls)
        else None
    )
    return DetectionScoringReport(
        mode=mode,
        line_slack=line_slack,
        repeats=len(repeats),
        per_repeat=repeats,
        recall=recall,
        recall_wilson_95=recall_ci,
        clean_fp_rate=fp_rate,
        clean_fp_bootstrap_95=fp_ci,
        false_positives_on_clean=fps,
        recall_run_stdev=stdev,
        model_pin=model_pin,
        config_pin=config_pin,
        confirmed_cases=repeats[0].suite.confirmed_cases,
        unconfirmed_cases=repeats[0].suite.unconfirmed_cases,
    )


def hit_within_tolerance(
    finding: ReportedFinding,
    *,
    path: str,
    start_line: int,
    end_line: int,
    slack: int,
) -> bool:
    if finding.path != path:
        return False
    lo = max(1, start_line - slack)
    hi = end_line + slack
    return finding.start_line <= hi and finding.end_line >= lo


__all__ = [
    "DetectionScoringReport",
    "RepeatRunMetrics",
    "SuiteMetrics",
    "aggregate_repeats",
    "hit_within_tolerance",
    "reported_rows_to_findings",
    "score_detection_cases",
]
