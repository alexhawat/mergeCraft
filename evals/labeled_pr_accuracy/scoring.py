"""Deterministic scoring for the labeled PR accuracy suite.

Wraps :func:`mergecraft.evals.scoring.score_findings` with suite-level aggregates
and an optional category requirement on matches.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from evals.labeled_pr_accuracy.schema import GroundTruthFinding, LabeledCase
from mergecraft.evals.scoring import (
    BaselineIssue,
    ReportedFinding,
    ScoreReport,
    fold_score_reports,
    score_findings,
)

if TYPE_CHECKING:
    from collections.abc import Iterable


@dataclass(frozen=True)
class SuiteMetrics:
    """Corpus-level metrics for one harness run."""

    mode: str
    total_cases: int
    precision: float
    recall: float
    f1: float
    severity_agreement: float | None
    clean_case_fp_rate: float
    false_positives_on_clean: int
    pipeline_test_only: bool
    per_case: list[tuple[str, ScoreReport]]


def ground_truth_to_baseline(rows: Iterable[GroundTruthFinding]) -> list[BaselineIssue]:
    return [
        BaselineIssue(
            id=row.id,
            path=row.path,
            start_line=row.start_line,
            end_line=row.end_line,
            title=row.title,
            severity=row.severity,
            category=row.category,
            provenance="human",
        )
        for row in rows
    ]


def _row_line(row: dict[str, object], key: str) -> int | None:
    raw = row.get(key)
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and raw.isdigit():
        return int(raw)
    return None


def reported_rows_to_findings(rows: list[dict[str, object]]) -> list[ReportedFinding]:
    findings: list[ReportedFinding] = []
    for row in rows:
        start = _row_line(row, "start_line") or _row_line(row, "line") or 0
        end = _row_line(row, "end_line") or start or 0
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


def score_labeled_case(
    case: LabeledCase,
    findings: list[ReportedFinding],
    *,
    slack: int,
    require_category_match: bool = False,
) -> ScoreReport:
    """Score one case. Clean cases use closed-world semantics for false positives."""
    issues = ground_truth_to_baseline(case.expected_findings)
    closed_world = case.clean or bool(issues)
    report = score_findings(issues, findings, slack=slack, closed_world=closed_world)
    if not require_category_match or not report.matches:
        return report
    return _filter_category_mismatches(report, issues, findings)


def _filter_category_mismatches(
    report: ScoreReport,
    issues: list[BaselineIssue],
    findings: list[ReportedFinding],
) -> ScoreReport:
    issue_by_id = {issue.id: issue for issue in issues}
    kept_matches = [m for m in report.matches if m.category_agrees]
    matched_issue_ids = {m.issue_id for m in kept_matches}
    matched_finding_indexes = {m.finding_index for m in kept_matches}
    missed = [issue_id for issue_id in issue_by_id if issue_id not in matched_issue_ids]
    unmatched = [idx for idx in range(len(findings)) if idx not in matched_finding_indexes]
    return ScoreReport(
        total_issues=report.total_issues,
        total_reported=report.total_reported,
        matches=kept_matches,
        missed_issue_ids=missed,
        unmatched_finding_indexes=unmatched,
        closed_world=report.closed_world,
        by_category=report.by_category,
        by_severity=report.by_severity,
        blocker_precision=report.blocker_precision,
        calibration=report.calibration,
        duplicate_finding_indexes=report.duplicate_finding_indexes,
    )


def aggregate_suite(
    per_case: list[tuple[str, ScoreReport]],
    *,
    mode: str,
    pipeline_test_only: bool,
) -> SuiteMetrics:
    folded = fold_score_reports([report for _, report in per_case])
    severity_agreements = [
        r.severity_agreement for _, r in per_case if r.severity_agreement is not None
    ]
    severity_agreement: float | None
    if severity_agreements:
        severity_agreement = sum(severity_agreements) / len(severity_agreements)
    else:
        severity_agreement = None
    clean_fps = sum(
        len(report.unmatched_finding_indexes)
        for _, report in per_case
        if report.total_issues == 0 and report.total_reported > 0
    )
    return SuiteMetrics(
        mode=mode,
        total_cases=len(per_case),
        precision=folded.corpus_confirmed_precision,
        recall=folded.recall,
        f1=folded.f1,
        severity_agreement=severity_agreement,
        clean_case_fp_rate=folded.clean_case_fp_rate,
        false_positives_on_clean=clean_fps,
        pipeline_test_only=pipeline_test_only,
        per_case=per_case,
    )
