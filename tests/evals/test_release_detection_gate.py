"""The release gate can require a published detection result.

``mergecraft eval gate --require-published-detection <dir>`` exits non-zero and
names the reason unless the directory carries a summary that validates, input
hashes that match, three complete runs per provider, a two-rater `1.1.0` label
receipt, the release-bar case counts, and no synthetic marker. Without the flag
the gate behaves exactly as before.

Synthetic fixtures only: ``tests/evals/fixtures/synthetic_campaign/``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from tests.evals.fixtures.synthetic_campaign import (
    RATER_A,
    REPETITIONS,
    SyntheticCampaign,
    build,
    write_runs,
)
from typer.testing import CliRunner

from mergecraft.cli.app import app


def _published(tmp_path: Path, *, clean: int = 4, defective: int = 4) -> SyntheticCampaign:
    campaign = build(tmp_path, clean=clean, defective=defective)
    write_runs(campaign)
    return campaign


def _gate(directory: Path) -> Any:
    return CliRunner().invoke(
        app, ["eval", "gate", "--require-published-detection", str(directory)]
    )


def _summary(campaign: SyntheticCampaign) -> dict[str, Any]:
    return json.loads(campaign.summary_path.read_text(encoding="utf-8"))


def _write_summary(campaign: SyntheticCampaign, summary: dict[str, Any]) -> None:
    campaign.summary_path.write_text(json.dumps(summary), encoding="utf-8")


def _run_files(campaign: SyntheticCampaign) -> list[Path]:
    return sorted(
        path
        for path in campaign.results_dir.glob("repeat-*.json")
        if not path.name.endswith(".receipt.json")
    )


def _rethash_run(campaign: SyntheticCampaign, path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload), encoding="utf-8")
    summary = _summary(campaign)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    summary["input_result_sha256"][path.name] = digest
    receipt_path = path.with_suffix(".receipt.json")
    if receipt_path.is_file():
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        receipt["result_sha256"] = digest
        receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
        summary["input_result_sha256"][receipt_path.name] = hashlib.sha256(
            receipt_path.read_bytes()
        ).hexdigest()
    _write_summary(campaign, summary)


def _rewrite_receipt(campaign: SyntheticCampaign, payload: dict[str, Any]) -> None:
    campaign.receipt_path.write_text(json.dumps(payload), encoding="utf-8")
    manifest = json.loads(campaign.manifest_path.read_text(encoding="utf-8"))
    manifest["detection_label_receipt_sha256"] = hashlib.sha256(
        campaign.receipt_path.read_bytes()
    ).hexdigest()
    campaign.manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    # Re-pin the rewritten manifest in the summary, as a real run would.
    if campaign.summary_path.is_file():
        summary = _summary(campaign)
        summary["campaign_sha256"] = hashlib.sha256(campaign.manifest_path.read_bytes()).hexdigest()
        _write_summary(campaign, summary)


def test_a_missing_directory_is_refused(tmp_path: Path) -> None:
    result = _gate(tmp_path / "absent")
    assert result.exit_code != 0
    assert "does not exist" in result.stdout + result.stderr


def test_a_synthetic_campaign_is_refused(tmp_path: Path) -> None:
    campaign = _published(tmp_path, clean=30, defective=30)
    result = _gate(campaign.root)
    assert result.exit_code != 0
    assert "synthetic" in (result.stdout + result.stderr)


def test_a_hash_mismatch_is_refused(tmp_path: Path) -> None:
    campaign = _published(tmp_path)
    run = _run_files(campaign)[0]
    run.write_text(run.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    result = _gate(campaign.root)
    assert result.exit_code != 0
    assert "hash" in (result.stdout + result.stderr).lower()


def test_two_runs_instead_of_three_are_refused(tmp_path: Path) -> None:
    campaign = _published(tmp_path)
    summary = _summary(campaign)
    for run in _run_files(campaign):
        if f"repeat-{REPETITIONS:03d}-" in run.name:
            for name in (run.name, run.with_suffix(".receipt.json").name):
                summary["input_result_sha256"].pop(name, None)
            run.unlink()
            run.with_suffix(".receipt.json").unlink()
    _write_summary(campaign, summary)
    result = _gate(campaign.root)
    assert result.exit_code != 0
    assert "complete runs" in (result.stdout + result.stderr)


def test_a_run_without_detection_is_refused(tmp_path: Path) -> None:
    campaign = _published(tmp_path)
    run = _run_files(campaign)[0]
    payload = json.loads(run.read_text(encoding="utf-8"))
    payload["detection"] = None
    _rethash_run(campaign, run, payload)
    result = _gate(campaign.root)
    assert result.exit_code != 0
    assert "detection" in (result.stdout + result.stderr).lower()


def test_a_single_rater_receipt_is_refused(tmp_path: Path) -> None:
    campaign = _published(tmp_path)
    receipt = json.loads(campaign.receipt_path.read_text(encoding="utf-8"))
    receipt["raters"] = [RATER_A]
    receipt["label_sets"] = {RATER_A: receipt["label_sets"][RATER_A]}
    _rewrite_receipt(campaign, receipt)
    result = _gate(campaign.root)
    assert result.exit_code != 0
    assert "two" in (result.stdout + result.stderr).lower()


def test_a_campaign_below_the_release_bar_is_refused(tmp_path: Path) -> None:
    campaign = _published(tmp_path)
    result = _gate(campaign.root)
    assert result.exit_code != 0
    assert "below_release_bar" in (result.stdout + result.stderr)


def test_the_gate_without_the_flag_is_unchanged() -> None:
    latest = Path("evals/results/latest.json")
    result = CliRunner().invoke(
        app,
        ["eval", "gate", "--baseline", str(latest), "--candidate", str(latest)],
    )
    assert result.exit_code == 0, result.stdout + result.stderr
    assert "bank is healthy" in result.stdout + result.stderr


def test_a_summary_from_another_campaign_is_refused(tmp_path: Path) -> None:
    campaign = _published(tmp_path)
    summary = _summary(campaign)
    summary["campaign_id"] = "campaign-from-elsewhere"
    _write_summary(campaign, summary)
    result = _gate(campaign.root)
    assert result.exit_code != 0
    assert "different campaigns" in (result.stdout + result.stderr)


def test_a_summary_missing_a_provider_is_refused(tmp_path: Path) -> None:
    campaign = _published(tmp_path)
    summary = _summary(campaign)
    summary["providers"] = summary["providers"][:1]
    _write_summary(campaign, summary)
    result = _gate(campaign.root)
    assert result.exit_code != 0
    assert "providers do not match" in (result.stdout + result.stderr)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _repratar_labels(campaign: SyntheticCampaign, *, labeled_at: str) -> None:
    receipt = json.loads(campaign.receipt_path.read_text(encoding="utf-8"))
    for rater, pin in receipt["label_sets"].items():
        path = campaign.root / pin["path"]
        labels = json.loads(path.read_text(encoding="utf-8"))
        labels["labeled_at"] = labeled_at
        path.write_text(json.dumps(labels), encoding="utf-8")
        pin["sha256"] = _sha(path)
        del rater
    _rewrite_receipt(campaign, receipt)


def test_a_run_with_ineligible_labels_is_refused(tmp_path: Path) -> None:
    campaign = _published(tmp_path)
    run = _run_files(campaign)[0]
    payload = json.loads(run.read_text(encoding="utf-8"))
    payload["detection"]["calibration"]["eligible"] = False
    _rethash_run(campaign, run, payload)
    result = _gate(campaign.root)
    assert result.exit_code != 0
    assert "independently adjudicated" in (result.stdout + result.stderr)


def test_a_run_without_an_immutable_identity_is_refused(tmp_path: Path) -> None:
    campaign = _published(tmp_path)
    run = _run_files(campaign)[0]
    payload = json.loads(run.read_text(encoding="utf-8"))
    payload["detection"]["execution_identity"]["pin_provenance"] = None
    _rethash_run(campaign, run, payload)
    result = _gate(campaign.root)
    assert result.exit_code != 0
    assert "immutable execution identity" in (result.stdout + result.stderr)


def test_a_run_recorded_on_another_corpus_is_refused(tmp_path: Path) -> None:
    campaign = _published(tmp_path)
    run = _run_files(campaign)[0]
    payload = json.loads(run.read_text(encoding="utf-8"))
    payload["pins"]["corpus_commit"] = "d" * 40
    _rethash_run(campaign, run, payload)
    result = _gate(campaign.root)
    assert result.exit_code != 0
    assert "different corpus" in (result.stdout + result.stderr)


def test_a_run_that_skipped_manifest_cases_is_refused(tmp_path: Path) -> None:
    campaign = _published(tmp_path)
    run = _run_files(campaign)[0]
    payload = json.loads(run.read_text(encoding="utf-8"))
    payload["detection"]["cases_run"] = 1
    _rethash_run(campaign, run, payload)
    result = _gate(campaign.root)
    assert result.exit_code != 0
    assert "every manifest case" in (result.stdout + result.stderr)


def test_three_copies_of_one_run_are_refused(tmp_path: Path) -> None:
    campaign = _published(tmp_path)
    summary = _summary(campaign)
    by_name = {path.name: path for path in _run_files(campaign)}
    for provider in ("anthropic", "openai"):
        source = by_name[f"repeat-001-{provider}.json"]
        for repetition in (2, REPETITIONS):
            target = by_name[f"repeat-{repetition:03d}-{provider}.json"]
            target.write_bytes(source.read_bytes())
            summary["input_result_sha256"][target.name] = _sha(target)
    _write_summary(campaign, summary)
    result = _gate(campaign.root)
    assert result.exit_code != 0
    assert "does not match its result set" in (result.stdout + result.stderr)


def test_labels_written_after_the_first_run_are_refused(tmp_path: Path) -> None:
    campaign = _published(tmp_path)
    _repratar_labels(campaign, labeled_at="2027-01-01T00:00:00Z")
    result = _gate(campaign.root)
    assert result.exit_code != 0
    assert "after the first run" in (result.stdout + result.stderr)


def test_a_separate_manifest_root_is_accepted(tmp_path: Path) -> None:
    from mergecraft.evals.release import check_published_detection

    campaign = _published(tmp_path)
    results = tmp_path / "published"
    (results / "runs").mkdir(parents=True)
    (results / "summary.json").write_bytes(campaign.summary_path.read_bytes())
    for path in campaign.results_dir.iterdir():
        if path.is_file():
            (results / "runs" / path.name).write_bytes(path.read_bytes())
    check = check_published_detection(results, manifest_root=campaign.root)
    assert check.passed is False
    assert check.reason.startswith("below_release_bar")


def test_publish_benchmark_refuses_a_synthetic_campaign(tmp_path: Path) -> None:
    from mergecraft.evals.publication import build_publication

    campaign = _published(tmp_path)
    results = _run_files(campaign)
    with pytest.raises(ValueError, match="synthetic"):
        build_publication(campaign.manifest_path, [results[0], results[1]])


def test_a_summary_from_another_manifest_is_refused(tmp_path: Path) -> None:
    campaign = _published(tmp_path)
    summary = _summary(campaign)
    summary["campaign_sha256"] = "e" * 64
    _write_summary(campaign, summary)
    result = _gate(campaign.root)
    assert result.exit_code != 0
    assert "sealed manifest" in (result.stdout + result.stderr)


def test_a_summary_from_another_corpus_is_refused(tmp_path: Path) -> None:
    campaign = _published(tmp_path)
    summary = _summary(campaign)
    summary["corpus_commit"] = "f" * 40
    _write_summary(campaign, summary)
    result = _gate(campaign.root)
    assert result.exit_code != 0
    assert "sealed manifest" in (result.stdout + result.stderr)
