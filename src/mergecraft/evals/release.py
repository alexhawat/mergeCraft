"""Validate a published detection campaign against the release bar.

This is the directory-level release check behind
``mergecraft eval gate --require-published-detection``. It is separate from the
tolerance-band regression comparison in :mod:`mergecraft.evals.gate`: it reads
the committed campaign (summary, manifest, two-rater receipt, label sets,
resolution and run result sets) and refuses a release unless every artifact is
present, hash-matching, non-synthetic, recorded on the manifest's corpus with an
eligible, fully pinned execution identity, repeated three times per provider,
and drawn from at least the required number of clean and defect-bearing cases.

Module: mergecraft.evals.release
Depends: mergecraft.evals.campaign, mergecraft.evals.labelling, mergecraft.evals.publication

Exports:
    Classes:
        CampaignProviderSummary — Typed view of one provider's published metrics.
        CampaignSummary — Typed view of the committed campaign summary.
        PublishedDetectionCheck — The release verdict and its reason.
    Functions:
        check_published_detection — Validate one published campaign directory.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from pathlib import Path

from mergecraft.evals.artifacts import sha256_file
from mergecraft.evals.benchmark import BenchmarkResultSet
from mergecraft.evals.campaign import BenchmarkCampaignManifest
from mergecraft.evals.labelling import load_label_receipt
from mergecraft.evals.publication import _validate_common_protocol, validate_campaign_artifacts
from mergecraft.evals.scoring import load_baseline_issues

#: Distinct cases of each class the published comparison requires.
RELEASE_BAR_CASES_PER_CLASS = 30
#: Complete recorded runs per provider the comparison requires.
RELEASE_BAR_RUNS_PER_PROVIDER = 3

_SHA256_PATTERN = r"^[0-9a-f]{64}$"


class CampaignProviderSummary(BaseModel):
    """Typed view of one provider's published metrics."""

    model_config = ConfigDict(extra="allow")

    model: str
    provider: str
    completed_reviews: int
    counts: dict[str, int | float] = Field(default_factory=dict)
    precision: float | None = None
    recall: float | None = None
    f1: float | None = None
    precision_interval_95: tuple[float, float] | None = None
    recall_interval_95: tuple[float, float] | None = None
    unsafe_approval_rate: float | None = None
    unsafe_approval_rate_interval_95: tuple[float, float] | None = None
    false_block_rate: float | None = None
    false_block_rate_interval_95: tuple[float, float] | None = None
    precision_run_stdev: float | None = None
    recall_run_stdev: float | None = None
    unsafe_approval_rate_run_stdev: float | None = None
    false_block_rate_run_stdev: float | None = None
    per_run: list[dict[str, float | None]] = Field(default_factory=list)
    clean_case_fp_rate: float | None = None
    findings_per_clean_review: float | None = None
    median_latency_seconds: float = 0.0
    cost_known_reviews: int = 0
    cost_partial_reviews: int = 0
    known_spend_usd: float | None = None
    total_cost_usd: float | None = None
    median_cost_usd: float | None = None


class CampaignSummary(BaseModel):
    """Typed view of the committed campaign summary."""

    model_config = ConfigDict(extra="allow")

    schema_version: str = "1.0.0"
    campaign_id: str
    split: str = "held-out"
    protocol_sha256: str = Field(pattern=_SHA256_PATTERN)
    campaign_sha256: str = Field(pattern=_SHA256_PATTERN)
    corpus_commit: str
    mergecraft_commit: str
    reserved_spend_usd: float = 0.0
    campaign_spend_ceiling_usd: float = 0.0
    input_result_sha256: dict[str, str]
    case_count: int
    repetitions: int
    bootstrap_samples: int = 0
    bootstrap_seed: int = 0
    label_receipt: dict[str, Any] = Field(default_factory=dict)
    providers: list[CampaignProviderSummary]
    synthetic: bool = False


class PublishedRunReceipt(BaseModel):
    """The fields of a run receipt that bind one result set to a repetition."""

    model_config = ConfigDict(extra="allow")

    protocol_sha256: str
    result_sha256: str = Field(pattern=_SHA256_PATTERN)
    repetition: int
    model: str


class PublishedDetectionCheck(BaseModel):
    """Why a published detection result may or may not gate a release."""

    model_config = ConfigDict(extra="forbid")

    passed: bool
    reason: str


def _refused(reason: str) -> PublishedDetectionCheck:
    return PublishedDetectionCheck(passed=False, reason=reason)


def _run_identity_error(
    result: BenchmarkResultSet,
    manifest: BenchmarkCampaignManifest,
    expected_model: str,
) -> str | None:
    """Return why one run is not a publishable execution, else ``None``."""
    detection = result.detection
    if detection is None:
        return f"published detection run has no detection result: {expected_model}"
    if result.skipped_reason is not None:
        return f"published detection run was skipped: {expected_model}"
    if result.pins.corpus_commit != manifest.corpus_commit:
        return f"published detection run was recorded on a different corpus: {expected_model}"
    if result.pins.working_tree_clean is not True:
        return f"published detection run was not produced from a clean checkout: {expected_model}"
    if detection.model != expected_model or detection.provider != expected_model.split("/", 1)[0]:
        return f"published detection run identity does not match the manifest: {expected_model}"
    if detection.cases_failed or detection.failed_case_ids:
        return f"published detection run is partial: {expected_model}"
    if detection.cases_run != manifest.expected_case_count:
        return f"published detection run did not execute every manifest case: {expected_model}"
    if {row.case_id for row in detection.case_results} != {case.case_id for case in manifest.cases}:
        return f"published detection run case set does not match the manifest: {expected_model}"
    if detection.calibration is None or not detection.calibration.eligible:
        return f"published detection run labels are not independently adjudicated: {expected_model}"
    identity = detection.execution_identity
    if (
        identity is None
        or not identity.fully_pinned
        or identity.immutable_model_pin != manifest.model_pins[expected_model]
        or identity.pin_provenance != "operator-declared"
    ):
        return f"published detection run has no immutable execution identity: {expected_model}"
    return None


def _manifest_case_classes(
    manifest: BenchmarkCampaignManifest, *, manifest_root: Path
) -> tuple[int, int]:
    """Count the manifest cases from their frozen baselines, not their labels."""
    clean = defective = 0
    for case in manifest.cases:
        baseline = manifest_root / case.baseline_path
        try:
            digest = sha256_file(baseline)
            payload = json.loads(baseline.read_text(encoding="utf-8"))
        except OSError as exc:
            raise ValueError(f"campaign case baseline is unreadable: {case.case_id}") from exc
        if digest != case.baseline_sha256:
            raise ValueError(f"campaign case baseline hash drift: {case.case_id}")
        if load_baseline_issues(payload):
            defective += 1
        else:
            clean += 1
    return clean, defective


def check_published_detection(
    directory: Path,
    *,
    manifest_root: Path | None = None,
    minimum_clean_cases: int = RELEASE_BAR_CASES_PER_CLASS,
    minimum_defective_cases: int = RELEASE_BAR_CASES_PER_CLASS,
) -> PublishedDetectionCheck:
    """Verify that ``directory`` holds a publishable live detection result.

    Args:
        directory: Campaign results directory holding ``summary.json`` and
            ``runs/``.
        manifest_root: Directory holding ``manifest.json`` and the sealed inputs
            (cases, label sets, resolution). Defaults to ``directory``.
        minimum_clean_cases: Distinct clean cases the release bar requires.
        minimum_defective_cases: Distinct defect-bearing cases it requires.

    Returns:
        PublishedDetectionCheck: ``passed`` with a short reason.
    """
    if not directory.is_dir():
        return _refused(f"published detection directory does not exist: {directory}")
    summary_path = directory / "summary.json"
    if not summary_path.is_file():
        return _refused("published detection summary is missing")
    try:
        summary = CampaignSummary.model_validate_json(summary_path.read_bytes())
    except ValueError as exc:
        return _refused(f"published detection summary is invalid: {exc}")
    inputs = manifest_root if manifest_root is not None else directory
    manifest_path = inputs / "manifest.json"
    if not manifest_path.is_file():
        return _refused("published detection manifest is missing")
    try:
        manifest = BenchmarkCampaignManifest.model_validate_json(manifest_path.read_bytes())
    except ValueError as exc:
        return _refused(f"published detection manifest is invalid: {exc}")
    if summary.campaign_id != manifest.campaign_id:
        return _refused("published detection summary and manifest name different campaigns")
    if summary.case_count != manifest.expected_case_count:
        return _refused("published detection summary case count does not match the manifest")
    summary_models = {provider.model for provider in summary.providers}
    if summary_models != set(manifest.models):
        return _refused("published detection summary providers do not match the manifest")
    if summary.campaign_sha256 != sha256_file(manifest_path):
        return _refused(
            "published detection summary does not match the sealed manifest: campaign hash"
        )
    if summary.corpus_commit != manifest.corpus_commit:
        return _refused(
            "published detection summary does not match the sealed manifest: corpus commit"
        )

    runs_dir = directory / "runs"
    runs: dict[str, BenchmarkResultSet] = {}
    repetitions: dict[str, set[int]] = {model: set() for model in manifest.models}
    for name, expected in sorted(summary.input_result_sha256.items()):
        path = runs_dir / name
        if not path.is_file():
            return _refused(f"published detection input is missing: {name}")
        digest = sha256_file(path)
        if digest != expected:
            return _refused(f"published detection input hash mismatch: {name}")
        if name.endswith(".receipt.json"):
            try:
                run_receipt = PublishedRunReceipt.model_validate_json(path.read_bytes())
            except ValueError as exc:
                return _refused(f"published detection run receipt is invalid: {name}: {exc}")
            if run_receipt.protocol_sha256 != summary.protocol_sha256:
                return _refused(f"published detection run receipt names another protocol: {name}")
            if run_receipt.model not in repetitions:
                return _refused(f"published detection run receipt names an unknown model: {name}")
            result_name = name.removesuffix(".receipt.json") + ".json"
            result_path = runs_dir / result_name
            if not result_path.is_file():
                return _refused(f"published detection run receipt has no result set: {name}")
            if run_receipt.result_sha256 != sha256_file(result_path):
                return _refused(
                    f"published detection run receipt does not match its result set: {name}"
                )
            repetitions[run_receipt.model].add(run_receipt.repetition)
            continue
        try:
            runs[name] = BenchmarkResultSet.model_validate_json(path.read_bytes())
        except ValueError as exc:
            return _refused(f"published detection input is invalid: {name}: {exc}")

    required_runs = max(RELEASE_BAR_RUNS_PER_PROVIDER, summary.repetitions)
    for model in manifest.models:
        if repetitions[model] != set(range(1, required_runs + 1)):
            return _refused(
                f"published detection needs at least {required_runs} complete runs "
                f"for {model}: recorded repetitions {sorted(repetitions[model])}"
            )
        model_runs = [
            result
            for result in runs.values()
            if result.detection is not None and result.detection.model == model
        ]
        if len(model_runs) < required_runs:
            return _refused(
                f"published detection needs at least {required_runs} complete runs for {model}"
            )
        for result in model_runs:
            reason = _run_identity_error(result, manifest, model)
            if reason is not None:
                return _refused(reason)

    try:
        first_run_at = min(
            result.pins.recorded_at for result in runs.values() if result.detection is not None
        )
        label_receipt = load_label_receipt(
            manifest, manifest_root=inputs, first_run_at=first_run_at
        )
        judge = validate_campaign_artifacts(
            manifest, manifest_root=inputs, first_run_at=first_run_at
        )
        _validate_common_protocol(list(runs.values()), judge)
        clean, defective = _manifest_case_classes(manifest, manifest_root=inputs)
    except ValueError as exc:
        return _refused(str(exc))
    if clean < minimum_clean_cases or defective < minimum_defective_cases:
        return _refused(
            "below_release_bar: "
            f"{clean} clean and {defective} defective cases; "
            f"the release bar is {minimum_clean_cases} and {minimum_defective_cases}"
        )

    synthetic = (
        summary.synthetic
        or manifest.synthetic
        or label_receipt.synthetic
        or manifest.campaign_id.startswith("synthetic-")
        or any(case.case_id.startswith("synthetic-") for case in manifest.cases)
        or any(run.synthetic for run in runs.values())
    )
    if synthetic:
        return _refused("synthetic campaign input cannot be published")
    return PublishedDetectionCheck(passed=True, reason="published detection result validated")


__all__ = [
    "RELEASE_BAR_CASES_PER_CLASS",
    "RELEASE_BAR_RUNS_PER_PROVIDER",
    "CampaignProviderSummary",
    "CampaignSummary",
    "PublishedDetectionCheck",
    "PublishedRunReceipt",
    "check_published_detection",
]
