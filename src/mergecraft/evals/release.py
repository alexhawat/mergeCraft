"""Validate a published detection campaign against the release bar.

This is the directory-level release check behind
``mergecraft eval gate --require-published-detection``. It is separate from the
tolerance-band regression comparison in :mod:`mergecraft.evals.gate`: it reads
the committed campaign (summary, manifest, two-rater receipt, label sets,
resolution and run result sets) and refuses a release unless every artifact is
present, hash-matching, non-synthetic, recorded on the manifest's corpus with an
eligible, fully pinned execution identity, repeated three times per provider,
and drawn from at least the required number of clean and defect-bearing cases.

It also refuses a campaign whose stated numbers differ from the ones recomputed
from the per-case records, whose label sets or resolution do not match the
seals recorded before the first run, whose cases are not the recorded draw, or
whose attempt log is missing, incomplete or over the declared attempt ceiling.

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
import re
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from datetime import datetime

    from mergecraft.evals.labelling import DetectionLabelReceipt

from mergecraft.evals.artifacts import resolve_verified, sha256_file
from mergecraft.evals.benchmark import BenchmarkResultSet
from mergecraft.evals.campaign import (
    BenchmarkCampaignManifest,
    attempt_history,
    case_draw_error,
    discarded_attempts,
    read_attempt_log,
)
from mergecraft.evals.campaign_metrics import (
    BOOTSTRAP_SAMPLES,
    BOOTSTRAP_SEED,
    CaseRecord,
    RunRecords,
    metrics_mismatch,
    provider_metrics,
    score_case,
)
from mergecraft.evals.labelling import LabelSeals, load_label_receipt
from mergecraft.evals.publication import _validate_common_protocol, validate_campaign_artifacts
from mergecraft.evals.scoring import load_baseline_issues

#: Distinct cases of each class the published comparison requires.
RELEASE_BAR_CASES_PER_CLASS = 30
#: Complete recorded runs per provider the comparison requires.
RELEASE_BAR_RUNS_PER_PROVIDER = 3

_SHA256_PATTERN = r"^[0-9a-f]{64}$"
_SAFE_COMPONENT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")

#: The campaign's seal record and attempt log, beside ``summary.json``.
SEALS_FILENAME = "seals.json"
ATTEMPT_LOG_FILENAME = "attempts.jsonl"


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
    discarded_attempts: int | None = None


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
    unversioned_models: list[str] = Field(default_factory=list)
    # Stated when a model has no fixed version: the first and last run dates.
    campaign_date: str | None = None
    last_run_date: str | None = None
    operator_custody: bool = False
    synthetic: bool = False


class PublishedRunReceipt(BaseModel):
    """The fields of a run receipt that bind one result set to a repetition."""

    model_config = ConfigDict(extra="allow")

    protocol_sha256: str
    result_sha256: str = Field(pattern=_SHA256_PATTERN)
    repetition: int
    model: str
    recorded_costs: dict[str, float] = Field(default_factory=dict)
    superseded_costs: list[float] = Field(default_factory=list)
    case_attempts: dict[str, int] = Field(default_factory=dict)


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
    if result.pins.line_slack != manifest.scoring_line_slack:
        return (
            f"published detection run line slack {result.pins.line_slack} is not the campaign's "
            f"line slack {manifest.scoring_line_slack}: {expected_model}"
        )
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
        if not case.closed_world:
            raise ValueError(f"campaign case is not scored closed-world: {case.case_id}")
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


def _record_path(runs_dir: Path, recorded: str, case_id: str) -> Path | None:
    """Locate a case's raw-findings record inside the published ``runs/`` tree."""
    path = Path(recorded)
    run_id = path.parent.name
    if path.name != f"{case_id}.json" or _SAFE_COMPONENT_RE.fullmatch(run_id) is None:
        return None
    candidate = runs_dir / "raw-findings" / run_id / path.name
    if candidate.is_symlink() or not candidate.is_file():
        return None
    return candidate


def _recomputed_error(
    summary: CampaignSummary,
    manifest: BenchmarkCampaignManifest,
    *,
    inputs: Path,
    runs_dir: Path,
    kept: dict[tuple[str, int], tuple[str, BenchmarkResultSet, PublishedRunReceipt]],
    label_receipt: DetectionLabelReceipt,
) -> str | None:
    """Recompute every stated number from the per-case records; name the first that differs."""
    if summary.bootstrap_samples != BOOTSTRAP_SAMPLES or summary.bootstrap_seed != BOOTSTRAP_SEED:
        return "published detection summary bootstrap does not match the recomputed one"
    if summary.label_receipt.get("label_status") != label_receipt.label_status:
        return (
            "published detection summary label_receipt.label_status does not match the "
            "recomputed value"
        )
    if label_receipt.agreement is not None:
        stated_agreement = {
            key: summary.label_receipt.get(key)
            for key in ("case_kappa", "location_agreement", "raw_agreement")
        }
        drift = metrics_mismatch(
            stated_agreement,
            label_receipt.agreement.model_dump(),
            path="label_receipt",
        )
        if drift is not None:
            return f"published detection summary {drift} does not match the recomputed value"
    baselines = {}
    for case in manifest.cases:
        baseline = resolve_verified(inputs, case.baseline_path, case.baseline_sha256)
        baselines[case.case_id] = load_baseline_issues(
            json.loads(baseline.read_text(encoding="utf-8"))
        )
    closed_world = {case.case_id: case.closed_world for case in manifest.cases}
    stated_by_model = {provider.model: provider for provider in summary.providers}
    for model in manifest.models:
        runs: list[RunRecords] = []
        for (run_model, _), (name, result, receipt) in sorted(kept.items()):
            if run_model != model:
                continue
            detection = result.detection
            assert detection is not None
            rows: list[CaseRecord] = []
            for row in sorted(detection.case_results, key=lambda row: row.case_id):
                execution = row.execution_receipt
                path = (
                    None
                    if execution is None
                    else _record_path(runs_dir, execution.raw_findings_path, row.case_id)
                )
                if execution is None or path is None:
                    return f"published detection per-case record is missing: {name}: {row.case_id}"
                raw = path.read_bytes()
                if sha256_file(path) != execution.raw_findings_sha256:
                    return (
                        f"published detection per-case record hash mismatch: {name}: {row.case_id}"
                    )
                try:
                    counts = score_case(
                        json.loads(raw),
                        baselines[row.case_id],
                        closed_world=closed_world[row.case_id],
                        slack=manifest.scoring_line_slack,
                        verdict=execution.verdict,
                    )
                except ValueError as exc:
                    return f"published detection per-case record is invalid: {name}: {exc}"
                rows.append(
                    CaseRecord(
                        case_id=row.case_id,
                        counts=counts,
                        elapsed_seconds=execution.elapsed_seconds,
                        cost_usd=execution.cost_usd,
                    )
                )
            runs.append(
                RunRecords(
                    rows=rows,
                    recorded_costs=receipt.recorded_costs,
                    superseded_costs=receipt.superseded_costs,
                )
            )
        computed = provider_metrics(model, runs)
        stated = stated_by_model[model].model_dump()
        drift = metrics_mismatch(stated, computed)
        if drift is not None:
            return (
                f"published detection summary for {model}: {drift} does not match "
                "the recomputed value"
            )
    return None


def _attempt_log_error(
    directory: Path,
    manifest: BenchmarkCampaignManifest,
    summary: CampaignSummary,
    kept: dict[tuple[str, int], tuple[str, BenchmarkResultSet, PublishedRunReceipt]],
) -> tuple[str | None, datetime | None]:
    """Check the attempt log against the kept runs; return a refusal and the first start."""
    ceiling = manifest.max_attempts_per_case
    if ceiling is None:
        return "published detection manifest declares no max_attempts_per_case", None
    path = directory / ATTEMPT_LOG_FILENAME
    if path.is_symlink() or not path.is_file():
        return "published detection attempt log is missing", None
    try:
        history = attempt_history(read_attempt_log(path))
    except ValueError as exc:
        return f"published detection attempt log is invalid: {exc}", None
    case_ids = {case.case_id for case in manifest.cases}
    for model, repetition, case_id in sorted(history):
        if (model, repetition) not in kept or case_id not in case_ids:
            return (
                "published detection attempt log names a run outside the campaign: "
                f"{model} run {repetition} case {case_id}"
            ), None
    for (model, repetition), (_, _, receipt) in sorted(kept.items()):
        where = f"{model} run {repetition}"
        for case_id in sorted(case_ids):
            attempts = history.get((model, repetition, case_id), [])
            if not attempts:
                return (
                    f"published detection attempt log has no attempt for {case_id} in {where}",
                    None,
                )
            if len(attempts) > ceiling:
                return (
                    f"published detection case {case_id} in {where} exceeds the maximum of "
                    f"{ceiling} attempts"
                ), None
            if any(later.started_at < earlier.started_at for earlier, later in pairwise(attempts)):
                return f"published detection attempt log is out of order for {case_id}", None
            last = attempts[-1]
            if last.outcome != "completed" or receipt.case_attempts.get(case_id) != last.attempt:
                return (
                    f"published detection kept run of {case_id} in {where} is not its last "
                    "logged attempt"
                ), None
            for earlier in attempts[:-1]:
                if (
                    earlier.outcome not in ("failed", "discarded")
                    or not (earlier.reason or "").strip()
                ):
                    return (
                        f"published detection attempt {earlier.attempt} of {case_id} in {where} "
                        "was dropped without a reason"
                    ), None
    first = min(
        (attempt.started_at for attempts in history.values() for attempt in attempts),
        default=None,
    )
    stated = {provider.model: provider.discarded_attempts for provider in summary.providers}
    for model, count in sorted(discarded_attempts(history, manifest.models).items()):
        if stated.get(model) != count:
            return (
                f"published detection summary for {model}: discarded_attempts does not match "
                f"the recomputed value ({count} in the attempt log)"
            ), None
    return None, first


def _load_seals(directory: Path) -> LabelSeals | str:
    path = directory / SEALS_FILENAME
    if path.is_symlink() or not path.is_file():
        return "published detection label seal record is missing"
    try:
        return LabelSeals.model_validate_json(path.read_bytes())
    except ValueError as exc:
        return f"published detection label seal record is invalid: {exc}"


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
    if sorted(summary.unversioned_models) != sorted(manifest.unversioned_models):
        return _refused(
            "published detection summary does not disclose the manifest's unversioned models"
        )
    if summary.operator_custody != manifest.operator_custody:
        return _refused(
            "published detection summary does not match the manifest's operator custody disclosure"
        )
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
    run_receipts: dict[str, PublishedRunReceipt] = {}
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
            run_receipts[result_name] = run_receipt
            continue
        try:
            runs[name] = BenchmarkResultSet.model_validate_json(path.read_bytes())
        except ValueError as exc:
            return _refused(f"published detection input is invalid: {name}: {exc}")

    for name, result in sorted(runs.items()):
        # A naive time cannot be ordered against the seals and the attempt log.
        if result.pins.recorded_at.utcoffset() is None:
            return _refused(f"published detection run pins.recorded_at has no timezone: {name}")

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

    kept: dict[tuple[str, int], tuple[str, BenchmarkResultSet, PublishedRunReceipt]] = {}
    for name, run_receipt in run_receipts.items():
        matched = runs.get(name)
        if (
            matched is None
            or matched.detection is None
            or matched.detection.model != run_receipt.model
        ):
            return _refused(f"published detection run receipt has no matching result set: {name}")
        kept[(run_receipt.model, run_receipt.repetition)] = (name, matched, run_receipt)

    if manifest.unversioned_models:
        recorded = [result.pins.recorded_at for _, result, _ in kept.values()]
        run_dates = (min(recorded).date().isoformat(), max(recorded).date().isoformat())
        if (summary.campaign_date, summary.last_run_date) != run_dates:
            return _refused(
                "published detection summary does not state the run dates of its unversioned "
                f"models: expected {run_dates[0]} to {run_dates[1]}"
            )

    attempt_error, first_attempt_at = _attempt_log_error(directory, manifest, summary, kept)
    if attempt_error is not None:
        return _refused(attempt_error)
    seals = _load_seals(directory)
    if isinstance(seals, str):
        return _refused(seals)
    try:
        first_run_at = min(
            result.pins.recorded_at for result in runs.values() if result.detection is not None
        )
        if first_attempt_at is not None:
            first_run_at = min(first_run_at, first_attempt_at)
        label_receipt = load_label_receipt(
            manifest, manifest_root=inputs, first_run_at=first_run_at, seals=seals
        )
        judge = validate_campaign_artifacts(
            manifest, manifest_root=inputs, first_run_at=first_run_at, seals=seals
        )
        _validate_common_protocol(list(runs.values()), judge)
        clean, defective = _manifest_case_classes(manifest, manifest_root=inputs)
        draw_error = case_draw_error(manifest)
        if draw_error is not None:
            return _refused(f"published detection {draw_error}")
        recomputed_error = _recomputed_error(
            summary,
            manifest,
            inputs=inputs,
            runs_dir=runs_dir,
            kept=kept,
            label_receipt=label_receipt,
        )
        if recomputed_error is not None:
            return _refused(recomputed_error)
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
    "ATTEMPT_LOG_FILENAME",
    "RELEASE_BAR_CASES_PER_CLASS",
    "RELEASE_BAR_RUNS_PER_PROVIDER",
    "SEALS_FILENAME",
    "CampaignProviderSummary",
    "CampaignSummary",
    "PublishedDetectionCheck",
    "PublishedRunReceipt",
    "check_published_detection",
]
