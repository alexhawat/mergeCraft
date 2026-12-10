"""Exact zero-regression gate over structural replay result sets."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from mergecraft.evals.benchmark import BenchmarkResultSet
from mergecraft.evals.store import CASE_STATUS_PASSED


class ExactGateReport(BaseModel):
    """Outcome of the exact regression gate (no statistics)."""

    model_config = ConfigDict(extra="forbid")

    passed: bool
    regressions: list[str] = Field(default_factory=list)
    incomplete: list[str] = Field(default_factory=list)
    message: str


def exact_zero_regression_gate(
    *,
    baseline: BenchmarkResultSet,
    candidate: BenchmarkResultSet,
) -> ExactGateReport:
    """Fail when any baseline-passed case does not pass on the candidate (b > 0).

    Fixes on the candidate (new passes) are allowed. Incomplete / blocked baseline
    rows are not counted as regressions but incomplete candidate rows fail the gate.
    """
    baseline_rows = {row.case_id: row for row in baseline.case_results}
    candidate_rows = {row.case_id: row for row in candidate.case_results}
    regressions: list[str] = []
    incomplete: list[str] = []

    for case_id, base_row in sorted(baseline_rows.items()):
        if base_row.status != CASE_STATUS_PASSED:
            continue
        cand = candidate_rows.get(case_id)
        if cand is None:
            regressions.append(case_id)
            continue
        if not cand.replayable or cand.status != CASE_STATUS_PASSED:
            if cand.status != CASE_STATUS_PASSED:
                regressions.append(case_id)
            else:
                incomplete.append(case_id)

    for case_id, cand in candidate_rows.items():
        if not cand.replayable and case_id in baseline_rows:
            if baseline_rows[case_id].status == CASE_STATUS_PASSED:
                incomplete.append(case_id)

    passed = not regressions and not incomplete
    if passed:
        message = "exact gate: no baseline pass regressed"
    else:
        parts: list[str] = []
        if regressions:
            parts.append(f"{len(regressions)} regression(s)")
        if incomplete:
            parts.append(f"{len(incomplete)} incomplete")
        message = "exact gate failed: " + ", ".join(parts)
    return ExactGateReport(
        passed=passed,
        regressions=regressions,
        incomplete=incomplete,
        message=message,
    )


__all__ = ["ExactGateReport", "exact_zero_regression_gate"]
