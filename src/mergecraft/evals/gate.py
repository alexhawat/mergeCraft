"""Release regression gate over benchmark result sets (EV3).

A candidate :class:`~mergecraft.evals.benchmark.BenchmarkResultSet` is
compared against the published baseline with a **declared tolerance band**:
a metric that regresses by more than the band fails the release, and noise
inside the band passes. The comparison is direction-aware — a *drop* in
``decision_replay_pass_rate`` regresses, while a *rise* in
``unsafe_approval_rate`` / ``clean_block_rate`` regresses, because those are
safety-opposite failure modes a single scalar cannot express (#140).

The release log must say *which* number moved, not just "failed", so
:attr:`GateReport.regressed_metrics` names every regressed metric and
:attr:`GateReport.deltas` carries the full baseline/candidate/delta ledger.

Gated metrics:

- Structural replay (always compared, **exactly** — the replay is
  deterministic, so no tolerance applies; W3.3-4): the case counts
  (``cases_total`` and ``cases_replayable`` must not fall, ``cases_regression``
  must not rise), every baseline case's status/decision (a deleted or flipped
  case fails by id), and ``decision_replay_pass_rate``
  (higher is better), ``unsafe_approval_rate``, ``clean_block_rate`` and
  ``inconclusive_rate`` (lower is better). ``inconclusive_rate`` is gated
  because a crashed or non-replayable case leaves the unsafe-approval
  denominator, so the rate the gate watches could only improve; the
  inconclusive rate records the evidence that went missing (U5).
- Live detection join (compared only when **both** result sets carry it —
  an absent half is skipped, never fabricated): ``detection.recall``,
  ``detection.corpus_confirmed_precision`` and ``detection.f1`` (all higher
  is better), plus ``detection.failed_case_rate`` (lower is better). The
  detection aggregate excludes every case whose review failed, so the fold
  reports recall/precision/F1 of ``1.0`` when *nothing* survived; the gate
  must count the failed cases the fold drops, or an all-failed run reads as
  perfect (U5).
- Convergence corpus (compared only when **both** result sets carry a
  ``convergence`` block — W10): ``convergence.mean_first_pass_recall`` (higher
  is better). When that block is present the gate also enforces the **paired
  DG1 precision floor** via :func:`mergecraft.findings.precision_corpus.evaluate_dg1_precision_corpus`
  — recall must stay at or above :data:`~mergecraft.findings.precision_corpus.PRE_DG1_BASELINE`
  and corpus-confirmed precision must not fall below the same baseline.

With ``require_halves=True`` (release mode, EV-D11) a baseline half the
candidate drops is itself a regression: the missing half is named, because a
release candidate that silently omits its detection half would otherwise pass.
The default keeps the PR check's behaviour — its candidate never carries
detection, so an absent half stays skipped.

Pure core: no I/O except in :func:`load_result_set`, which the caller hands
an explicit path; no ``os.environ`` reads; nothing at import time (§W11.6).
The CLI shell is ``mergecraft eval gate --baseline … --candidate …``.
The PR-check helper is :func:`format_pr_gate_summary`: it states the
structural-replay scope (not live detection) and names each
:attr:`GateReport.regressed_metrics` row with baseline / candidate / delta.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from typing import TYPE_CHECKING, Any, Final, Literal

from pydantic import BaseModel, ConfigDict

from mergecraft.evals.benchmark import BenchmarkResultSet
from mergecraft.evals.publication import BenchmarkCampaignManifest, load_label_receipt

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from mergecraft.evals.convergence import ConvergenceMetrics

#: The declared tolerance band (EV3): wider than one-case noise on the
#: current corpus, far narrower than any material multi-case regression.
DEFAULT_GATE_TOLERANCE: Final[float] = 0.02

Direction = Literal["higher_is_better", "lower_is_better"]

#: Structural gate metrics — always compared.
_STRUCTURAL_GATE_METRICS: Final[tuple[tuple[str, Direction], ...]] = (
    ("decision_replay_pass_rate", "higher_is_better"),
    ("unsafe_approval_rate", "lower_is_better"),
    ("clean_block_rate", "lower_is_better"),
    ("inconclusive_rate", "lower_is_better"),
)

#: Detection-join gate metrics — compared only when both sides ran detection.
_DETECTION_GATE_METRICS: Final[tuple[tuple[str, Direction], ...]] = (
    ("recall", "higher_is_better"),
    ("corpus_confirmed_precision", "higher_is_better"),
    ("f1", "higher_is_better"),
)

#: Detection coverage metric — compared when both sides carry detection (U5).
#: A computed property on ``DetectionMetrics``, not a serialised field (EV-D2).
_DETECTION_FAILED_CASE_METRIC: Final[str] = "detection.failed_case_rate"

#: Metric naming a baseline half the candidate dropped under
#: ``require_halves`` (EV-D11). ``0.0`` means the half is present.
_MISSING_HALF_METRIC: Final[str] = "detection.missing_half"

#: Convergence corpus gate metrics — compared when both result sets carry
#: a ``convergence`` block (W10).
_CONVERGENCE_GATE_METRICS: Final[tuple[tuple[str, Direction], ...]] = (
    ("convergence.mean_first_pass_recall", "higher_is_better"),
    ("convergence.mean_leakage_rate", "lower_is_better"),
)

_CONVERGENCE_METRIC_ACCESSORS: Final[dict[str, Callable[[ConvergenceMetrics], float]]] = {
    "convergence.mean_first_pass_recall": lambda convergence: convergence.mean_first_pass_recall,
    "convergence.mean_leakage_rate": lambda convergence: convergence.mean_leakage_rate,
}


class MetricDelta(BaseModel):
    """One gated metric's baseline → candidate movement."""

    model_config = ConfigDict(extra="forbid")

    metric: str
    baseline: float
    candidate: float
    #: Signed movement (``candidate - baseline``) — negative is a drop.
    delta: float
    #: True when the movement is a regression beyond the tolerance band.
    regressed: bool
    #: ``rate`` rows are fractions; ``count`` rows are whole numbers (case
    #: counts and per-case status checks), compared exactly.
    kind: Literal["rate", "count"] = "rate"


class GateReport(BaseModel):
    """Outcome of gating a candidate result set against the baseline."""

    model_config = ConfigDict(extra="forbid")

    passed: bool
    tolerance: float
    deltas: list[MetricDelta]
    #: Names of every metric that regressed beyond the band, in comparison
    #: order. Empty iff ``passed``.
    regressed_metrics: tuple[str, ...]


def _regressed(
    *, direction: Direction, baseline: float, candidate: float, tolerance: float
) -> bool:
    if direction == "higher_is_better":
        return baseline - candidate > tolerance
    return candidate - baseline > tolerance


def _compare(
    metric: str,
    direction: Direction,
    baseline: float,
    candidate: float,
    tolerance: float,
    *,
    kind: Literal["rate", "count"] = "rate",
) -> MetricDelta:
    return MetricDelta(
        metric=metric,
        baseline=baseline,
        candidate=candidate,
        delta=candidate - baseline,
        regressed=_regressed(
            direction=direction, baseline=baseline, candidate=candidate, tolerance=tolerance
        ),
        kind=kind,
    )


def format_delta_value(delta: MetricDelta, value: float, *, signed: bool = False) -> str:
    """Render a ledger value: whole numbers for ``count`` rows, percent otherwise."""
    if delta.kind == "count":
        return f"{value:+.0f}" if signed else f"{value:.0f}"
    return f"{value:+.2%}" if signed else f"{value:.2%}"


def _structural_count_deltas(
    baseline: BenchmarkResultSet, candidate: BenchmarkResultSet
) -> list[MetricDelta]:
    """Exact case-count and per-case checks for the deterministic structural replay.

    The replay is a pure function of the recorded bank, so there is no noise to
    tolerate: a rate can hide a deleted or flipped case, a count and a per-case
    status/decision comparison cannot. Cases present only in the candidate are
    additions and do not regress; a baseline case that vanished or changed
    status or decision does.
    """
    deltas = [
        _compare(
            "structural.cases_total",
            "higher_is_better",
            baseline.metrics.cases_total,
            candidate.metrics.cases_total,
            0.0,
            kind="count",
        ),
        _compare(
            "structural.cases_replayable",
            "higher_is_better",
            baseline.metrics.cases_replayable,
            candidate.metrics.cases_replayable,
            0.0,
            kind="count",
        ),
        _compare(
            "structural.cases_regression",
            "lower_is_better",
            baseline.metrics.cases_regression,
            candidate.metrics.cases_regression,
            0.0,
            kind="count",
        ),
    ]
    candidate_rows = {row.case_id: row for row in candidate.case_results}
    for base_row in baseline.case_results:
        row = candidate_rows.get(base_row.case_id)
        if row is None:
            deltas.append(
                _compare(
                    f"structural.case_missing:{base_row.case_id}",
                    "lower_is_better",
                    0.0,
                    1.0,
                    0.0,
                    kind="count",
                )
            )
        elif (row.status, row.current_decision, row.replayable) != (
            base_row.status,
            base_row.current_decision,
            base_row.replayable,
        ):
            deltas.append(
                _compare(
                    f"structural.case_changed:{base_row.case_id}",
                    "lower_is_better",
                    0.0,
                    1.0,
                    0.0,
                    kind="count",
                )
            )
    return deltas


def _convergence_metric_value(result: BenchmarkResultSet, metric: str) -> float:
    convergence = result.convergence
    if convergence is None:
        msg = f"result set has no convergence block for {metric!r}"
        raise ValueError(msg)
    accessor = _CONVERGENCE_METRIC_ACCESSORS.get(metric)
    if accessor is None:
        msg = f"unknown convergence gate metric {metric!r}"
        raise ValueError(msg)
    return float(accessor(convergence))


def _append_dg1_precision_floor(deltas: list[MetricDelta]) -> None:
    """Enforce the DG1 precision corpus paired constraint (W10)."""
    from mergecraft.findings.precision_corpus import (
        PRE_DG1_BASELINE,
        evaluate_dg1_precision_corpus,
    )

    precision = evaluate_dg1_precision_corpus()
    deltas.append(
        _compare(
            "dg1.recall",
            "higher_is_better",
            PRE_DG1_BASELINE.recall,
            precision.recall,
            tolerance=0.0,
        )
    )
    deltas.append(
        _compare(
            "dg1.corpus_confirmed_precision",
            "higher_is_better",
            PRE_DG1_BASELINE.corpus_confirmed_precision,
            precision.corpus_confirmed_precision,
            tolerance=0.0,
        )
    )


def eval_gate(
    *,
    candidate: BenchmarkResultSet,
    baseline: BenchmarkResultSet,
    tolerance: float = DEFAULT_GATE_TOLERANCE,
    require_halves: bool = False,
) -> GateReport:
    """Compare two result sets' scalar gate metrics, direction-aware.

    Pure: the caller owns how the result sets were produced. The structural
    replay is deterministic, so its rates, case counts and per-case
    status/decision are compared exactly (zero tolerance). ``tolerance`` is the
    noise band for the live-detection and convergence metrics only: one of
    those regresses when it moves in its bad direction by strictly more than
    ``tolerance``.

    ``require_halves`` (EV-D11) turns a *missing* half into a regression: when
    the baseline carries a detection half and the candidate does not, the gate
    fails and names the absent half. Without it (the PR check's default) the
    absent half is skipped as before.

    Raises:
        ValueError: ``tolerance`` is negative.
    """
    if tolerance < 0:
        msg = f"tolerance must be >= 0; got {tolerance}"
        raise ValueError(msg)

    deltas: list[MetricDelta] = []
    for metric, direction in _STRUCTURAL_GATE_METRICS:
        deltas.append(
            _compare(
                metric,
                direction,
                getattr(baseline.metrics, metric),
                getattr(candidate.metrics, metric),
                # Structural replay is deterministic: zero tolerance (W3.3-4).
                0.0,
            )
        )
    deltas.extend(_structural_count_deltas(baseline, candidate))

    if baseline.detection is not None and candidate.detection is not None:
        for metric, direction in _DETECTION_GATE_METRICS:
            deltas.append(
                _compare(
                    f"detection.{metric}",
                    direction,
                    getattr(baseline.detection.aggregate, metric),
                    getattr(candidate.detection.aggregate, metric),
                    tolerance,
                )
            )
        deltas.append(
            _compare(
                _DETECTION_FAILED_CASE_METRIC,
                "lower_is_better",
                baseline.detection.failed_case_rate,
                candidate.detection.failed_case_rate,
                tolerance,
            )
        )
    elif require_halves and baseline.detection is not None and candidate.detection is None:
        # Presence check, not a tolerance-banded comparison: a dropped half is
        # an absolute regression, named so the release log says which half went
        # missing (EV-D11).
        deltas.append(
            _compare(
                _MISSING_HALF_METRIC,
                "lower_is_better",
                0.0,
                1.0,
                tolerance=0.0,
            )
        )

    if baseline.convergence is not None and candidate.convergence is not None:
        for metric, direction in _CONVERGENCE_GATE_METRICS:
            deltas.append(
                _compare(
                    metric,
                    direction,
                    _convergence_metric_value(baseline, metric),
                    _convergence_metric_value(candidate, metric),
                    tolerance,
                )
            )
        _append_dg1_precision_floor(deltas)

    regressed = tuple(delta.metric for delta in deltas if delta.regressed)
    return GateReport(
        passed=not regressed,
        tolerance=tolerance,
        deltas=deltas,
        regressed_metrics=regressed,
    )


def load_result_set(path: Path) -> BenchmarkResultSet:
    """Load a :class:`BenchmarkResultSet` from a JSON file on disk."""
    return BenchmarkResultSet.model_validate(json.loads(path.read_text(encoding="utf-8")))


def format_pr_gate_summary(report: GateReport) -> str:
    """Render the PR-check summary: structural scope plus a metric ledger.

    The check proves structural replay, not live detection quality (E-D3).
    On failure each :attr:`GateReport.regressed_metrics` row is named with
    its baseline, candidate, and delta.

    Args:
        report: Outcome of :func:`eval_gate`.

    Returns:
        Markdown suitable for ``GITHUB_STEP_SUMMARY``.

    Raises:
        TypeError: ``report`` is not a :class:`GateReport`.
    """
    if not isinstance(report, GateReport):
        msg = "format_pr_gate_summary requires a GateReport"
        raise TypeError(msg)

    outcome = "passed" if report.passed else "failed"
    lines = [
        "This check proves structural replay, not live detection quality.",
        "",
        f"Eval regression gate: {outcome} (tolerance {report.tolerance:.2%}).",
    ]
    if report.regressed_metrics:
        lines.append("")
        lines.append("Regressed metrics:")
        by_name = {delta.metric: delta for delta in report.deltas}
        for metric in report.regressed_metrics:
            delta = by_name[metric]
            lines.append(
                f"- {delta.metric}: baseline {format_delta_value(delta, delta.baseline)} / "
                f"candidate {format_delta_value(delta, delta.candidate)} / "
                f"delta {format_delta_value(delta, delta.delta, signed=True)}"
            )
    return "\n".join(lines)


class PublishedCampaignSummary(BaseModel):
    """The subset of a campaign summary the release check reads."""

    model_config = ConfigDict(extra="allow")

    campaign_id: str
    synthetic: bool = False
    repetitions: int
    input_result_sha256: dict[str, str]
    providers: list[dict[str, Any]]
    case_count: int


class PublishedDetectionCheck(BaseModel):
    """Why a published detection result may or may not gate a release."""

    model_config = ConfigDict(extra="forbid")

    passed: bool
    reason: str


def _refused(reason: str) -> PublishedDetectionCheck:
    return PublishedDetectionCheck(passed=False, reason=reason)


def check_published_detection(
    directory: Path,
    *,
    minimum_clean_cases: int = 30,
    minimum_defective_cases: int = 30,
) -> PublishedDetectionCheck:
    """Verify that ``directory`` holds a publishable live detection result.

    The check is additive to the structural gate: it reads the committed
    summary, manifest, label receipt and run result sets, and refuses a
    release when any input is missing, has drifted, is synthetic, has fewer
    than three complete runs per provider, or falls below the release bar.

    Args:
        directory: Campaign directory holding ``summary.json``, ``manifest.json``
            and ``runs/``.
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
        summary = PublishedCampaignSummary.model_validate_json(summary_path.read_bytes())
    except ValueError as exc:
        return _refused(f"published detection summary is invalid: {exc}")
    manifest_path = directory / "manifest.json"
    if not manifest_path.is_file():
        return _refused("published detection manifest is missing")
    try:
        manifest = BenchmarkCampaignManifest.model_validate_json(manifest_path.read_bytes())
        load_label_receipt(manifest, manifest_root=directory)
    except ValueError as exc:
        return _refused(str(exc))
    if summary.campaign_id != manifest.campaign_id:
        return _refused("published detection summary and manifest name different campaigns")
    if summary.case_count != manifest.expected_case_count:
        return _refused("published detection summary case count does not match the manifest")
    summary_models = {str(provider.get("model")) for provider in summary.providers}
    if summary_models != set(manifest.models):
        return _refused("published detection summary providers do not match the manifest")

    runs: list[BenchmarkResultSet] = []
    for name, expected in sorted(summary.input_result_sha256.items()):
        path = directory / "runs" / name
        if not path.is_file():
            return _refused(f"published detection input is missing: {name}")
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            return _refused(f"published detection input hash mismatch: {name}")
        if name.endswith(".receipt.json"):
            # A run receipt is hash-covered, not a result set.
            continue
        try:
            result = BenchmarkResultSet.model_validate_json(path.read_bytes())
        except ValueError as exc:
            return _refused(f"published detection input is invalid: {name}: {exc}")
        if result.detection is None:
            return _refused(f"published detection run has no detection result: {name}")
        if result.detection.cases_failed:
            return _refused(f"published detection run is partial: {name}")
        runs.append(result)

    required_runs = max(3, summary.repetitions)
    for model in manifest.models:
        count = sum(1 for run in runs if run.detection is not None and run.detection.model == model)
        if count < required_runs:
            return _refused(
                f"published detection needs three complete runs for {model}: {count} of "
                f"{required_runs}"
            )

    classes = Counter(case.provenance.case_class for case in manifest.cases)
    if classes["clean"] < minimum_clean_cases or classes["defective"] < minimum_defective_cases:
        return _refused(
            "below_release_bar: "
            f"{classes['clean']} clean and {classes['defective']} defective cases; "
            f"the release bar is {minimum_clean_cases} and {minimum_defective_cases}"
        )

    synthetic = (
        summary.synthetic
        or manifest.synthetic
        or manifest.campaign_id.startswith("synthetic-")
        or any(case.case_id.startswith("synthetic-") for case in manifest.cases)
        or any(run.synthetic for run in runs)
    )
    if synthetic:
        return _refused("synthetic campaign input cannot be published")
    return PublishedDetectionCheck(passed=True, reason="published detection result validated")


__all__ = [
    "DEFAULT_GATE_TOLERANCE",
    "Direction",
    "GateReport",
    "MetricDelta",
    "PublishedCampaignSummary",
    "PublishedDetectionCheck",
    "check_published_detection",
    "eval_gate",
    "format_delta_value",
    "format_pr_gate_summary",
    "load_result_set",
]
