"""Small live-detection support modules: cost, confidence, schema, storage, runner glue."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from mergecraft.evals.live_detection.compare import measure_noise_floor
from mergecraft.evals.live_detection.confidence import bootstrap_rate_ci, wilson_interval
from mergecraft.evals.live_detection.cost import CostEstimate, default_cost_estimate
from mergecraft.evals.live_detection.results import write_run_results
from mergecraft.evals.live_detection.runner import (
    LiveRunRefused,
    RunConfig,
    estimate_cost,
    filter_cases_for_run,
    require_live_approval,
    run_detection_eval,
)
from mergecraft.evals.live_detection.schema import (
    BugLocation,
    DetectionCaseRecord,
    case_file_for,
    dump_case_file,
    load_case_file,
)
from mergecraft.evals.live_detection.scoring import DetectionScoringReport
from mergecraft.evals.live_detection.split import split_cases
from mergecraft.evals.live_detection.storage import list_detection_cases
from mergecraft.evals.live_detection.stub_reviewer import load_stub_findings
from mergecraft.evals.live_detection.tracing import maybe_configure_logfire

if TYPE_CHECKING:
    from _pytest.monkeypatch import MonkeyPatch


def _report() -> DetectionScoringReport:
    return DetectionScoringReport(
        mode="stub",
        line_slack=3,
        repeats=1,
        per_repeat=(),
        recall=0.5,
        recall_wilson_95=(0.4, 0.6),
        clean_fp_rate=0.1,
        clean_fp_bootstrap_95=(0.05, 0.15),
        false_positives_on_clean=1,
        recall_run_stdev=None,
        model_pin="stub/no-model",
        config_pin="default/offline-stub",
    )


def _clean_case(case_id: str) -> DetectionCaseRecord:
    return DetectionCaseRecord(
        case_id=case_id,
        kind="clean",
        repo="r/r",
        pr_number=1,
        merge_sha="a" * 40,
        human_confirmed=False,
    )


# --- cost -------------------------------------------------------------------


def test_cost_estimate_math() -> None:
    estimate = CostEstimate(
        cases=4,
        repeats=2,
        estimated_input_tokens_per_review=1_000_000,
        estimated_output_tokens_per_review=1_000_000,
        price_per_million_input_usd=2.0,
        price_per_million_output_usd=4.0,
    )
    assert estimate.reviews == 8
    assert estimate.estimated_total_usd == pytest.approx(8 * 6.0)
    text = estimate.format_human()
    assert "cases=4" in text
    assert "reviews=8" in text
    assert "$48.0000" in text


def test_default_cost_estimate_is_conservative() -> None:
    estimate = default_cost_estimate(cases=2, repeats=3)
    assert estimate.reviews == 6
    assert estimate.estimated_input_tokens_per_review >= 10_000


# --- confidence -------------------------------------------------------------


@pytest.mark.xfail(reason="green after W3: empty interval is None", strict=True)
def test_wilson_interval_empty_sample() -> None:
    assert wilson_interval(0, 0) is None


@pytest.mark.xfail(reason="green after W3: empty interval is None", strict=True)
def test_bootstrap_rate_ci_degenerate_inputs() -> None:
    assert bootstrap_rate_ci([]) is None
    assert bootstrap_rate_ci([True]) == (1.0, 1.0)
    assert bootstrap_rate_ci([False]) == (0.0, 0.0)


# --- schema -----------------------------------------------------------------


def test_bug_location_rejects_parent_segments() -> None:
    with pytest.raises(ValueError, match="must not contain"):
        BugLocation(path="../escape.py", start_line=1, end_line=2)


def test_bug_location_requires_ordered_lines() -> None:
    with pytest.raises(ValueError, match="end_line must be"):
        BugLocation(path="src/a.py", start_line=10, end_line=5)


def test_case_id_shape_enforced() -> None:
    with pytest.raises(ValueError, match="case_id must match"):
        _clean_case("Bad Case!")


def test_merge_sha_must_be_hex() -> None:
    with pytest.raises(ValueError, match="git sha must be"):
        DetectionCaseRecord(
            case_id="ld-clean-1",
            kind="clean",
            repo="r/r",
            pr_number=1,
            merge_sha="not-a-sha",
        )


def test_bug_case_requires_fix_and_locations() -> None:
    with pytest.raises(ValueError, match="bug cases require"):
        DetectionCaseRecord(
            case_id="ld-bug-1",
            kind="bug",
            repo="r/r",
            pr_number=1,
            merge_sha="a" * 40,
        )


def test_clean_case_forbids_fix_and_locations() -> None:
    with pytest.raises(ValueError, match="clean cases must not"):
        DetectionCaseRecord(
            case_id="ld-clean-1",
            kind="clean",
            repo="r/r",
            pr_number=1,
            merge_sha="a" * 40,
            fix_or_revert_sha="b" * 40,
        )
    with pytest.raises(ValueError, match="clean cases must not"):
        DetectionCaseRecord(
            case_id="ld-clean-1",
            kind="clean",
            repo="r/r",
            pr_number=1,
            merge_sha="a" * 40,
            locations=[BugLocation(path="src/a.py", start_line=1, end_line=2)],
        )


def test_case_file_roundtrip_and_type_guard(tmp_path: Path) -> None:
    case = _clean_case("ld-clean-round")
    path = case_file_for(case.case_id, tmp_path / "nested")
    dump_case_file(case, path)
    assert load_case_file(path) == case
    bad = tmp_path / "bad.yaml"
    bad.write_text("- not\n- a\n- mapping\n", encoding="utf-8")
    with pytest.raises(TypeError, match="must be a mapping"):
        load_case_file(bad)


# --- storage / stub reviewer / tracing --------------------------------------


def test_list_detection_cases_missing_and_present(tmp_path: Path) -> None:
    assert list_detection_cases(tmp_path / "missing") == []
    dump_case_file(_clean_case("ld-clean-b"), tmp_path / "ld-clean-b.yaml")
    dump_case_file(_clean_case("ld-clean-a"), tmp_path / "ld-clean-a.yaml")
    cases = list_detection_cases(tmp_path)
    assert [case.case_id for case in cases] == ["ld-clean-a", "ld-clean-b"]


def test_load_stub_findings_precedence_and_filtering(tmp_path: Path) -> None:
    assert load_stub_findings(tmp_path, "ld-bug-1", repeat_index=1) == []
    (tmp_path / "ld-bug-1.json").write_text(
        json.dumps({"findings": [{"path": "a.py"}, "not-a-dict"]}),
        encoding="utf-8",
    )
    assert load_stub_findings(tmp_path, "ld-bug-1", repeat_index=1) == [{"path": "a.py"}]
    (tmp_path / "ld-bug-1-repeat-2.json").write_text(
        json.dumps({"findings": [{"path": "b.py"}]}),
        encoding="utf-8",
    )
    assert load_stub_findings(tmp_path, "ld-bug-1", repeat_index=2) == [{"path": "b.py"}]


def test_maybe_configure_logfire_without_token(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.delenv("LOGFIRE_TOKEN", raising=False)
    maybe_configure_logfire()  # must not raise


def test_maybe_configure_logfire_without_logfire_installed(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv("LOGFIRE_TOKEN", "test-token")
    monkeypatch.setitem(sys.modules, "logfire", None)  # forces ImportError on import
    maybe_configure_logfire()  # must not raise


# --- split / compare guards ---------------------------------------------------


def test_split_rejects_degenerate_fraction() -> None:
    with pytest.raises(ValueError, match="between 0 and 1"):
        split_cases([_clean_case("ld-clean-a")], holdout_fraction=1.0)


def test_noise_floor_requires_two_runs() -> None:
    with pytest.raises(ValueError, match="two baseline runs"):
        measure_noise_floor([_report()])


# --- runner glue --------------------------------------------------------------


def test_require_live_approval() -> None:
    require_live_approval(live=False, assume_yes=False)
    require_live_approval(live=True, assume_yes=True)
    with pytest.raises(LiveRunRefused, match="requires --yes"):
        require_live_approval(live=True, assume_yes=False)


def test_filter_cases_for_run_holdout() -> None:
    cases = [_clean_case(f"ld-clean-{index}") for index in range(6)]
    assert filter_cases_for_run(cases, seed=1379, include_holdout=True) == cases
    train = filter_cases_for_run(cases, seed=1379, include_holdout=False)
    split = split_cases(cases, seed=1379)
    assert {case.case_id for case in train} == set(split.train_ids)


def test_estimate_cost_scales_with_repeats() -> None:
    cases = [_clean_case("ld-clean-a"), _clean_case("ld-clean-b")]
    assert estimate_cost(cases, repeats=5).reviews == 10


def test_run_detection_eval_live_not_enabled(tmp_path: Path) -> None:
    config = RunConfig(
        cases_dir=tmp_path / "cases",
        stub_dir=tmp_path / "stub",
        source_repo=tmp_path,
        live=True,
    )
    with pytest.raises(LiveRunRefused, match="not enabled"):
        run_detection_eval(config, assume_yes=True)


# --- results writer -----------------------------------------------------------


def test_write_run_results_json_and_markdown(tmp_path: Path) -> None:
    json_path, md_path = write_run_results(
        _report(),
        results_dir=tmp_path / "results",
        extra={"cost_estimate": "cases=1", "live": False},
    )
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["kind"] == "live_detection_eval"
    assert payload["report"]["recall"] == 0.5
    assert payload["cost_estimate"] == "cases=1"
    markdown = md_path.read_text(encoding="utf-8")
    assert "- recall: 0.500 (Wilson 95% 0.400-0.600)" in markdown
    assert "- mode: **stub**" in markdown
    assert "- model pin: `stub/no-model`" in markdown
