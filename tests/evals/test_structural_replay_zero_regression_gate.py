"""Structural replay CI gate: per-case zero regression on baseline passes."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.evals.support_eval_calibration import structural_baseline_path
from typer.testing import CliRunner

from mergecraft.cli.eval_cmd import app
from mergecraft.cli.exits import CLI_CONFIGURATION_EXIT_CODE
from mergecraft.evals.benchmark import BenchmarkResultSet, run_structural_replay
from mergecraft.evals.gate import (
    eval_structural_replay_gate,
    format_structural_replay_gate_summary,
    load_result_set,
)
from mergecraft.evals.store import (
    CASE_STATUS_BLOCKED,
    CASE_STATUS_PASSED,
    CASE_STATUS_REGRESSION,
    add_case,
)

runner = CliRunner()


def _bank_result(bank: Path, ids: list[str]) -> BenchmarkResultSet:
    from tests.evals.test_release_gate import _bank_case

    for case_id in ids:
        add_case(bank, _bank_case(case_id))
    return run_structural_replay(bank, providers=("claude",))


def test_identical_run_passes(tmp_path: Path) -> None:
    baseline = _bank_result(tmp_path / "base", ["zr-001", "zr-002"])
    candidate = baseline.model_copy(deep=True)

    report = eval_structural_replay_gate(candidate=candidate, baseline=baseline)

    assert report.passed is True
    assert report.regressions == ()
    assert report.missing == ()


def test_missing_baseline_case_fails(tmp_path: Path) -> None:
    baseline = _bank_result(tmp_path / "base", ["zr-001", "zr-002", "zr-003"])
    candidate = _bank_result(tmp_path / "cand", ["zr-001", "zr-002"])

    report = eval_structural_replay_gate(candidate=candidate, baseline=baseline)

    assert report.passed is False
    assert report.missing == ("zr-003",)


def test_fix_only_change_passes_and_reports_fixes(tmp_path: Path) -> None:
    baseline = _bank_result(tmp_path / "base", ["zr-001", "zr-002"])
    was_failing = baseline.model_copy(deep=True)
    was_failing.case_results[1] = was_failing.case_results[1].model_copy(
        update={"status": CASE_STATUS_REGRESSION}
    )
    fixed = was_failing.model_copy(deep=True)
    fixed.case_results[1] = fixed.case_results[1].model_copy(
        update={"status": CASE_STATUS_PASSED}
    )

    fix_report = eval_structural_replay_gate(candidate=fixed, baseline=was_failing)

    assert fix_report.passed is True
    assert fix_report.fixes == ("zr-002",)
    assert "refresh" in format_structural_replay_gate_summary(fix_report).casefold()


def test_seeded_regression_fails_gate_and_cli(tmp_path: Path) -> None:
    """Plant a deliberate per-case regression; gate and CLI exit non-zero."""
    baseline = load_result_set(structural_baseline_path())
    passing = next(row for row in baseline.case_results if row.status == CASE_STATUS_PASSED)
    candidate = baseline.model_copy(deep=True)
    for index, row in enumerate(candidate.case_results):
        if row.case_id == passing.case_id:
            candidate.case_results[index] = row.model_copy(
                update={"status": CASE_STATUS_REGRESSION}
            )
            break
    else:
        pytest.fail("no passing baseline case found")

    report = eval_structural_replay_gate(candidate=candidate, baseline=baseline)
    assert report.passed is False
    assert passing.case_id in report.regressions

    cand_path = tmp_path / "candidate.json"
    cand_path.write_text(candidate.model_dump_json(), encoding="utf-8")
    result = runner.invoke(
        app,
        [
            "gate",
            "--baseline",
            str(structural_baseline_path()),
            "--candidate",
            str(cand_path),
            "--structural-zero-regression",
        ],
    )
    assert result.exit_code == CLI_CONFIGURATION_EXIT_CODE
    assert passing.case_id in result.output + result.stdout


def test_committed_baseline_self_replay_passes_structural_gate() -> None:
    baseline = load_result_set(structural_baseline_path())
    report = eval_structural_replay_gate(candidate=baseline, baseline=baseline)
    assert report.passed is True
    assert report.cases_total_baseline == report.cases_total_candidate
    assert len(report.regressions) == 0


def test_metric_only_drift_does_not_fail_structural_gate(tmp_path: Path) -> None:
    """Aggregate rate wobble without per-case status change must not fail CI mode."""
    baseline = _bank_result(tmp_path / "base", ["zr-001"])
    candidate = baseline.model_copy(
        update={
            "metrics": baseline.metrics.model_copy(
                update={"decision_replay_pass_rate": 0.0, "unsafe_approval_rate": 1.0}
            )
        }
    )

    report = eval_structural_replay_gate(candidate=candidate, baseline=baseline)

    assert report.passed is True


def test_incomplete_candidate_total_fails(tmp_path: Path) -> None:
    baseline = _bank_result(tmp_path / "base", ["zr-001", "zr-002"])
    candidate = baseline.model_copy(
        update={"metrics": baseline.metrics.model_copy(update={"cases_total": 1})}
    )

    report = eval_structural_replay_gate(candidate=candidate, baseline=baseline)

    assert report.passed is False


def test_blocked_flip_on_baseline_pass_fails(tmp_path: Path) -> None:
    baseline = _bank_result(tmp_path / "base", ["zr-001"])
    candidate = baseline.model_copy(deep=True)
    candidate.case_results[0] = candidate.case_results[0].model_copy(
        update={"status": CASE_STATUS_BLOCKED}
    )

    report = eval_structural_replay_gate(candidate=candidate, baseline=baseline)

    assert report.passed is False
    assert report.regressions == ("zr-001",)
