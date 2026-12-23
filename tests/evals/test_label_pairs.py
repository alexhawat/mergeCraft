"""Two independent adjudicators, their agreement, and the written resolution.

A publishable label receipt names two raters, pins each rater's independent
label file, records the agreement computed from those files, and pins a
resolution that covers every disagreement. One rater, an unresolved
disagreement, a resolution that disagrees with the frozen baseline, or a label
file written after the first run all refuse publication. A `1.0.0` receipt
stays readable but cannot be published.

Synthetic fixtures only: ``tests/evals/fixtures/synthetic_campaign/``.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from tests.evals.fixtures.synthetic_campaign import (
    RATER_A,
    RATER_B,
    SyntheticCampaign,
    build,
)


def _campaign(tmp_path: Path) -> SyntheticCampaign:
    return build(tmp_path)


def _manifest(campaign: SyntheticCampaign) -> Any:
    from mergecraft.evals.publication import BenchmarkCampaignManifest

    return BenchmarkCampaignManifest.model_validate_json(campaign.manifest_path.read_bytes())


def _receipt_payload(campaign: SyntheticCampaign) -> dict[str, Any]:
    return json.loads(campaign.receipt_path.read_text(encoding="utf-8"))


def _write_receipt(campaign: SyntheticCampaign, payload: dict[str, Any]) -> None:
    """Rewrite the receipt and re-pin it in the manifest (fixture mutation only)."""
    campaign.receipt_path.write_text(json.dumps(payload), encoding="utf-8")
    manifest = json.loads(campaign.manifest_path.read_text(encoding="utf-8"))
    manifest["detection_label_receipt_sha256"] = hashlib.sha256(
        campaign.receipt_path.read_bytes()
    ).hexdigest()
    campaign.manifest_path.write_text(json.dumps(manifest), encoding="utf-8")


def _load(campaign: SyntheticCampaign, *, first_run_at: datetime | None = None) -> Any:
    from mergecraft.evals.publication import load_label_receipt

    return load_label_receipt(
        _manifest(campaign), manifest_root=campaign.root, first_run_at=first_run_at
    )


def test_two_rater_receipt_validates_with_recomputed_agreement(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    receipt = _load(campaign)
    assert receipt.schema_version == "1.1.0"
    assert receipt.raters == [RATER_A, RATER_B]
    assert receipt.agreement is not None
    assert receipt.agreement.case_kappa == pytest.approx(0.75)
    assert receipt.agreement.location_agreement == pytest.approx(4 / 7)


def test_agreement_is_computed_from_the_two_label_sets(tmp_path: Path) -> None:
    from mergecraft.evals.publication import compute_label_agreement

    campaign = _campaign(tmp_path)
    label_a = json.loads(campaign.label_paths[0].read_text(encoding="utf-8"))
    label_b = json.loads(campaign.label_paths[1].read_text(encoding="utf-8"))
    agreement = compute_label_agreement({RATER_A: label_a, RATER_B: label_b}, slack=3)
    assert agreement.case_kappa == pytest.approx(0.75)
    assert agreement.location_agreement == pytest.approx(4 / 7)


def test_one_rater_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    payload = _receipt_payload(campaign)
    payload["raters"] = [RATER_A]
    payload["label_sets"] = {RATER_A: payload["label_sets"][RATER_A]}
    _write_receipt(campaign, payload)
    with pytest.raises(ValueError, match="two"):
        _load(campaign)


def test_equal_logins_are_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    payload = _receipt_payload(campaign)
    payload["raters"] = [RATER_A, RATER_A]
    payload["label_sets"] = {RATER_A: payload["label_sets"][RATER_A]}
    _write_receipt(campaign, payload)
    with pytest.raises(ValueError, match="distinct"):
        _load(campaign)


def test_an_unresolved_disagreement_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    resolution = json.loads(campaign.resolution_path.read_text(encoding="utf-8"))
    resolution["cases"]["synthetic-case-002"]["final"] = None
    campaign.resolution_path.write_text(json.dumps(resolution), encoding="utf-8")
    payload = _receipt_payload(campaign)
    payload["resolution"]["sha256"] = hashlib.sha256(
        campaign.resolution_path.read_bytes()
    ).hexdigest()
    _write_receipt(campaign, payload)
    with pytest.raises(ValueError, match="resolution"):
        _load(campaign)


def test_a_resolution_that_differs_from_the_frozen_baseline_is_refused(
    tmp_path: Path,
) -> None:
    campaign = _campaign(tmp_path)
    resolution = json.loads(campaign.resolution_path.read_text(encoding="utf-8"))
    resolution["cases"]["synthetic-case-003"]["final"]["locations"] = ["lib/util.js:99"]
    campaign.resolution_path.write_text(json.dumps(resolution), encoding="utf-8")
    payload = _receipt_payload(campaign)
    payload["resolution"]["sha256"] = hashlib.sha256(
        campaign.resolution_path.read_bytes()
    ).hexdigest()
    _write_receipt(campaign, payload)
    with pytest.raises(ValueError, match="baseline"):
        _load(campaign)


def test_a_label_file_dated_after_the_first_run_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    with pytest.raises(ValueError, match="first run"):
        _load(campaign, first_run_at=datetime(2026, 12, 8, 9, 0, tzinfo=UTC))


def test_a_1_0_0_receipt_loads_but_cannot_be_published(tmp_path: Path) -> None:
    from mergecraft.evals.publication import DetectionLabelReceipt

    campaign = _campaign(tmp_path)
    payload = _receipt_payload(campaign)
    payload["schema_version"] = "1.0.0"
    payload["adjudicator_login"] = RATER_A
    _write_receipt(campaign, payload)
    assert DetectionLabelReceipt.model_validate_json(campaign.receipt_path.read_bytes())
    with pytest.raises(ValueError, match=r"1\.0\.0"):
        _load(campaign)


def _rewrite_resolution(campaign: SyntheticCampaign, resolution: dict[str, Any]) -> None:
    campaign.resolution_path.write_text(json.dumps(resolution), encoding="utf-8")
    payload = _receipt_payload(campaign)
    payload["resolution"]["sha256"] = hashlib.sha256(
        campaign.resolution_path.read_bytes()
    ).hexdigest()
    _write_receipt(campaign, payload)


def test_a_resolution_without_a_resolver_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    resolution = json.loads(campaign.resolution_path.read_text(encoding="utf-8"))
    resolution["resolved_by"] = ""
    _rewrite_resolution(campaign, resolution)
    with pytest.raises(ValueError, match="who resolved"):
        _load(campaign)


def test_a_malformed_final_label_is_refused_with_a_reason(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    resolution = json.loads(campaign.resolution_path.read_text(encoding="utf-8"))
    resolution["cases"]["synthetic-case-003"]["final"] = "clean"
    _rewrite_resolution(campaign, resolution)
    with pytest.raises(ValueError, match="malformed final label"):
        _load(campaign)


def test_a_naive_label_timestamp_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    receipt = _receipt_payload(campaign)
    for rater, pin in receipt["label_sets"].items():
        path = campaign.root / pin["path"]
        labels = json.loads(path.read_text(encoding="utf-8"))
        labels["labeled_at"] = "2026-12-08T10:00:00"
        path.write_text(json.dumps(labels), encoding="utf-8")
        pin["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        del rater
    _write_receipt(campaign, receipt)
    with pytest.raises(ValueError, match="timezone"):
        _load(campaign)


def test_a_label_set_missing_a_case_is_refused(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    receipt = _receipt_payload(campaign)
    pin = receipt["label_sets"][RATER_A]
    path = campaign.root / pin["path"]
    labels = json.loads(path.read_text(encoding="utf-8"))
    del labels["cases"]["synthetic-case-003"]
    path.write_text(json.dumps(labels), encoding="utf-8")
    pin["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    _write_receipt(campaign, receipt)
    with pytest.raises(ValueError, match="does not cover"):
        _load(campaign)


def _disputed_case(campaign: SyntheticCampaign) -> str:
    resolution = json.loads(campaign.resolution_path.read_text(encoding="utf-8"))
    return next(case_id for case_id in resolution["cases"] if case_id.endswith("002"))


def test_one_rater_alone_cannot_settle_a_disagreement(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    resolution = json.loads(campaign.resolution_path.read_text(encoding="utf-8"))
    disputed = _disputed_case(campaign)
    resolution["resolved_by"] = RATER_A
    resolution["cases"][disputed]["agreed_by"] = [RATER_A]
    _rewrite_resolution(campaign, resolution)
    error: str | None = None
    try:
        _load(campaign)
    except ValueError as exc:
        error = str(exc)
    assert error is not None
    assert "both raters" in error


def test_a_resolver_naming_both_raters_requires_both_in_agreed_by(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    resolution = json.loads(campaign.resolution_path.read_text(encoding="utf-8"))
    disputed = _disputed_case(campaign)
    resolution["resolved_by"] = f"{RATER_A} and {RATER_B}"
    resolution["cases"][disputed]["agreed_by"] = [RATER_A]
    _rewrite_resolution(campaign, resolution)
    error: str | None = None
    try:
        _load(campaign)
    except ValueError as exc:
        error = str(exc)
    assert error is not None
    assert "both raters" in error


def test_both_raters_in_agreed_by_passes(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    resolution = json.loads(campaign.resolution_path.read_text(encoding="utf-8"))
    disputed = _disputed_case(campaign)
    assert resolution["cases"][disputed]["agreed_by"] == [RATER_A, RATER_B]
    assert _load(campaign).raters == [RATER_A, RATER_B]


def test_a_third_person_can_settle_a_disagreement(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    resolution = json.loads(campaign.resolution_path.read_text(encoding="utf-8"))
    disputed = _disputed_case(campaign)
    resolution["resolved_by"] = "third-party-reviewer"
    resolution["cases"][disputed]["agreed_by"] = ["third-party-reviewer"]
    _rewrite_resolution(campaign, resolution)
    payload = _receipt_payload(campaign)
    payload["label_status"] = "independently_adjudicated"
    _write_receipt(campaign, payload)
    assert _load(campaign).raters == [RATER_A, RATER_B]


def test_jointly_adjudicated_status_is_accepted(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    payload = _receipt_payload(campaign)
    payload["label_status"] = "jointly_adjudicated"
    _write_receipt(campaign, payload)
    error: str | None = None
    try:
        receipt = _load(campaign)
    except ValueError as exc:
        error = str(exc)
        receipt = None
    assert error is None, error
    assert receipt is not None
    assert receipt.label_status == "jointly_adjudicated"


def test_a_campaign_case_accepts_jointly_adjudicated(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    manifest = json.loads(campaign.manifest_path.read_text(encoding="utf-8"))
    manifest["cases"][0]["label_status"] = "jointly_adjudicated"
    campaign.manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    error: str | None = None
    try:
        _manifest(campaign)
    except ValueError as exc:
        error = str(exc)
    assert error is None, error


def test_agreement_includes_raw_case_agreement(tmp_path: Path) -> None:
    from mergecraft.evals.publication import compute_label_agreement

    campaign = _campaign(tmp_path)
    label_a = json.loads(campaign.label_paths[0].read_text(encoding="utf-8"))
    label_b = json.loads(campaign.label_paths[1].read_text(encoding="utf-8"))
    agreement = compute_label_agreement({RATER_A: label_a, RATER_B: label_b}, slack=3)
    assert agreement.model_dump().get("raw_agreement") == pytest.approx(7 / 8)


def _perfect_agreement_payload(campaign: SyntheticCampaign) -> dict[str, Any]:
    """Rewrite the fixture to identical label sets and a blank resolution."""
    from mergecraft.evals.publication import compute_label_agreement

    labels_a = json.loads(campaign.label_paths[0].read_text(encoding="utf-8"))
    identical = json.loads(json.dumps(labels_a))
    identical["rater"] = RATER_B
    campaign.label_paths[1].write_text(json.dumps(identical), encoding="utf-8")
    payload = _receipt_payload(campaign)
    payload["label_sets"][RATER_B]["sha256"] = hashlib.sha256(
        campaign.label_paths[1].read_bytes()
    ).hexdigest()
    agreement = compute_label_agreement({RATER_A: labels_a, RATER_B: identical}, slack=3)
    payload["agreement"] = agreement.model_dump(mode="json")
    resolution = json.loads(campaign.resolution_path.read_text(encoding="utf-8"))
    resolution["resolved_by"] = ""
    resolution["resolved_at"] = ""
    for case_id, entry in resolution["cases"].items():
        entry["final"] = dict(labels_a["cases"][case_id])
        entry["discussion"] = None
        entry["agreed_by"] = [RATER_A, RATER_B]
        entry["date"] = None
    campaign.resolution_path.write_text(json.dumps(resolution), encoding="utf-8")
    payload["resolution"]["sha256"] = hashlib.sha256(
        campaign.resolution_path.read_bytes()
    ).hexdigest()
    return payload


def test_perfect_agreement_needs_no_resolution(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    payload = _perfect_agreement_payload(campaign)
    payload["label_status"] = "unanimous"
    _write_receipt(campaign, payload)
    error: str | None = None
    try:
        receipt = _load(campaign)
    except ValueError as exc:
        error = str(exc)
        receipt = None
    assert error is None, error
    assert receipt is not None
    assert receipt.label_status == "unanimous"


def test_perfect_agreement_refuses_a_non_unanimous_status(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    payload = _perfect_agreement_payload(campaign)
    payload["label_status"] = "independently_adjudicated"
    _write_receipt(campaign, payload)
    error: str | None = None
    try:
        _load(campaign)
    except ValueError as exc:
        error = str(exc)
    assert error is not None
    assert "label_status" in error


def test_freeze_records_unanimous_status_for_identical_label_sets(tmp_path: Path) -> None:
    from evals.adjudication_pair import freeze_receipt

    campaign = _campaign(tmp_path)
    _perfect_agreement_payload(campaign)
    manifest = _manifest(campaign)
    receipt = freeze_receipt(
        manifest_path=campaign.manifest_path,
        cases_path=campaign.case_list_path,
        labels_a=campaign.label_paths[0],
        labels_b=campaign.label_paths[1],
        resolution_path=campaign.resolution_path,
        output_path=campaign.root / "receipts" / "frozen-unanimous.json",
        slack=manifest.scoring_line_slack,
    )
    assert receipt.get("label_status") == "unanimous"


def test_freeze_records_joint_settlement_when_a_rater_resolves(tmp_path: Path) -> None:
    from evals.adjudication_pair import freeze_receipt

    campaign = _campaign(tmp_path)
    manifest = _manifest(campaign)
    receipt = freeze_receipt(
        manifest_path=campaign.manifest_path,
        cases_path=campaign.case_list_path,
        labels_a=campaign.label_paths[0],
        labels_b=campaign.label_paths[1],
        resolution_path=campaign.resolution_path,
        output_path=campaign.root / "receipts" / "frozen-by-raters.json",
        slack=manifest.scoring_line_slack,
    )
    assert receipt.get("label_status") == "jointly_adjudicated"
    assert receipt.get("raters") == [RATER_A, RATER_B]


def test_freeze_records_independent_settlement_for_a_third_person(tmp_path: Path) -> None:
    from evals.adjudication_pair import freeze_receipt

    campaign = _campaign(tmp_path)
    resolution = json.loads(campaign.resolution_path.read_text(encoding="utf-8"))
    disputed = _disputed_case(campaign)
    resolution["resolved_by"] = "third-party-reviewer"
    resolution["cases"][disputed]["agreed_by"] = ["third-party-reviewer"]
    campaign.resolution_path.write_text(json.dumps(resolution), encoding="utf-8")
    manifest = _manifest(campaign)
    receipt = freeze_receipt(
        manifest_path=campaign.manifest_path,
        cases_path=campaign.case_list_path,
        labels_a=campaign.label_paths[0],
        labels_b=campaign.label_paths[1],
        resolution_path=campaign.resolution_path,
        output_path=campaign.root / "receipts" / "frozen-third.json",
        slack=manifest.scoring_line_slack,
    )
    assert receipt.get("label_status") == "independently_adjudicated"


def test_a_receipt_status_must_match_the_resolution_resolver(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    resolution = json.loads(campaign.resolution_path.read_text(encoding="utf-8"))
    disputed = _disputed_case(campaign)
    resolution["resolved_by"] = "third-party-reviewer"
    resolution["cases"][disputed]["agreed_by"] = ["third-party-reviewer"]
    _rewrite_resolution(campaign, resolution)
    error: str | None = None
    try:
        _load(campaign)
    except ValueError as exc:
        error = str(exc)
    assert error is not None
    assert "label_status" in error


def test_an_independently_adjudicated_receipt_cannot_name_a_rater(tmp_path: Path) -> None:
    campaign = _campaign(tmp_path)
    payload = _receipt_payload(campaign)
    payload["label_status"] = "independently_adjudicated"
    _write_receipt(campaign, payload)
    error: str | None = None
    try:
        _load(campaign)
    except ValueError as exc:
        error = str(exc)
    assert error is not None
    assert "label_status" in error
