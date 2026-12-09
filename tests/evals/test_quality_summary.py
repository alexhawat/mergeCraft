"""The campaign summary reports unsafe approvals and false blocks with intervals.

Unsafe-approval rate is defective reviews that approved over completed defective
reviews; false-block rate is clean reviews that requested changes over completed
clean reviews. Both carry the existing case-clustered bootstrap interval and a
per-run value, and stay ``null`` with no denominator.

Synthetic fixtures only: ``tests/evals/fixtures/synthetic_campaign/``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from tests.evals.fixtures.synthetic_campaign import build, write_runs

from mergecraft.evals.live_run import ReviewVerdict


def _summary(tmp_path: Path) -> dict[str, Any]:
    campaign = build(tmp_path)
    return write_runs(campaign)


def test_unsafe_approval_and_false_block_rates_match_the_fixture_verdicts(
    tmp_path: Path,
) -> None:
    summary = _summary(tmp_path)
    assert len(summary["providers"]) == 2
    assert [provider["unsafe_approval_rate"] for provider in summary["providers"]] == pytest.approx(
        [0.75, 0.75]
    )
    assert [provider["false_block_rate"] for provider in summary["providers"]] == pytest.approx(
        [0.25, 0.25]
    )
    assert [
        [run["unsafe_approval_rate"] for run in provider["per_run"]]
        for provider in summary["providers"]
    ] == [pytest.approx([0.75, 0.75, 0.75]), pytest.approx([0.75, 0.75, 0.75])]
    assert [
        [run["false_block_rate"] for run in provider["per_run"]]
        for provider in summary["providers"]
    ] == [pytest.approx([0.25, 0.25, 0.25]), pytest.approx([0.25, 0.25, 0.25])]


def test_the_new_rates_carry_case_clustered_intervals(tmp_path: Path) -> None:
    provider = _summary(tmp_path)["providers"][0]
    for name, point in (
        ("unsafe_approval_rate", 0.75),
        ("false_block_rate", 0.25),
    ):
        interval = provider[f"{name}_interval_95"]
        assert interval is not None
        low, high = interval
        assert 0.0 <= low <= point <= high <= 1.0


def test_resummarizing_the_same_runs_is_byte_identical(tmp_path: Path) -> None:
    from evals.repeated_detection import summarize_campaign

    campaign = build(tmp_path)
    first = write_runs(campaign)
    second = summarize_campaign(campaign.protocol_path, campaign.results_dir)
    # The fixture summary carries the synthetic marker; the production summary
    # is otherwise a pure function of the recorded runs.
    assert json.dumps(
        {key: value for key, value in first.items() if key != "synthetic"}, sort_keys=True
    ) == json.dumps(second, sort_keys=True)


def test_a_rate_with_no_denominator_is_null() -> None:
    from evals.repeated_detection import _ratio

    assert _ratio(0, 0) is None


def test_location_scoring_summarizes_without_a_judge_receipt(tmp_path: Path) -> None:
    campaign = build(tmp_path)
    manifest = json.loads(campaign.manifest_path.read_text(encoding="utf-8"))
    assert manifest["scoring"] == "location"
    assert "judge_calibration_receipt_path" not in manifest
    summary = write_runs(campaign)
    assert summary["providers"]


def test_judge_scoring_without_a_calibration_receipt_is_refused(tmp_path: Path) -> None:
    from evals.repeated_detection import summarize_campaign

    campaign = build(tmp_path)
    manifest = json.loads(campaign.manifest_path.read_text(encoding="utf-8"))
    manifest["scoring"] = "judge"
    campaign.manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    protocol = json.loads(campaign.protocol_path.read_text(encoding="utf-8"))
    import hashlib

    protocol["campaign_sha256"] = hashlib.sha256(campaign.manifest_path.read_bytes()).hexdigest()
    campaign.protocol_path.write_text(json.dumps(protocol), encoding="utf-8")
    with pytest.raises(ValueError, match="requires a judge calibration receipt"):
        summarize_campaign(campaign.protocol_path, campaign.results_dir)


def test_a_comment_verdict_is_not_an_unsafe_approval(tmp_path: Path) -> None:
    campaign = build(tmp_path)
    manifest = json.loads(campaign.manifest_path.read_text(encoding="utf-8"))
    verdicts: dict[str, ReviewVerdict] = {case["case_id"]: "comment" for case in manifest["cases"]}
    summary = write_runs(campaign, verdicts=verdicts)
    assert [provider["unsafe_approval_rate"] for provider in summary["providers"]] == (
        pytest.approx([0.0, 0.0])
    )
    assert [provider["false_block_rate"] for provider in summary["providers"]] == pytest.approx(
        [0.0, 0.0]
    )


def test_an_unrecorded_verdict_leaves_both_rates_undefined(tmp_path: Path) -> None:
    campaign = build(tmp_path)
    manifest = json.loads(campaign.manifest_path.read_text(encoding="utf-8"))
    verdicts: dict[str, ReviewVerdict] = {case["case_id"]: "none" for case in manifest["cases"]}
    summary = write_runs(campaign, verdicts=verdicts)
    assert [provider["unsafe_approval_rate"] for provider in summary["providers"]] == [None, None]
    assert [provider["false_block_rate"] for provider in summary["providers"]] == [None, None]
    assert [provider["unsafe_approval_rate_interval_95"] for provider in summary["providers"]] == [
        None,
        None,
    ]
