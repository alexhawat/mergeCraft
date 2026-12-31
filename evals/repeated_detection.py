"""Run and rescore a frozen repository-context detection campaign.

Module: evals.repeated_detection
Depends: mergecraft.evals, mergecraft.offline_review, pydantic

Exports:
    Classes:
        RepeatProtocol — Operator-approved held-out context and repeat schedule.
    Functions:
        context_sha256 — Fingerprint the exact pre-patch repository inputs.
        draw_sample — Record one draw with the seed derived from its population.
        run_campaign — Record each provider's live runs with existing eval receipts.
        seal_resolution_addendum — Seal one late resolution of sealed disagreements.
        summarize_campaign — Verify and rescore the saved campaign without credentials.

The campaign directory is the parent of the results directory. Before the
first review attempt the run records the label seals there (``seals.json``),
and it appends every attempt to the attempt log (``attempts.jsonl``) before the
review starts and again when it ends. Both are published with the runs.

A run saves its result set after every review, so a stopped or partly failed
campaign continues with ``--resume``: only cases without a kept review run
again, and a kept review is never repeated.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import re
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from mergecraft.config import load_repo_settings
from mergecraft.evals.adjudication import calibration_status
from mergecraft.evals.artifacts import resolve_verified as _resolve_verified
from mergecraft.evals.benchmark import (
    BenchmarkResultSet,
    DetectionCase,
    run_structural_replay,
    summarize_latencies,
    write_result_set,
)
from mergecraft.evals.campaign import (
    MAX_SAMPLE_FRACTION,
    MIN_SAMPLE_POPULATION,
    CampaignAttemptEvent,
    CampaignSample,
    append_attempt_event,
    attempt_history,
    case_draw_error,
    discarded_attempts,
    read_attempt_log,
    sample_seed,
)
from mergecraft.evals.campaign_metrics import (
    BOOTSTRAP_SAMPLES,
    BOOTSTRAP_SEED,
    CaseRecord,
    RunRecords,
    provider_metrics,
    score_case,
)
from mergecraft.evals.campaign_metrics import _ratio as _ratio
from mergecraft.evals.labelling import (
    LabelSeal,
    LabelSeals,
    canonical_sha256,
    load_label_receipt,
    seal_labels,
    verify_seal_content,
)
from mergecraft.evals.live_run import (
    ReviewBudget,
    ReviewOutcome,
    ReviewRunFailed,
    _bounded_environment,
    materialize_case_repo,
    run_live_detection,
)
from mergecraft.evals.publication import (
    BenchmarkCampaignManifest,
    _provider_metrics,
    _validate_common_protocol,
    validate_campaign_artifacts,
)
from mergecraft.evals.scoring import (
    fold_score_reports,
    load_baseline_issues,
    load_reported_findings,
    score_findings,
)
from mergecraft.evidence.packet import MergeEvidencePacket
from mergecraft.run_outcome import RunOutcome
from mergecraft.tracing.sinks import read_jsonl_events
from mergecraft.utils.agent_resolve import has_credentials_for_slug
from mergecraft.utils.atomic_write import write_text_atomically
from mergecraft.utils.run_bounds import round_budget_multiplier

if TYPE_CHECKING:
    from collections.abc import Callable

    from mergecraft.evals.benchmark import DetectionCaseResult, DetectionMetrics, VersionPins
    from mergecraft.evals.campaign import AttemptKey, AttemptOutcome, AttemptRecord
    from mergecraft.evals.judge_calibration import JudgeCalibrationReport
    from mergecraft.evals.live_run import ReviewFn
    from mergecraft.evals.publication import CampaignCase
    from mergecraft.evals.scoring import ScoreReport

Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
SEALS_FILENAME = "seals.json"
ATTEMPT_LOG_FILENAME = "attempts.jsonl"
#: How many different cases may fail in a row before the campaign stops: an
#: outage or an expired sign-in would otherwise use up an attempt of every case.
MAX_CONSECUTIVE_FAILURES = 3
_INTERRUPTED = "interrupted: the campaign stopped before this review ended"
RecordedCost = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class RepeatProtocol(BaseModel):
    """Pin a conventional campaign, its repository contexts and its repeat count."""

    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal["1.0.0"]
    campaign_manifest: str
    campaign_sha256: Sha256
    split: Literal["held-out"]
    repetitions: int = Field(ge=3)
    context_sha256: dict[str, Sha256]
    #: Dry-run marker; only a protocol that declares itself synthetic may use
    #: the synthetic review stub.
    synthetic: bool = False


class _RunReceipt(BaseModel):
    """Bind one run and its sanitized usage/dispatch observations to the protocol."""

    model_config = ConfigDict(extra="forbid", strict=True)

    protocol_sha256: Sha256
    result_sha256: Sha256
    repetition: int
    model: str
    context_sha256: dict[str, Sha256]
    single_attempt_cases: list[str]
    recorded_costs: dict[str, RecordedCost]
    case_attempts: dict[str, int] = Field(default_factory=dict)
    #: Reported cost of attempts a later attempt of the same case replaced.
    superseded_costs: list[RecordedCost] = Field(default_factory=list)


@dataclass
class _ReviewObservations:
    """Execution evidence retained without including the local trace or packet."""

    recorded_costs: dict[str, float] = field(default_factory=dict)
    single_attempt_cases: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Campaign:
    """Validated inputs used by both live execution and keyless rescore."""

    protocol: RepeatProtocol
    protocol_sha256: str
    manifest_path: Path
    manifest: BenchmarkCampaignManifest
    cases: list[DetectionCase]
    judge: JudgeCalibrationReport | None


@dataclass
class _Spend:
    """Sum the reported spend across all paid attempts in the campaign."""

    ceiling_usd: float
    known_usd: float = 0.0
    require_measured: bool = False

    @property
    def exhausted(self) -> bool:
        """Return whether the reported spend has reached the global ceiling."""
        return self.known_usd >= self.ceiling_usd


def context_sha256(root: Path) -> str:
    """Digest the paths, contents and executable bits of a pre-patch tree.

    The canonical inventory also covers empty directories. Context must be
    nonempty, confined to regular files, and free of Git metadata and dotenv
    files so it can be copied without importing external repository state.

    Args:
        root (Path): The case's pre-patch repo directory.

    Returns:
        str: SHA-256 of the canonical JSON inventory.

    Raises:
        ValueError: If the context is missing, empty or contains unsupported entries.

    Examples:
        >>> context_sha256(Path("absent-repo"))
        Traceback (most recent call last):
        ...
        ValueError: missing repository context: absent-repo
    """
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f"missing repository context: {root}")
    inventory: list[tuple[str, str, bool]] = []
    file_count = 0
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root).as_posix()
        if path.is_symlink() or path.name in {".git", ".env"} or path.name.startswith(".env."):
            raise ValueError(f"unsupported repository context entry: {name}")
        if path.is_dir():
            inventory.append((name, "directory", False))
        elif path.is_file():
            inventory.append((name, _sha256(path), bool(path.stat().st_mode & 0o111)))
            file_count += 1
        else:
            raise ValueError(f"unsupported repository context entry: {name}")
    if not file_count:
        raise ValueError(f"empty repository context: {root}")
    return hashlib.sha256(json.dumps(inventory, separators=(",", ":")).encode()).hexdigest()


def _sha256(path: Path) -> str:
    """Digest the exact bytes of an artifact."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _recorded_seals(results_dir: Path) -> LabelSeals | None:
    """The label seals recorded beside ``results_dir``, if the campaign has sealed yet."""
    path = results_dir.resolve().parent / SEALS_FILENAME
    return LabelSeals.model_validate_json(path.read_bytes()) if path.is_file() else None


def _load_campaign(
    protocol_path: Path,
    *,
    seals: LabelSeals | None = None,
    synthetic_review: bool = False,
) -> _Campaign:
    """Verify the published campaign prerequisites and each held-out input."""
    protocol_bytes = protocol_path.read_bytes()
    protocol = RepeatProtocol.model_validate_json(protocol_bytes)
    manifest_path = _resolve_verified(
        protocol_path.parent, protocol.campaign_manifest, protocol.campaign_sha256
    )
    manifest = BenchmarkCampaignManifest.model_validate_json(manifest_path.read_bytes())
    if synthetic_review and (
        not protocol.synthetic
        or not manifest.campaign_id.startswith("synthetic-")
        or any(not case.case_id.startswith("synthetic-") for case in manifest.cases)
    ):
        raise ValueError(
            "--synthetic-review requires a synthetic protocol, a synthetic- campaign id "
            "and synthetic- case ids"
        )
    reserved = manifest.reserved_spend_usd * protocol.repetitions
    if reserved > manifest.total_campaign_spend_ceiling_usd:
        raise ValueError("repeat reservation exceeds the campaign spend ceiling")
    if set(protocol.context_sha256) != {case.case_id for case in manifest.cases}:
        raise ValueError("repository context pins must cover the exact campaign case set")
    if any(
        not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", model.split("/", 1)[0])
        for model in manifest.models
    ):
        raise ValueError("provider names must be safe path components")
    if manifest.max_attempts_per_case is None:
        raise ValueError("the campaign manifest declares no max_attempts_per_case")
    draw_error = case_draw_error(manifest)
    if draw_error is not None:
        raise ValueError(draw_error)
    judge = validate_campaign_artifacts(manifest, manifest_root=manifest_path.parent, seals=seals)

    cases = []
    defect_cases = clean_cases = 0
    for case in sorted(manifest.cases, key=lambda case: case.case_id):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", case.case_id):
            raise ValueError(f"unsafe case id: {case.case_id!r}")
        patch = _resolve_verified(manifest_path.parent, case.patch_path, case.patch_sha256)
        baseline = _resolve_verified(manifest_path.parent, case.baseline_path, case.baseline_sha256)
        if not case.closed_world:
            raise ValueError(f"{case.case_id} requires a closed-world baseline")
        if context_sha256(patch.parent / "repo") != protocol.context_sha256[case.case_id]:
            raise ValueError(f"context hash drift: {case.case_id}")
        payload = json.loads(baseline.read_bytes())
        if (
            not isinstance(payload, dict)
            or payload.get("closed_world") is not case.closed_world
            or not isinstance(payload.get("issues"), list)
            or any(not isinstance(row, dict) for row in payload["issues"])
        ):
            raise ValueError(f"{case.case_id} requires a baseline with explicit closure and issues")
        issues = load_baseline_issues(payload)
        if any(
            issue.provenance != "human"
            or not issue.path
            or issue.start_line < 1
            or issue.end_line < issue.start_line
            for issue in issues
        ) or len({issue.id for issue in issues}) != len(issues):
            raise ValueError(f"{case.case_id} needs valid, distinct human-adjudicated issues")
        defect_cases += bool(issues)
        clean_cases += not issues
        cases.append(
            DetectionCase(
                case_id=case.case_id,
                patch_path=patch,
                baseline_path=baseline,
                closed_world=case.closed_world,
            )
        )
    if not defect_cases or not clean_cases:
        raise ValueError("held-out corpus requires labelled defects and adjudicated clean cases")
    return _Campaign(
        protocol, hashlib.sha256(protocol_bytes).hexdigest(), manifest_path, manifest, cases, judge
    )


def _verify_single_attempt(traces: Path, model: str) -> None:
    """Reject a review with any retry or without one observed pinned dispatch."""
    attempts = [
        (
            event["attrs"].get("model.attempt_number"),
            event["attrs"].get("model.id"),
            event["status"],
        )
        for path in traces.glob("*.jsonl")
        for event in read_jsonl_events(path)
        if event.get("kind") == "agent.attempt" and event.get("status") != "not_visited"
    ]
    if attempts != [(1, model, "ok")]:
        raise ReviewRunFailed("review must record exactly one successful pinned model attempt")


def _review_fn(
    model: str,
    budget: ReviewBudget,
    campaign: _Campaign,
    spend: _Spend,
    observations: _ReviewObservations,
) -> ReviewFn:
    """Use the existing offline review with the case context and cost evidence."""
    from mergecraft.offline_review import run_offline_diff_review

    pins: dict[str, CampaignCase] = {case.case_id: case for case in campaign.manifest.cases}

    def review(case: DetectionCase) -> ReviewOutcome:
        """Materialize only the case files and bound one real review."""
        if spend.exhausted:
            raise ReviewRunFailed("reported campaign spend ceiling reached")
        with tempfile.TemporaryDirectory(prefix="mergecraft-held-out-") as work_dir:
            work = Path(work_dir)
            repo = materialize_case_repo(case, work / "repo")
            if context_sha256(repo) != campaign.protocol.context_sha256[case.case_id]:
                raise ReviewRunFailed(f"{case.case_id}: materialized context hash drift")
            settings = load_repo_settings(root=repo, load_learnings_files=False)
            if round_budget_multiplier(settings.review.round_budgets, round_index=1) != 1.0:
                raise ReviewRunFailed(
                    f"{case.case_id}: configured round budget changes review limits"
                )
            pin = pins[case.case_id]
            patch_bytes = case.patch_path.read_bytes()
            if (
                hashlib.sha256(patch_bytes).hexdigest() != pin.patch_sha256
                or _sha256(case.baseline_path) != pin.baseline_sha256
            ):
                raise ReviewRunFailed(f"{case.case_id}: patch or baseline hash drift")
            patch = work / "task.patch"
            patch.write_bytes(patch_bytes)
            output = work / "findings.json"
            evidence = work / "evidence.json"
            traces = work / "traces"
            with _bounded_environment(budget):
                result = asyncio.run(
                    asyncio.wait_for(
                        run_offline_diff_review(
                            cwd=repo,
                            diff_file=patch,
                            model=model,
                            json_path=output,
                            evidence_packet_path=evidence,
                            trust_override="untrusted",
                            shell="disabled",
                            tracing_cli=[
                                "--tracing",
                                "--tracing-to",
                                "local_files",
                                "--trace-dir",
                                str(traces),
                                "--tracing-content",
                                "off",
                                "--no-tracing-export-untrusted-content",
                            ],
                        ),
                        timeout=budget.per_review_timeout_seconds,
                    )
                )
            packet = (
                MergeEvidencePacket.model_validate_json(evidence.read_bytes())
                if evidence.is_file()
                else None
            )
            metrics = packet.run_metrics if packet is not None else None
            reported_cost = metrics.recorded_cost_usd if metrics is not None else None
            if reported_cost is not None:
                observations.recorded_costs[case.case_id] = reported_cost
                spend.known_usd += reported_cost
                if (
                    budget.per_review_cost_budget_usd is not None
                    and reported_cost > budget.per_review_cost_budget_usd
                ):
                    raise ReviewRunFailed(
                        f"{case.case_id}: reported cost exceeds the per-review ceiling"
                    )
            if spend.require_measured and (
                metrics is None or metrics.cost_availability != "available" or reported_cost is None
            ):
                raise ReviewRunFailed("incomplete billing evidence")
            if not result.success or result.outcome is not RunOutcome.passed or packet is None:
                raise ReviewRunFailed(f"{case.case_id}: review did not complete or emit evidence")
            expected_diff = patch.read_text(encoding="utf-8")
            if expected_diff and not expected_diff.endswith("\n"):
                expected_diff += "\n"
            if (
                result.diff_path is None
                or Path(result.diff_path).read_text(encoding="utf-8") != expected_diff
            ):
                raise ReviewRunFailed(
                    f"{case.case_id}: reviewed diff does not match the approved patch"
                )
            _verify_single_attempt(traces, model)
            observations.single_attempt_cases.append(case.case_id)
            if (
                packet.agent.requested_model != model
                or packet.agent.executed_model != model
                or packet.agent.fallback_occurred
            ):
                raise ReviewRunFailed(f"{case.case_id}: evidence does not match the pinned model")
            cost = (
                reported_cost
                if metrics is not None and metrics.cost_availability == "available"
                else None
            )
            payload = json.loads(output.read_bytes())
            if not isinstance(payload, dict) or not isinstance(payload.get("findings"), list):
                raise ReviewRunFailed(f"{case.case_id}: missing structured findings")
            findings = payload["findings"]
            if any(not isinstance(row, dict) for row in findings):
                raise ReviewRunFailed(f"{case.case_id}: invalid structured findings")
            load_reported_findings(payload)
            return ReviewOutcome(
                findings=findings,
                cost_usd=cost,
                verdict=packet.agent_terminal_verdict or "none",
            )

    return review


def _result_path(results_dir: Path, repetition: int, provider: str) -> Path:
    """Give every planned run one explicit result file for keyless replay."""
    return results_dir / f"repeat-{repetition:03d}-{provider}.json"


def _now() -> datetime:
    return datetime.now(UTC)


def _sealed(campaign: _Campaign, campaign_dir: Path) -> LabelSeals | None:
    """Return the recorded seals after checking them, or ``None`` when none exist yet."""
    path = campaign_dir / SEALS_FILENAME
    if not path.exists():
        return None
    seals = LabelSeals.model_validate_json(path.read_bytes())
    verify_seal_content(seals, manifest_root=campaign.manifest_path.parent)
    current = seal_labels(
        campaign.manifest, manifest_root=campaign.manifest_path.parent, sealed_at=_now()
    )
    if {rater: seal.path for rater, seal in seals.label_sets.items()} != {
        rater: seal.path for rater, seal in current.label_sets.items()
    } or seals.resolution.path != current.resolution.path:
        raise ValueError("the recorded seals do not name the receipt's label files")
    return seals


@dataclass
class _Run:
    """One provider run: its place in the schedule and what it has kept so far."""

    model: str
    repetition: int
    path: Path
    result: BenchmarkResultSet | None = None
    receipt: _RunReceipt | None = None

    @property
    def rows(self) -> dict[str, DetectionCaseResult]:
        """The kept review of each case that has one."""
        detection = self.result.detection if self.result is not None else None
        return {row.case_id: row for row in detection.case_results} if detection else {}

    @property
    def errors(self) -> dict[str, str]:
        """Why each case without a kept review failed."""
        detection = self.result.detection if self.result is not None else None
        return dict(detection.failed_case_errors) if detection else {}


def _schedule(campaign: _Campaign, results_dir: Path) -> list[_Run]:
    """Every provider run in execution order."""
    return [
        _Run(model, repetition, _result_path(results_dir, repetition, model.split("/", 1)[0]))
        for repetition in range(1, campaign.protocol.repetitions + 1)
        for model in campaign.manifest.models
    ]


def _comparable_pins(pins: VersionPins) -> dict[str, Any]:
    """The pins that must not change while one campaign runs."""
    return pins.model_dump(exclude={"recorded_at"})


def _next_paths(path: Path) -> tuple[Path, Path]:
    """Where a run's next result set and receipt wait until both are written."""
    return path.with_suffix(".json.next"), path.with_suffix(".receipt.json.next")


def _finish_save(path: Path) -> None:
    """Put a run's waiting result set and receipt in place, also after an interruption.

    The waiting receipt is written last, so its presence means both are whole. A
    result set waiting alone belongs to a save that never finished.
    """
    next_result, next_receipt = _next_paths(path)
    if next_receipt.exists():
        if next_result.exists():
            next_result.replace(path)
        next_receipt.replace(path.with_suffix(".receipt.json"))
    else:
        next_result.unlink(missing_ok=True)


def _load_saved_run(run: _Run, campaign: _Campaign, pins: VersionPins, results_dir: Path) -> None:
    """Load what an interrupted or partial run saved, refusing anything that drifted."""
    _finish_save(run.path)
    receipt_path = run.path.with_suffix(".receipt.json")
    if not run.path.exists() and not receipt_path.exists():
        return
    if not run.path.is_file() or not receipt_path.is_file():
        raise ValueError(f"{run.path.name}: the saved run is missing its result set or receipt")
    data = run.path.read_bytes()
    result = BenchmarkResultSet.model_validate_json(data)
    receipt = _RunReceipt.model_validate_json(receipt_path.read_bytes())
    if (
        receipt.protocol_sha256 != campaign.protocol_sha256
        or receipt.result_sha256 != hashlib.sha256(data).hexdigest()
        or receipt.repetition != run.repetition
        or receipt.model != run.model
        or receipt.context_sha256 != campaign.protocol.context_sha256
        or result.detection is None
        or result.detection.model != run.model
    ):
        raise ValueError(f"{run.path.name}: the saved run does not match this campaign")
    if _comparable_pins(result.pins) != _comparable_pins(pins):
        raise ValueError(
            f"{run.path.name}: the checkout changed since this run started; "
            "resume from the commit it was recorded on"
        )
    raw_dir = Path(result.detection.raw_findings_dir).resolve()
    if raw_dir.parent != results_dir / "raw-findings":
        raise ValueError(f"{run.path.name}: the saved run keeps its raw findings elsewhere")
    known = {case.case_id for case in campaign.cases}
    rows = {row.case_id for row in result.detection.case_results}
    if not rows <= known or not set(result.detection.failed_case_ids) <= known - rows:
        raise ValueError(f"{run.path.name}: the saved run names cases outside this campaign")
    run.result, run.receipt = result, receipt


def _replaced_attempts(
    runs: list[_Run],
    history: dict[AttemptKey, list[AttemptRecord]],
    discard_reason: str | None,
    *,
    resume: bool,
) -> dict[AttemptKey, str]:
    """Name the logged attempts this run replaces, each with its reason.

    A kept review is not one of them, so it cannot be repeated. A review that
    ended without a kept result needs the operator's reason, unless the run
    itself recorded why it did not count (over its time or cost bound). A
    review cut off by a stop has no result anyone could have seen.
    """
    replaced: dict[AttemptKey, str] = {}
    by_run = {(run.model, run.repetition): run for run in runs}
    stated = (discard_reason or "").strip()
    for key, attempts in sorted(history.items()):
        model, repetition, case_id = key
        run = by_run.get((model, repetition))
        if run is None:
            raise ValueError(f"the attempt log names a run outside the campaign: {model}")
        last = attempts[-1]
        if case_id in run.rows:
            kept = run.receipt.case_attempts.get(case_id) if run.receipt else None
            if last.outcome != "completed" or kept != last.attempt:
                raise ValueError(
                    f"{case_id}: the kept review of {model} run {repetition} is not its last "
                    "logged attempt"
                )
        elif last.outcome not in ("failed", "discarded"):
            recorded = run.errors.get(case_id, "")
            if last.outcome is None and resume:
                recorded = _INTERRUPTED
            reason = recorded or stated
            if not reason:
                raise ValueError(
                    "the attempt log holds earlier attempts; re-running discards them and "
                    "needs a reason"
                )
            replaced[key] = reason
    return replaced


def _attempt_plan(
    campaign: _Campaign, runs: list[_Run], history: dict[AttemptKey, list[AttemptRecord]]
) -> dict[AttemptKey, int]:
    """Number the next attempt of every case that has no kept review yet."""
    ceiling = campaign.manifest.max_attempts_per_case
    assert ceiling is not None
    planned: dict[AttemptKey, int] = {}
    for run in runs:
        for case in campaign.cases:
            if case.case_id in run.rows:
                continue
            key = (run.model, run.repetition, case.case_id)
            planned[key] = len(history.get(key, [])) + 1
            if planned[key] > ceiling:
                raise ValueError(
                    f"{case.case_id} would exceed max_attempts_per_case ({ceiling}) "
                    f"for {run.model} run {run.repetition}"
                )
    return planned


def _merge_detection(
    campaign: _Campaign, saved: DetectionMetrics | None, new: DetectionMetrics
) -> DetectionMetrics:
    """Fold the newest reviews into a run and recompute its totals from the records."""
    touched = {row.case_id for row in new.case_results} | set(new.failed_case_ids)
    rows = {row.case_id: row for row in new.case_results}
    errors = dict(new.failed_case_errors)
    if saved is not None:
        rows |= {row.case_id: row for row in saved.case_results if row.case_id not in touched}
        errors |= {
            key: text for key, text in saved.failed_case_errors.items() if key not in touched
        }
    reports: list[ScoreReport] = []
    provenances: list[str] = []
    elapsed_ms: list[float] = []
    ordered: list[DetectionCaseResult] = []
    for case in campaign.cases:
        issues = load_baseline_issues(json.loads(case.baseline_path.read_bytes()))
        provenances.extend(issue.provenance for issue in issues)
        row = rows.get(case.case_id)
        if row is None:
            continue
        execution = row.execution_receipt
        assert execution is not None
        raw = Path(execution.raw_findings_path).read_bytes()
        if hashlib.sha256(raw).hexdigest() != execution.raw_findings_sha256:
            raise ValueError(f"case {row.case_id} raw findings hash drift")
        reports.append(
            score_findings(
                issues,
                load_reported_findings(json.loads(raw)),
                slack=campaign.manifest.scoring_line_slack,
                closed_world=case.closed_world,
                required_provenance="independent",
            )
        )
        elapsed_ms.append(execution.elapsed_seconds * 1000.0)
        ordered.append(row)
    costs = [row.execution_receipt.cost_usd for row in ordered if row.execution_receipt is not None]
    known = [cost for cost in costs if cost is not None]
    return new.model_copy(
        update={
            "cases_run": len(ordered),
            "cases_failed": len(errors),
            "failed_case_ids": sorted(errors),
            "failed_case_errors": dict(sorted(errors.items())),
            "case_results": ordered,
            "latency": summarize_latencies(elapsed_ms) if elapsed_ms else None,
            "total_cost_usd": (
                math.fsum(known) if known and len(known) == len(costs) and not errors else None
            ),
            "aggregate": fold_score_reports(reports),
            "calibration": calibration_status(provenances, required="independent"),
        }
    )


def _logged_review(
    review: ReviewFn,
    *,
    log_path: Path,
    model: str,
    repetition: int,
    planned: dict[AttemptKey, int],
    kept: dict[str, int],
) -> ReviewFn:
    """Append each attempt to the log before the review starts and when it ends."""

    def logged(case: DetectionCase) -> ReviewOutcome | list[dict[str, Any]]:
        start = CampaignAttemptEvent(
            model=model,
            repetition=repetition,
            case_id=case.case_id,
            attempt=planned[(model, repetition, case.case_id)],
            event="start",
            at=_now(),
        )
        append_attempt_event(log_path, start)

        def ended(outcome: AttemptOutcome, reason: str | None = None) -> None:
            append_attempt_event(
                log_path,
                start.model_copy(
                    update={"event": "end", "at": _now(), "outcome": outcome, "reason": reason}
                ),
            )

        try:
            outcome = review(case)
        except ReviewRunFailed as exc:
            ended("failed", f"ReviewRunFailed: {exc}")
            raise
        except Exception as exc:
            ended("failed", type(exc).__name__)
            raise
        ended("completed")
        kept[case.case_id] = start.attempt
        return outcome

    return logged


def run_campaign(
    protocol_path: Path,
    results_dir: Path,
    *,
    discard_reason: str | None = None,
    synthetic_review: bool = False,
    resume: bool = False,
    before_dispatch: Callable[[str, int, str, int], None] | None = None,
) -> None:
    """Run the exact recorded schedule, or continue one that stopped.

    The label seals are recorded in the campaign directory (the parent of
    ``results_dir``) before the first attempt, and every attempt is appended to
    the attempt log there. Re-running after a discarded run keeps the log; the
    earlier attempts are marked discarded with ``discard_reason``, and no case
    may exceed the manifest's ``max_attempts_per_case``.

    Each review is saved as soon as it ends. With ``resume`` the campaign
    continues in ``results_dir``: every kept review stays as it is, and only
    cases without one run, those with the fewest attempts first. The run stops
    after ``MAX_CONSECUTIVE_FAILURES`` different cases failed in a row.

    Args:
        protocol_path (Path): Approved protocol document pinning the inputs.
        results_dir (Path): A new directory for raw findings and result sets,
            or with ``resume`` the one the campaign already has.
        discard_reason (str | None): Why earlier attempts in the log are
            discarded; required when the log holds an attempt not yet failed or
            discarded.
        synthetic_review (bool): Use the deterministic synthetic stub review
            instead of the offline provider review. Accepted only when the
            protocol is marked synthetic and the campaign id and every case id
            start with ``synthetic-``.
        resume (bool): Continue the campaign saved in ``results_dir``.
        before_dispatch: Optional reservation check before a live or synthetic attempt.

    Raises:
        ValueError: If evidence, credentials, budgets, or execution pins do not
            qualify, the saved runs do not match, or the run stopped early.

    Examples:
        >>> run_campaign(Path("missing.json"), Path("new-results"))
        Traceback (most recent call last):
        ...
        FileNotFoundError: ...
    """
    campaign = _load_campaign(
        protocol_path,
        seals=_recorded_seals(results_dir),
        synthetic_review=synthetic_review,
    )
    manifest = campaign.manifest
    template = run_structural_replay()
    if not synthetic_review and template.pins.working_tree_clean is not True:
        raise ValueError("benchmark requires a clean tracked checkout")
    _validate_common_protocol([template], campaign.judge)
    if not synthetic_review and any(
        not has_credentials_for_slug(model) for model in manifest.models
    ):
        raise ValueError("live credentials must be available for each pinned model")

    results_dir = results_dir.resolve()
    campaign_dir = results_dir.parent
    if resume and not results_dir.is_dir():
        raise ValueError("there is no saved campaign to resume in the results directory")
    if not resume and results_dir.exists():
        raise ValueError(
            "the results directory already exists; resume it, or move it aside to start over"
        )
    seals = _sealed(campaign, campaign_dir)
    if resume and seals is None:
        raise ValueError("the saved campaign has no label seals")
    pins = template.pins.model_copy(
        update={
            "corpus_commit": manifest.corpus_commit,
            "line_slack": manifest.scoring_line_slack,
            "working_tree_clean": True if synthetic_review else template.pins.working_tree_clean,
        }
    )
    runs = _schedule(campaign, results_dir)
    if resume:
        for run in runs:
            _load_saved_run(run, campaign, pins, results_dir)
    log_path = campaign_dir / ATTEMPT_LOG_FILENAME
    history = attempt_history(read_attempt_log(log_path)) if log_path.exists() else {}
    if any(run.rows.keys() - {key[2] for key in history} for run in runs):
        raise ValueError("the attempt log does not cover the saved reviews")
    replaced = _replaced_attempts(runs, history, discard_reason, resume=resume)
    planned = _attempt_plan(campaign, runs, history)
    results_dir.mkdir(parents=True, exist_ok=resume)
    if seals is None:
        seals = seal_labels(manifest, manifest_root=campaign.manifest_path.parent, sealed_at=_now())
        write_text_atomically(campaign_dir / SEALS_FILENAME, seals.model_dump_json(indent=2) + "\n")
    for (model, repetition, case_id), reason in replaced.items():
        last = history[(model, repetition, case_id)][-1]
        append_attempt_event(
            log_path,
            CampaignAttemptEvent(
                model=model,
                repetition=repetition,
                case_id=case_id,
                attempt=last.attempt,
                event="discard" if last.outcome == "completed" else "end",
                at=_now(),
                outcome=None if last.outcome == "completed" else "discarded",
                reason=reason,
            ),
        )
    budget = ReviewBudget(
        per_review_timeout_seconds=manifest.per_review_timeout_seconds,
        per_review_token_limit=manifest.per_review_token_limit,
        per_review_cost_budget_usd=manifest.per_review_cost_budget_usd,
    )
    spend = _Spend(
        manifest.total_campaign_spend_ceiling_usd,
        require_measured=before_dispatch is not None,
        known_usd=math.fsum(
            cost
            for run in runs
            if run.receipt is not None
            for cost in (*run.receipt.recorded_costs.values(), *run.receipt.superseded_costs)
        ),
    )
    # Stable, so the first pass keeps the recorded schedule and repeats come last.
    waiting = sorted(
        ((run, case) for run in runs for case in campaign.cases if case.case_id not in run.rows),
        key=lambda item: planned[(item[0].model, item[0].repetition, item[1].case_id)],
    )
    failed_in_a_row: set[str] = set()
    for run, case in waiting:
        if spend.exhausted:
            raise ValueError("reported campaign spend ceiling reached before all runs")
        if len(failed_in_a_row) >= MAX_CONSECUTIVE_FAILURES:
            raise ValueError(
                f"{len(failed_in_a_row)} different cases failed in a row; fix the cause, "
                "then resume the campaign"
            )
        if before_dispatch is not None:
            key = (run.model, run.repetition, case.case_id)
            before_dispatch(*key, planned[key])
        _review_case(
            case,
            run,
            campaign=campaign,
            results_dir=results_dir,
            log_path=log_path,
            planned=planned,
            template=template.model_copy(
                update={"pins": pins, "synthetic": campaign.protocol.synthetic}
            ),
            budget=budget,
            spend=spend,
            synthetic_review=synthetic_review,
        )
        if case.case_id in run.rows:
            failed_in_a_row.clear()
        else:
            failed_in_a_row.add(case.case_id)
    if spend.known_usd > spend.ceiling_usd:
        raise ValueError("reported campaign spend exceeded the approved ceiling")
    missing = sum(len(campaign.cases) - len(run.rows) for run in runs)
    if missing:
        raise ValueError(f"{missing} reviews failed; resume the campaign to repeat only those")


def _review_case(
    case: DetectionCase,
    run: _Run,
    *,
    campaign: _Campaign,
    results_dir: Path,
    log_path: Path,
    planned: dict[AttemptKey, int],
    template: BenchmarkResultSet,
    budget: ReviewBudget,
    spend: _Spend,
    synthetic_review: bool,
) -> None:
    """Review one case and save the run's result set and receipt with it folded in."""
    observations = _ReviewObservations()
    kept: dict[str, int] = {}
    if synthetic_review:
        from evals.synthetic_campaign import stub_review_fn

        review_source: ReviewFn = stub_review_fn(observations.single_attempt_cases.append)
    else:
        review_source = _review_fn(run.model, budget, campaign, spend, observations)
    saved = run.result.detection if run.result is not None else None
    recorded_at = run.result.pins.recorded_at if run.result is not None else _now()
    detection = run_live_detection(
        [case],
        provider=run.model.split("/", 1)[0],
        model=run.model,
        review_fn=_logged_review(
            review_source,
            log_path=log_path,
            model=run.model,
            repetition=run.repetition,
            planned=planned,
            kept=kept,
        ),
        results_dir=results_dir,
        slack=campaign.manifest.scoring_line_slack,
        immutable_model_pin=run.model,
        budget=budget,
        raw_dir=Path(saved.raw_findings_dir) if saved is not None else None,
    )
    result = template.model_copy(
        update={
            "pins": template.pins.model_copy(update={"recorded_at": recorded_at}),
            "detection": _merge_detection(campaign, saved, detection),
        }
    )
    earlier = run.receipt
    costs = dict(earlier.recorded_costs) if earlier else {}
    superseded = list(earlier.superseded_costs) if earlier else []
    if case.case_id in costs:
        superseded.append(costs.pop(case.case_id))
    attempts = dict(earlier.case_attempts) if earlier else {}
    dispatched = set(earlier.single_attempt_cases) if earlier else set()
    scored = not detection.failed_case_ids
    receipt = _RunReceipt(
        protocol_sha256=campaign.protocol_sha256,
        result_sha256="0" * 64,
        repetition=run.repetition,
        model=run.model,
        context_sha256=campaign.protocol.context_sha256,
        single_attempt_cases=sorted(
            dispatched | (set(observations.single_attempt_cases) if scored else set())
        ),
        recorded_costs=costs | observations.recorded_costs,
        case_attempts=attempts | (kept if scored else {}),
        superseded_costs=superseded,
    )
    next_result, next_receipt = _next_paths(run.path)
    write_result_set(
        result, results_dir=results_dir, filename=next_result.name, update_latest=False
    )
    receipt = receipt.model_copy(update={"result_sha256": _sha256(next_result)})
    write_text_atomically(next_receipt, receipt.model_dump_json())
    _finish_save(run.path)
    run.result, run.receipt = result, receipt


def _summarize_provider(
    campaign: _Campaign, model: str, runs: list[tuple[BenchmarkResultSet, _RunReceipt]]
) -> dict[str, object]:
    """Use the existing raw artifact validator before duplicate-aware scoring."""
    cases = {case.case_id: case for case in campaign.cases}
    records: list[RunRecords] = []
    for result, run_receipt in runs:
        _provider_metrics(
            campaign.manifest, result, model, manifest_root=campaign.manifest_path.parent
        )
        detection = result.detection
        assert detection is not None
        if sorted(run_receipt.single_attempt_cases) != sorted(cases):
            raise ValueError(f"missing or repeated pinned dispatch evidence for {model}")
        recorded_costs = run_receipt.recorded_costs
        if not recorded_costs.keys() <= cases.keys() or any(
            cost > campaign.manifest.per_review_cost_budget_usd for cost in recorded_costs.values()
        ):
            raise ValueError(f"invalid recorded review costs for {model}")
        rows: list[CaseRecord] = []
        for row in sorted(detection.case_results, key=lambda row: row.case_id):
            receipt = row.execution_receipt
            assert receipt is not None
            raw = Path(receipt.raw_findings_path).read_bytes()
            if hashlib.sha256(raw).hexdigest() != receipt.raw_findings_sha256:
                raise ValueError(f"case {row.case_id} raw findings hash drift")
            case = cases[row.case_id]
            counts = score_case(
                json.loads(raw),
                load_baseline_issues(json.loads(case.baseline_path.read_bytes())),
                closed_world=case.closed_world,
                slack=campaign.manifest.scoring_line_slack,
                verdict=receipt.verdict,
            )
            if receipt.cost_usd is not None and recorded_costs.get(row.case_id) != receipt.cost_usd:
                raise ValueError(f"case {row.case_id} recorded cost disagrees with receipt")
            rows.append(
                CaseRecord(
                    case_id=row.case_id,
                    counts=counts,
                    elapsed_seconds=receipt.elapsed_seconds,
                    cost_usd=receipt.cost_usd,
                )
            )
        records.append(
            RunRecords(
                rows=rows,
                recorded_costs=recorded_costs,
                superseded_costs=run_receipt.superseded_costs,
            )
        )
    return provider_metrics(model, records)


def summarize_campaign(protocol_path: Path, results_dir: Path) -> dict[str, object]:
    """Verify every complete run and recompute provider statistics from raw findings.

    Args:
        protocol_path (Path): The approved protocol used for live execution.
        results_dir (Path): The run directory and its recorded receipts.

    Returns:
        dict[str, object]: The provider-level report and artifact pins.

    Raises:
        ValueError: If the protocol or any result does not qualify for comparison.

    Examples:
        >>> summarize_campaign(Path("missing.json"), Path("results"))
        Traceback (most recent call last):
        ...
        FileNotFoundError: ...
    """
    seals = _recorded_seals(results_dir)
    campaign = _load_campaign(protocol_path, seals=seals)
    all_results: dict[str, list[tuple[BenchmarkResultSet, _RunReceipt]]] = {}
    result_hashes = {}
    raw_dirs: set[Path] = set()
    for model in campaign.manifest.models:
        all_results[model] = []
        for repetition in range(1, campaign.protocol.repetitions + 1):
            path = _result_path(results_dir, repetition, model.split("/", 1)[0])
            data = path.read_bytes()
            result = BenchmarkResultSet.model_validate_json(data)
            if result.detection is None or result.pins.working_tree_clean is not True:
                raise ValueError(f"{path.name}: missing clean-checkout detection result")
            if result.pins.line_slack != campaign.manifest.scoring_line_slack:
                raise ValueError(f"{path.name}: line slack is not the campaign's line slack")
            raw_dir = Path(result.detection.raw_findings_dir).resolve()
            if raw_dir in raw_dirs or raw_dir.parent != (results_dir / "raw-findings").resolve():
                raise ValueError(f"{path.name}: repeated or out-of-campaign raw findings directory")
            raw_dirs.add(raw_dir)
            receipt_path = path.with_suffix(".receipt.json")
            receipt_bytes = receipt_path.read_bytes()
            receipt = _RunReceipt.model_validate_json(receipt_bytes)
            result_sha256 = hashlib.sha256(data).hexdigest()
            if (
                receipt.protocol_sha256 != campaign.protocol_sha256
                or receipt.result_sha256 != result_sha256
                or receipt.repetition != repetition
                or receipt.model != model
                or receipt.context_sha256 != campaign.protocol.context_sha256
            ):
                raise ValueError(f"{path.name}: run receipt does not match the repeated campaign")
            all_results[model].append((result, receipt))
            result_hashes[path.name] = result_sha256
            result_hashes[receipt_path.name] = hashlib.sha256(receipt_bytes).hexdigest()
    loaded_runs = [result for runs in all_results.values() for result, _ in runs]
    _validate_common_protocol(loaded_runs, campaign.judge)
    # Convention 14: the labels were frozen before the first provider call.
    label_receipt = load_label_receipt(
        campaign.manifest,
        manifest_root=campaign.manifest_path.parent,
        first_run_at=min(result.pins.recorded_at for result in loaded_runs),
        seals=seals,
    )
    log_path = results_dir.resolve().parent / ATTEMPT_LOG_FILENAME
    if not log_path.is_file():
        raise ValueError("the campaign attempt log is missing")
    discarded = discarded_attempts(
        attempt_history(read_attempt_log(log_path)), campaign.manifest.models
    )
    providers = [
        {
            **_summarize_provider(campaign, model, results),
            "discarded_attempts": discarded[model],
        }
        for model, results in all_results.items()
    ]
    spend = math.fsum(
        float(value) for row in providers if isinstance(value := row["known_spend_usd"], float)
    )
    if spend > campaign.manifest.total_campaign_spend_ceiling_usd:
        raise ValueError("recorded review costs exceed the repeat campaign ceiling")
    summary: dict[str, object] = {
        "schema_version": "1.0.0",
        "campaign_id": campaign.manifest.campaign_id,
        "split": campaign.protocol.split,
        "protocol_sha256": campaign.protocol_sha256,
        "campaign_sha256": campaign.protocol.campaign_sha256,
        "corpus_commit": campaign.manifest.corpus_commit,
        "mergecraft_commit": all_results[campaign.manifest.models[0]][0][0].pins.mergecraft_commit,
        "campaign_date": min(result.pins.recorded_at for result in loaded_runs).date().isoformat(),
        "reserved_spend_usd": campaign.manifest.reserved_spend_usd * campaign.protocol.repetitions,
        "campaign_spend_ceiling_usd": campaign.manifest.total_campaign_spend_ceiling_usd,
        "input_result_sha256": result_hashes,
        "case_count": len(campaign.cases),
        "repetitions": campaign.protocol.repetitions,
        "bootstrap_samples": BOOTSTRAP_SAMPLES,
        "bootstrap_seed": BOOTSTRAP_SEED,
        "label_receipt": {
            "raters": label_receipt.raters,
            "label_status": label_receipt.label_status,
            "case_kappa": label_receipt.agreement.case_kappa if label_receipt.agreement else None,
            "raw_agreement": (
                label_receipt.agreement.raw_agreement if label_receipt.agreement else None
            ),
            "location_agreement": (
                label_receipt.agreement.location_agreement if label_receipt.agreement else None
            ),
        },
        "providers": providers,
    }
    if campaign.manifest.unversioned_models:
        summary["unversioned_models"] = campaign.manifest.unversioned_models
        summary["last_run_date"] = (
            max(result.pins.recorded_at for result in loaded_runs).date().isoformat()
        )
    if campaign.manifest.operator_custody:
        summary["operator_custody"] = True
    if campaign.protocol.synthetic:
        summary["synthetic"] = True
    return summary


def seal_resolution_addendum(protocol_path: Path, results_dir: Path, addendum: str) -> LabelSeal:
    """Seal one late resolution file and record it beside the campaign's seals.

    The addendum (a path relative to the manifest's directory) must name the
    sealed resolution's hash in ``amends``; which cases it may settle is checked
    by the summary and by the release gate.

    Args:
        protocol_path (Path): The approved protocol.
        results_dir (Path): The campaign's results directory.
        addendum (str): The addendum's path relative to the manifest directory.

    Returns:
        LabelSeal: The addendum's seal.

    Raises:
        ValueError: No seals exist yet, one is already sealed, or it names
            another resolution.
    """
    protocol = RepeatProtocol.model_validate_json(protocol_path.read_bytes())
    manifest_path = _resolve_verified(
        protocol_path.parent, protocol.campaign_manifest, protocol.campaign_sha256
    )
    seals_path = results_dir.resolve().parent / SEALS_FILENAME
    if not seals_path.is_file():
        raise ValueError("no label seals are recorded for this campaign")
    seals = LabelSeals.model_validate_json(seals_path.read_bytes())
    if seals.addendum is not None:
        raise ValueError("the campaign already has a sealed resolution addendum")
    relative = Path(addendum)
    path = manifest_path.parent / relative
    if relative.is_absolute() or ".." in relative.parts or not path.is_file():
        raise ValueError("the addendum must be a file below the manifest directory")
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict) or document.get("amends") != seals.resolution.sha256:
        raise ValueError("the addendum does not name the sealed resolution")
    seal = LabelSeal(path=relative.as_posix(), sha256=canonical_sha256(path), sealed_at=_now())
    sealed = seals.model_copy(update={"addendum": seal})
    write_text_atomically(seals_path, sealed.model_dump_json(indent=2) + "\n")
    return seal


def draw_sample(population_path: Path, campaign_id: str, size: int) -> CampaignSample:
    """Record one draw of ``size`` candidates from a population file.

    The population is a JSON list of pull-request URLs. The seed is derived
    from the population and the campaign id (``sample_seed``), so it is fixed
    before anything is drawn.

    Args:
        population_path (Path): JSON list of candidate pull-request URLs.
        campaign_id (str): The campaign id the manifest will carry.
        size (int): How many candidates to draw.

    Returns:
        CampaignSample: The ``samples`` entry for the manifest, with no exclusions.

    Raises:
        ValueError: The population or the size is outside what the gate accepts.
    """
    population = json.loads(population_path.read_text(encoding="utf-8"))
    if not isinstance(population, list) or not all(isinstance(url, str) for url in population):
        raise ValueError("the population must be a JSON list of pull-request URLs")
    if len(population) < MIN_SAMPLE_POPULATION:
        raise ValueError(f"the population must hold at least {MIN_SAMPLE_POPULATION} candidates")
    if size > MAX_SAMPLE_FRACTION * len(population):
        raise ValueError("a draw may take at most half of its population")
    return CampaignSample(
        seed=sample_seed(population, campaign_id), population=sorted(population), size=size
    )


def _main() -> None:
    """Expose operator-only live execution and credential-free rescore."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument(
        "command", choices=["run", "summarize", "context-sha256", "seal-addendum", "draw"]
    )
    parser.add_argument(
        "path",
        type=Path,
        help="Repeat protocol, repo/ for context-sha256, or the population file for draw.",
    )
    parser.add_argument("results_dir", type=Path, nargs="?")
    parser.add_argument("addendum", nargs="?", help="seal-addendum: path below the manifest.")
    parser.add_argument("--campaign-id", default=None, help="draw: the campaign id.")
    parser.add_argument("--size", type=int, default=None, help="draw: candidates to draw.")
    parser.add_argument(
        "--discard-reason",
        default=None,
        help="run: why the attempts already in the attempt log are discarded.",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="run: continue the saved campaign; only cases without a kept review run.",
    )
    parser.add_argument(
        "--synthetic-review",
        action="store_true",
        help="run: use the deterministic synthetic stub review (synthetic campaigns only).",
    )
    args = parser.parse_args()
    try:
        import sys

        if args.command == "context-sha256":
            if args.results_dir is not None:
                parser.error("context-sha256 expects only the repository directory")
            sys.stdout.write(context_sha256(args.path) + "\n")
            return
        if args.command == "draw":
            if args.campaign_id is None or args.size is None:
                parser.error("draw requires --campaign-id and --size")
            sample = draw_sample(args.path, args.campaign_id, args.size)
            sys.stdout.write(sample.model_dump_json(indent=2) + "\n")
            return
        if args.results_dir is None:
            parser.error(f"{args.command} requires a results directory")
        if args.command == "run":
            run_campaign(
                args.path,
                args.results_dir,
                discard_reason=args.discard_reason,
                synthetic_review=bool(args.synthetic_review),
                resume=bool(args.resume),
            )
        elif args.command == "seal-addendum":
            if args.addendum is None:
                parser.error("seal-addendum requires the addendum path")
            seal = seal_resolution_addendum(args.path, args.results_dir, args.addendum)
            sys.stdout.write(seal.model_dump_json() + "\n")
        else:
            json.dump(summarize_campaign(args.path, args.results_dir), sys.stdout, indent=2)
            sys.stdout.write("\n")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"campaign refused: {exc}\n")


if __name__ == "__main__":
    _main()
