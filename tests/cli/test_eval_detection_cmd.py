"""``mergecraft eval detection`` command surface."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from typer.testing import CliRunner

from mergecraft.cli import eval_detection_cmd as cmd
from mergecraft.cli.app import app
from mergecraft.cli.exits import (
    CLI_CONFIGURATION_EXIT_CODE,
    CLI_SUCCESS_EXIT_CODE,
    CLI_USAGE_EXIT_CODE,
)
from mergecraft.evals.live_detection import mining
from mergecraft.evals.live_detection.runner import LiveRunRefused
from mergecraft.evals.live_detection.schema import DetectionCaseRecord, dump_case_file
from mergecraft.evals.live_detection.scoring import DetectionScoringReport

if TYPE_CHECKING:
    from _pytest.monkeypatch import MonkeyPatch

runner = CliRunner()
_DUMB_ENV = {"TERM": "dumb", "NO_COLOR": "1"}


def _invoke(*argv: str) -> Any:
    return runner.invoke(app, list(argv), env=dict(_DUMB_ENV))


def _report(recall: float = 0.75, fp: float = 0.1) -> DetectionScoringReport:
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
        model_pin="stub/no-model",
        config_pin="default/offline-stub",
    )


def _write_report_json(path: Path, recall: float, fp: float) -> None:
    report = _report(recall, fp)
    assert report.recall_wilson_95 is not None
    assert report.clean_fp_bootstrap_95 is not None
    payload = {
        "mode": report.mode,
        "line_slack": report.line_slack,
        "repeats": report.repeats,
        "recall": report.recall,
        "recall_wilson_95": list(report.recall_wilson_95),
        "clean_fp_rate": report.clean_fp_rate,
        "clean_fp_bootstrap_95": list(report.clean_fp_bootstrap_95),
        "false_positives_on_clean": report.false_positives_on_clean,
        "model_pin": report.model_pin,
        "config_pin": report.config_pin,
    }
    path.write_text(json.dumps({"report": payload}), encoding="utf-8")


def _clean_case(case_id: str = "ld-clean-1") -> DetectionCaseRecord:
    return DetectionCaseRecord(
        case_id=case_id,
        kind="clean",
        repo="r/r",
        pr_number=1,
        merge_sha="a" * 40,
        human_confirmed=False,
    )


# --- add-case -------------------------------------------------------------


def test_add_case_rejects_unknown_kind(tmp_path: Path) -> None:
    result = _invoke(
        "eval",
        "detection",
        "add-case",
        "--id",
        "ld-clean-x",
        "--kind",
        "weird",
        "--repo",
        "r/r",
        "--pr",
        "1",
        "--merge-sha",
        "a" * 40,
        "--cases-dir",
        str(tmp_path),
    )
    assert result.exit_code == CLI_USAGE_EXIT_CODE
    assert not list(tmp_path.glob("*.yaml"))


def test_add_case_bug_requires_fix_and_location(tmp_path: Path) -> None:
    result = _invoke(
        "eval",
        "detection",
        "add-case",
        "--id",
        "ld-bug-x",
        "--kind",
        "bug",
        "--repo",
        "r/r",
        "--pr",
        "1",
        "--merge-sha",
        "a" * 40,
        "--cases-dir",
        str(tmp_path),
    )
    assert result.exit_code == CLI_CONFIGURATION_EXIT_CODE
    assert not list(tmp_path.glob("*.yaml"))


def test_add_case_clean_writes_file_plain(tmp_path: Path) -> None:
    result = _invoke(
        "eval",
        "detection",
        "add-case",
        "--id",
        "ld-clean-x",
        "--kind",
        "clean",
        "--repo",
        "r/r",
        "--pr",
        "7",
        "--merge-sha",
        "b" * 40,
        "--cases-dir",
        str(tmp_path),
    )
    assert result.exit_code == CLI_SUCCESS_EXIT_CODE
    assert (tmp_path / "ld-clean-x.yaml").is_file()
    assert "detection case written" in (result.stdout + result.stderr)


def test_add_case_bug_json(tmp_path: Path) -> None:
    result = _invoke(
        "eval",
        "detection",
        "add-case",
        "--id",
        "ld-bug-y",
        "--kind",
        "bug",
        "--repo",
        "r/r",
        "--pr",
        "9",
        "--merge-sha",
        "c" * 40,
        "--fix-sha",
        "d" * 40,
        "--bug-path",
        "src/a.py",
        "--bug-start-line",
        "10",
        "--bug-end-line",
        "12",
        "--cases-dir",
        str(tmp_path),
        "--json",
    )
    assert result.exit_code == CLI_SUCCESS_EXIT_CODE
    payload = json.loads(result.stdout)
    assert payload["accepted"] is True
    assert payload["path"].endswith("ld-bug-y.yaml")


# --- mine -----------------------------------------------------------------


def _stub_pr(number: int = 5) -> mining.PrSnapshot:
    return mining.PrSnapshot(
        repo="r/r",
        number=number,
        merge_sha="e" * 40,
        merged_at=datetime.now(UTC),
        title="Merge pull request #5",
        changed_paths=("x.py",),
    )


def test_mine_writes_cases_json(monkeypatch: MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(cmd, "list_merged_prs", lambda *args, **kwargs: [_stub_pr()])
    monkeypatch.setattr(cmd, "classify_pr", lambda *args, **kwargs: _clean_case("ld-clean-mined"))
    cases_dir = tmp_path / "cases"
    result = _invoke(
        "eval",
        "detection",
        "mine",
        "--repo-root",
        str(tmp_path),
        "--cases-dir",
        str(cases_dir),
        "--json",
    )
    assert result.exit_code == CLI_SUCCESS_EXIT_CODE
    payload = json.loads(result.stdout)
    assert payload["written"] == ["ld-clean-mined"]
    assert payload["skipped"] == 0
    assert (cases_dir / "ld-clean-mined.yaml").is_file()


def test_mine_skips_unclassifiable_and_existing(
    monkeypatch: MonkeyPatch,
    tmp_path: Path,
) -> None:
    cases_dir = tmp_path / "cases"
    dump_case_file(_clean_case("ld-clean-dup"), cases_dir / "ld-clean-dup.yaml")
    outcomes = [None, _clean_case("ld-clean-dup"), _clean_case("ld-clean-new")]
    monkeypatch.setattr(cmd, "list_merged_prs", lambda *args, **kwargs: [_stub_pr()] * 3)
    monkeypatch.setattr(cmd, "classify_pr", lambda *args, **kwargs: outcomes.pop(0))
    result = _invoke(
        "eval",
        "detection",
        "mine",
        "--repo-root",
        str(tmp_path),
        "--cases-dir",
        str(cases_dir),
    )
    assert result.exit_code == CLI_SUCCESS_EXIT_CODE
    output = result.stdout + result.stderr
    assert "mined 1 case(s); skipped 2" in output
    assert "ld-clean-new" in output


def test_mine_max_write_stops_early(monkeypatch: MonkeyPatch, tmp_path: Path) -> None:
    cases = [_clean_case("ld-clean-a"), _clean_case("ld-clean-b")]
    monkeypatch.setattr(cmd, "list_merged_prs", lambda *args, **kwargs: [_stub_pr()] * 2)
    monkeypatch.setattr(cmd, "classify_pr", lambda *args, **kwargs: cases.pop(0))
    cases_dir = tmp_path / "cases"
    result = _invoke(
        "eval",
        "detection",
        "mine",
        "--repo-root",
        str(tmp_path),
        "--cases-dir",
        str(cases_dir),
        "--max-write",
        "1",
        "--json",
    )
    payload = json.loads(result.stdout)
    assert payload["written"] == ["ld-clean-a"]


# --- run ------------------------------------------------------------------


def test_run_refuses_without_cases(monkeypatch: MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(cmd, "list_detection_cases", lambda *args, **kwargs: [])
    result = _invoke("eval", "detection", "run", "--cases-dir", str(tmp_path))
    assert result.exit_code == CLI_CONFIGURATION_EXIT_CODE
    assert "no cases" in (result.stdout + result.stderr)


def test_run_live_requires_yes(monkeypatch: MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(cmd, "list_detection_cases", lambda *args, **kwargs: [_clean_case()])
    result = _invoke(
        "eval",
        "detection",
        "run",
        "--cases-dir",
        str(tmp_path),
        "--results-dir",
        str(tmp_path / "results"),
        "--live",
    )
    assert result.exit_code == CLI_USAGE_EXIT_CODE


def test_run_maps_live_refusal(monkeypatch: MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(cmd, "list_detection_cases", lambda *args, **kwargs: [_clean_case()])

    def _refuse(*args: Any, **kwargs: Any) -> DetectionScoringReport:
        msg = "live disabled in this build"
        raise LiveRunRefused(msg)

    monkeypatch.setattr(cmd, "run_detection_eval", _refuse)
    result = _invoke(
        "eval",
        "detection",
        "run",
        "--cases-dir",
        str(tmp_path),
        "--results-dir",
        str(tmp_path / "results"),
        "--live",
        "--yes",
    )
    assert result.exit_code == CLI_CONFIGURATION_EXIT_CODE


def test_live_detection_refusal_is_pinned_in_the_methodology_page(tmp_path: Path) -> None:
    dump_case_file(_clean_case(), tmp_path / "cases" / "ld-clean-1.yaml")
    result = _invoke(
        "eval",
        "detection",
        "run",
        "--cases-dir",
        str(tmp_path / "cases"),
        "--results-dir",
        str(tmp_path / "results"),
        "--live",
        "--yes",
    )
    refusal = "live mergecraft review integration is not enabled in this build"
    output = result.stdout + result.stderr
    assert result.exit_code == CLI_CONFIGURATION_EXIT_CODE
    assert refusal in output
    page = (Path(__file__).resolve().parents[2] / "docs" / "eval-methodology.md").read_text(
        encoding="utf-8"
    )
    sentence = (
        f"Live detection is not available in this build: `--live` always refuses with `{refusal}`."
    )
    assert sentence in page
    help_result = _invoke("eval", "detection", "run", "--help")
    help_text = " ".join((help_result.stdout + help_result.stderr).replace("│", " ").split())
    assert "Live detection is not available in this build" in help_text


def test_run_success_json(monkeypatch: MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(cmd, "list_detection_cases", lambda *args, **kwargs: [_clean_case()])
    monkeypatch.setattr(cmd, "run_detection_eval", lambda *args, **kwargs: _report())
    results_dir = tmp_path / "results"
    result = _invoke(
        "eval",
        "detection",
        "run",
        "--cases-dir",
        str(tmp_path),
        "--results-dir",
        str(results_dir),
        "--json",
    )
    assert result.exit_code == CLI_SUCCESS_EXIT_CODE
    payload = json.loads(result.stdout)
    assert payload["recall"] == 0.75
    assert Path(payload["json_path"]).is_file()
    assert Path(payload["markdown_path"]).is_file()


def test_run_success_plain(monkeypatch: MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(cmd, "list_detection_cases", lambda *args, **kwargs: [_clean_case()])
    monkeypatch.setattr(cmd, "run_detection_eval", lambda *args, **kwargs: _report())
    result = _invoke(
        "eval",
        "detection",
        "run",
        "--cases-dir",
        str(tmp_path),
        "--results-dir",
        str(tmp_path / "results"),
    )
    assert result.exit_code == CLI_SUCCESS_EXIT_CODE
    output = result.stdout + result.stderr
    assert "recall=0.750" in output
    assert "clean_fp_rate=0.100" in output


# --- compare --------------------------------------------------------------


def _learnings(tmp_path: Path) -> tuple[Path, Path]:
    base = tmp_path / "base.md"
    cand = tmp_path / "cand.md"
    base.write_text("top\npadding\nbottom\n", encoding="utf-8")
    cand.write_text("top\nimproved\nbottom\n", encoding="utf-8")
    return base, cand


def _compare_args(tmp_path: Path, *, duplicate: bool = True) -> list[str]:
    base, cand = _learnings(tmp_path)
    baseline = tmp_path / "baseline.json"
    duplicate_json = tmp_path / "baseline2.json"
    candidate = tmp_path / "candidate.json"
    _write_report_json(baseline, 0.5, 0.10)
    _write_report_json(duplicate_json, 0.52, 0.11)
    _write_report_json(candidate, 0.7, 0.10)
    args = [
        "eval",
        "detection",
        "compare",
        "--baseline-json",
        str(baseline),
        "--candidate-json",
        str(candidate),
        "--baseline-learnings",
        str(base),
        "--candidate-learnings",
        str(cand),
    ]
    if duplicate:
        args += ["--duplicate-baseline-json", str(duplicate_json)]
    return args


def test_compare_refuses_without_learnings_change(tmp_path: Path) -> None:
    same = tmp_path / "same.md"
    same.write_text("no change\n", encoding="utf-8")
    result = _invoke(
        "eval",
        "detection",
        "compare",
        "--baseline-json",
        str(same),
        "--candidate-json",
        str(same),
        "--baseline-learnings",
        str(same),
        "--candidate-learnings",
        str(same),
    )
    assert result.exit_code == CLI_USAGE_EXIT_CODE


def test_compare_requires_duplicate_baseline(tmp_path: Path) -> None:
    result = _invoke(*_compare_args(tmp_path, duplicate=False))
    assert result.exit_code == CLI_USAGE_EXIT_CODE
    assert "duplicate" in (result.stdout + result.stderr)


def test_compare_success_json(tmp_path: Path) -> None:
    result = _invoke(*_compare_args(tmp_path), "--json")
    assert result.exit_code == CLI_SUCCESS_EXIT_CODE
    payload = json.loads(result.stdout)
    assert payload["accepted"] is True
    assert "noise_floor" in payload


def test_compare_success_plain(tmp_path: Path) -> None:
    result = _invoke(*_compare_args(tmp_path))
    assert result.exit_code == CLI_SUCCESS_EXIT_CODE
    assert "compare accepted" in (result.stdout + result.stderr)


# --- split ----------------------------------------------------------------


def test_split_json(tmp_path: Path) -> None:
    dump_case_file(_clean_case("ld-clean-a"), tmp_path / "ld-clean-a.yaml")
    dump_case_file(_clean_case("ld-clean-b"), tmp_path / "ld-clean-b.yaml")
    result = _invoke("eval", "detection", "split", "--cases-dir", str(tmp_path), "--json")
    assert result.exit_code == CLI_SUCCESS_EXIT_CODE
    payload = json.loads(result.stdout)
    assert sorted(payload["train_ids"] + payload["holdout_ids"]) == ["ld-clean-a", "ld-clean-b"]


def test_split_plain(tmp_path: Path) -> None:
    dump_case_file(_clean_case("ld-clean-a"), tmp_path / "ld-clean-a.yaml")
    result = _invoke("eval", "detection", "split", "--cases-dir", str(tmp_path))
    assert result.exit_code == CLI_SUCCESS_EXIT_CODE
    output = result.stdout + result.stderr
    assert "train" in output
    assert "holdout" in output


def _no_data_report() -> DetectionScoringReport:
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
        model_pin="stub/no-model",
        config_pin="default/offline-stub",
    )


def test_run_success_plain_says_no_data_for_missing_rates(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(cmd, "list_detection_cases", lambda *args, **kwargs: [_clean_case()])
    monkeypatch.setattr(cmd, "run_detection_eval", lambda *args, **kwargs: _no_data_report())
    result = _invoke(
        "eval",
        "detection",
        "run",
        "--cases-dir",
        str(tmp_path),
        "--results-dir",
        str(tmp_path / "results"),
    )
    assert result.exit_code == CLI_SUCCESS_EXIT_CODE
    output = result.stdout + result.stderr
    assert "recall=no data" in output
    assert "clean_fp_rate=no data" in output


def test_run_success_json_emits_null_for_missing_rates(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(cmd, "list_detection_cases", lambda *args, **kwargs: [_clean_case()])
    monkeypatch.setattr(cmd, "run_detection_eval", lambda *args, **kwargs: _no_data_report())
    result = _invoke(
        "eval",
        "detection",
        "run",
        "--cases-dir",
        str(tmp_path),
        "--results-dir",
        str(tmp_path / "results"),
        "--json",
    )
    assert result.exit_code == CLI_SUCCESS_EXIT_CODE
    payload = json.loads(result.stdout)
    assert payload["recall"] is None
    assert payload["clean_fp_rate"] is None


def test_compare_refuses_a_report_with_null_rates(tmp_path: Path) -> None:
    base, cand = _learnings(tmp_path)
    baseline = tmp_path / "baseline.json"
    duplicate = tmp_path / "baseline2.json"
    candidate = tmp_path / "candidate.json"
    for path, value in ((baseline, 0.5), (duplicate, 0.52), (candidate, 0.7)):
        report = _report(recall=value, fp=0.1)
        payload = {
            "mode": report.mode,
            "line_slack": report.line_slack,
            "repeats": report.repeats,
            "recall": None,
            "recall_wilson_95": None,
            "clean_fp_rate": 0.1,
            "clean_fp_bootstrap_95": [0.1, 0.1],
            "false_positives_on_clean": 0,
            "model_pin": report.model_pin,
            "config_pin": report.config_pin,
        }
        path.write_text(json.dumps({"report": payload}), encoding="utf-8")
    result = _invoke(
        "eval",
        "detection",
        "compare",
        "--baseline-json",
        str(baseline),
        "--candidate-json",
        str(candidate),
        "--baseline-learnings",
        str(base),
        "--candidate-learnings",
        str(cand),
        "--duplicate-baseline-json",
        str(duplicate),
        "--json",
    )
    assert result.exit_code == CLI_SUCCESS_EXIT_CODE, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["accepted"] is False
    assert "no data" in payload["reason"].lower()
