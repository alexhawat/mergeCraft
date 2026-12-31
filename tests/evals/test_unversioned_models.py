"""A campaign model without a fixed version is declared, disclosed and gated."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from evals.quality_report import render_quality_report
from evals.synthetic_campaign import MODELS, SyntheticCampaign, build, write_runs
from pydantic import ValidationError

from mergecraft.evals.campaign import BenchmarkCampaignManifest
from mergecraft.evals.release import check_published_detection

if TYPE_CHECKING:
    from pathlib import Path

FLOATING = MODELS[1]


def _campaign(tmp_path: Path, *unversioned: str) -> tuple[SyntheticCampaign, str]:
    campaign = build(
        tmp_path / "campaign",
        clean=30,
        defective=30,
        synthetic=False,
        unversioned_models=unversioned,
    )
    summary = write_runs(campaign)
    cases = json.loads(campaign.case_list_path.read_text(encoding="utf-8"))
    return campaign, render_quality_report(summary, cases)


def test_a_declared_model_is_disclosed_and_passes_the_gate(tmp_path: Path) -> None:
    campaign, page = _campaign(tmp_path, FLOATING)
    disclosures = [line for line in page.splitlines() if "is not a fixed version" in line]
    assert len(disclosures) == 1
    assert FLOATING in disclosures[0]
    assert "None" not in disclosures[0], "the run dates must be stated"
    check = check_published_detection(campaign.root)
    assert check.passed, check.reason


def test_the_gate_refuses_a_summary_that_hides_a_declared_model(tmp_path: Path) -> None:
    campaign, _ = _campaign(tmp_path, FLOATING)
    summary = json.loads(campaign.summary_path.read_text(encoding="utf-8"))
    del summary["unversioned_models"]
    campaign.summary_path.write_text(json.dumps(summary), encoding="utf-8")
    check = check_published_detection(campaign.root)
    assert not check.passed
    assert "does not disclose the manifest's unversioned models" in check.reason


@pytest.mark.parametrize("field", ["campaign_date", "last_run_date"])
@pytest.mark.parametrize("value", [None, "1999-01-01"])
def test_the_gate_refuses_missing_or_wrong_run_dates(
    tmp_path: Path, field: str, value: str | None
) -> None:
    campaign, _ = _campaign(tmp_path, FLOATING)
    summary = json.loads(campaign.summary_path.read_text(encoding="utf-8"))
    summary[field] = value
    campaign.summary_path.write_text(json.dumps(summary), encoding="utf-8")
    check = check_published_detection(campaign.root)
    assert not check.passed
    assert "does not state the run dates of its unversioned models" in check.reason


def test_versioned_models_get_no_disclosure(tmp_path: Path) -> None:
    campaign, page = _campaign(tmp_path)
    assert "is not a fixed version" not in page
    assert "unversioned_models" not in json.loads(campaign.summary_path.read_text(encoding="utf-8"))
    check = check_published_detection(campaign.root)
    assert check.passed, check.reason


@pytest.mark.parametrize("declared", [["openai/not-in-the-campaign"], [FLOATING, FLOATING]])
def test_a_manifest_may_only_name_its_own_models_once(tmp_path: Path, declared: list[str]) -> None:
    campaign = build(tmp_path / "campaign")
    document = json.loads(campaign.manifest_path.read_text(encoding="utf-8"))
    document["unversioned_models"] = declared
    with pytest.raises(ValidationError, match="must name distinct models of the campaign"):
        BenchmarkCampaignManifest.model_validate(document)
