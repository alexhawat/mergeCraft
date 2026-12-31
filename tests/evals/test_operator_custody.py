"""An operator who keeps the private files while labelling is disclosed and gated."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from evals.quality_report import render_quality_report
from evals.synthetic_campaign import SyntheticCampaign, build, write_runs

from mergecraft.evals.campaign import OPERATOR_CUSTODY_DISCLOSURE
from mergecraft.evals.release import check_published_detection

if TYPE_CHECKING:
    from pathlib import Path


def _campaign(tmp_path: Path, *, held: bool) -> tuple[SyntheticCampaign, str]:
    campaign = build(
        tmp_path / "campaign",
        clean=30,
        defective=30,
        synthetic=False,
        operator_custody=held,
    )
    summary = write_runs(campaign)
    cases = json.loads(campaign.case_list_path.read_text(encoding="utf-8"))
    return campaign, render_quality_report(summary, cases)


@pytest.mark.parametrize("held", [True, False])
def test_the_report_discloses_custody_and_passes_the_gate(tmp_path: Path, held: bool) -> None:
    campaign, page = _campaign(tmp_path, held=held)
    assert page.count(OPERATOR_CUSTODY_DISCLOSURE) == int(held)
    check = check_published_detection(campaign.root)
    assert check.passed, check.reason


@pytest.mark.parametrize("held", [True, False])
def test_the_gate_refuses_a_summary_that_contradicts_the_manifest(
    tmp_path: Path, held: bool
) -> None:
    campaign, _ = _campaign(tmp_path, held=held)
    summary = json.loads(campaign.summary_path.read_text(encoding="utf-8"))
    summary["operator_custody"] = not held
    campaign.summary_path.write_text(json.dumps(summary), encoding="utf-8")
    check = check_published_detection(campaign.root)
    assert not check.passed
    assert "does not match the manifest's operator custody disclosure" in check.reason
