"""The results page is generated from the committed summary and case list.

The page states every metric with its interval beside it, says how the labels
were matched, and regenerating it is byte-identical — the page cannot drift
from the data it claims to report. A synthetic input renders a page that says
so on its first line and can never be mistaken for a result.

Synthetic fixtures only: ``tests/evals/fixtures/synthetic_campaign/``.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from tests.evals.fixtures.synthetic_campaign import build, write_runs

from mergecraft.cli.eval_cli_output import read_json_or_jsonl

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _inputs(tmp_path: Path) -> tuple[dict[str, Any], dict[str, Any], Path]:
    campaign = build(tmp_path)
    summary = write_runs(campaign)
    case_list = read_json_or_jsonl(campaign.case_list_path)
    return summary, case_list, campaign.summary_path


def test_the_page_reports_every_metric_with_its_interval(tmp_path: Path) -> None:
    from evals.quality_report import render_quality_report

    summary, case_list, _ = _inputs(tmp_path)
    page = render_quality_report(summary, case_list)
    lowered = page.lower()
    for phrase in (
        "precision",
        "recall",
        "f1",
        "unsafe-approval",
        "false-block",
        "clean-case false-positive",
        "between-run",
        "failed attempts",
        "discarded attempts",
        "cost",
        "model pin",
        "mergecraft commit",
        "location-matched; no model judge",
    ):
        assert phrase in lowered, phrase
    data_rows = [row for row in page.splitlines() if row.startswith("| `")]
    assert data_rows
    assert all(row.lower().count("[") == 4 for row in data_rows)
    assert all(row.lower().count("]") == 4 for row in data_rows)


def test_regenerating_the_page_is_byte_identical(tmp_path: Path) -> None:
    from evals.quality_report import render_quality_report

    summary, case_list, _ = _inputs(tmp_path)
    assert render_quality_report(summary, case_list) == render_quality_report(summary, case_list)


def test_a_synthetic_input_says_so_on_the_first_line(tmp_path: Path) -> None:
    from evals.quality_report import render_quality_report

    summary, case_list, _ = _inputs(tmp_path)
    page = render_quality_report(summary, case_list)
    assert page.splitlines()[0] == "SYNTHETIC — not a result"


def test_the_check_target_detects_drift(tmp_path: Path) -> None:
    summary, case_list, _ = _inputs(tmp_path)
    summary_path = tmp_path / "summary.json"
    cases_path = tmp_path / "cases.json"
    report_path = tmp_path / "report.md"
    summary_path.write_text(json.dumps(summary), encoding="utf-8")
    cases_path.write_text(json.dumps(case_list), encoding="utf-8")

    def run_check() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "evals.quality_report",
                "check",
                str(summary_path),
                str(cases_path),
                str(report_path),
            ],
            cwd=_REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )

    assert run_check().returncode == 1  # no page yet
    generated = subprocess.run(
        [
            sys.executable,
            "-m",
            "evals.quality_report",
            "render",
            str(summary_path),
            str(cases_path),
            str(report_path),
        ],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert generated.returncode == 0, generated.stderr
    assert run_check().returncode == 0
    report_path.write_text(report_path.read_text(encoding="utf-8") + "\ndrift\n", encoding="utf-8")
    assert run_check().returncode == 1


def test_the_page_links_the_protocol_from_its_published_location(tmp_path: Path) -> None:
    from evals.quality_report import PROTOCOL_LINK, render_quality_report

    summary, case_list, _ = _inputs(tmp_path)
    page = render_quality_report(summary, case_list)
    assert PROTOCOL_LINK == "../../../../docs/eval-methodology.md#reproducible-live-campaign"
    assert f"({PROTOCOL_LINK})" in page


def test_a_case_list_without_excluded_reason_still_renders(tmp_path: Path) -> None:
    from evals.quality_report import render_quality_report

    summary, case_list, _ = _inputs(tmp_path)
    for entry in case_list["cases"]:
        entry["provenance"].pop("excluded_reason", None)
    page = render_quality_report(summary, case_list)
    assert "Languages:" in page
    assert "Python (" in page


def test_the_page_states_the_settlement_method_and_agreement_before_discussion(  # honesty: allow text-only rendered report is the output
    tmp_path: Path,
) -> None:
    from evals.quality_report import render_quality_report

    summary, case_list, _ = _inputs(tmp_path)
    page = render_quality_report(summary, case_list)
    lowered = page.lower()
    assert "settled by the two raters together" in lowered
    assert "raw agreement" in lowered
    assert "0.875" in page
    assert "weaker evidence" in lowered


def test_the_page_names_a_third_person_settlement() -> None:
    from evals.quality_report import render_quality_report

    summary = {
        "campaign_id": "synthetic-campaign-001",
        "label_receipt": {
            "label_status": "independently_adjudicated",
            "raw_agreement": 0.875,
            "case_kappa": 0.75,
            "location_agreement": 0.9,
        },
        "providers": [],
    }
    page = render_quality_report(summary, {"cases": []})
    assert "by a third person" in page.lower()


def test_the_summary_records_label_status_and_raw_agreement(tmp_path: Path) -> None:
    campaign = build(tmp_path)
    summary = write_runs(campaign)
    label_receipt = summary.get("label_receipt") or {}
    assert label_receipt.get("label_status") == "jointly_adjudicated"
    assert label_receipt.get("raw_agreement") == pytest.approx(0.875)


def test_the_page_reports_unanimous_labels_without_a_third_person() -> None:
    from evals.quality_report import render_quality_report

    summary = {
        "campaign_id": "synthetic-campaign-001",
        "label_receipt": {
            "label_status": "unanimous",
            "raw_agreement": 1.0,
            "case_kappa": 1.0,
            "location_agreement": 1.0,
        },
        "providers": [],
    }
    page = render_quality_report(summary, {"cases": []})
    lowered = page.lower()
    assert "no disagreements" in lowered
    assert "by a third person" not in lowered
    assert "weaker evidence" not in lowered
