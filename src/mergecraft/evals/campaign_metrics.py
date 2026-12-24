"""Provider metrics of a repeated detection campaign, computed from per-case records.

The campaign summariser and the release gate both call this module, so the
numbers a summary states and the numbers the gate recomputes come from one
implementation: rescore each case's raw findings against its frozen baseline,
pool the counts per provider, and derive the ratios, the case-clustered
bootstrap intervals, the between-run spread, latency and cost.

Module: mergecraft.evals.campaign_metrics
Depends: mergecraft.evals.publication, mergecraft.evals.scoring

Exports:
    Classes:
        CaseCounts — One case attempt's counts for the clustered statistics.
        CaseRecord — One case of one run: its counts, latency and cost.
        RunRecords — Every case record of one run and its recorded costs.
    Functions:
        score_case — Rescore one case's raw findings against its baseline.
        provider_metrics — A provider's summary metrics from its runs.
        metrics_mismatch — The first stated number that differs from the computed one.
"""

from __future__ import annotations

import math
import random
import statistics
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, NamedTuple

from mergecraft.evals.publication import _percentile
from mergecraft.evals.scoring import load_reported_findings, score_findings

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from mergecraft.evals.scoring import BaselineIssue

#: Bootstrap draws behind each case-clustered interval.
BOOTSTRAP_SAMPLES = 2000
#: Seed of the bootstrap, so an interval recomputes to the same value.
BOOTSTRAP_SEED = 1379
#: Absolute tolerance for a stated ratio; counts compare exactly.
RATIO_TOLERANCE = 1e-9


class CaseCounts(NamedTuple):
    """One case attempt's counts for the clustered statistics."""

    found: int = 0
    issues: int = 0
    reported: int = 0
    attempts: int = 0
    defect_reviews: int = 0
    clean_reviews: int = 0
    clean_reviews_with_findings: int = 0
    clean_findings: int = 0
    unsafe_approvals: int = 0
    false_blocks: int = 0
    unverified_reviews: int = 0


@dataclass(frozen=True)
class CaseRecord:
    """One case of one run: its rescored counts, latency and reported cost."""

    case_id: str
    counts: CaseCounts
    elapsed_seconds: float
    cost_usd: float | None


@dataclass(frozen=True)
class RunRecords:
    """Every case record of one run and the costs its run receipt recorded."""

    rows: Sequence[CaseRecord]
    recorded_costs: Mapping[str, float]
    #: Costs of attempts a later attempt replaced: spend, but not a review's cost.
    superseded_costs: Sequence[float] = ()


def score_case(
    raw_findings: Any,
    issues: Sequence[BaselineIssue],
    *,
    closed_world: bool,
    slack: int,
    verdict: str,
) -> CaseCounts:
    """Rescore one case's raw findings after dropping same-location duplicates.

    Args:
        raw_findings: The decoded raw-findings document (``{"findings": [...]}``).
        issues: The case's frozen baseline issues.
        closed_world: Whether the baseline is closed-world.
        slack: The campaign's line slack.
        verdict: The review's recorded verdict.

    Returns:
        CaseCounts: The case's counts.
    """
    findings = load_reported_findings(raw_findings)
    duplicates = set(score_findings([], findings, slack=0).duplicate_finding_indexes)
    unique = [row for index, row in enumerate(findings) if index not in duplicates]
    scored = score_findings(list(issues), unique, closed_world=closed_world, slack=slack)
    clean = not issues
    return CaseCounts(
        scored.found,
        len(issues),
        len(unique),
        1,
        int(not clean),
        int(clean),
        int(clean and bool(unique)),
        len(unique) if clean else 0,
        int(not clean and verdict == "approve"),
        int(clean and verdict == "request_changes"),
        int(verdict == "none"),
    )


def _sum_counts(rows: Sequence[CaseCounts]) -> CaseCounts:
    """Pool counts before taking a ratio."""
    return (
        CaseCounts(*(sum(column) for column in zip(*rows, strict=True))) if rows else CaseCounts()
    )


def _ratio(numerator: int, denominator: int) -> float | None:
    """Keep undefined rates null."""
    return numerator / denominator if denominator else None


def _intervals(clusters: list[CaseCounts]) -> dict[str, tuple[float, float] | None]:
    """Draw whole case ids with replacement, carrying all their attempts."""
    randomizer = random.Random(BOOTSTRAP_SEED)
    precision: list[float] = []
    recall: list[float] = []
    unsafe: list[float] = []
    false_block: list[float] = []
    verified = not any(counts.unverified_reviews for counts in clusters)
    if len(clusters) >= 2:
        for _ in range(BOOTSTRAP_SAMPLES):
            counts = _sum_counts(randomizer.choices(clusters, k=len(clusters)))
            if counts.reported:
                precision.append(counts.found / counts.reported)
            if counts.issues:
                recall.append(counts.found / counts.issues)
            if counts.defect_reviews:
                unsafe.append(counts.unsafe_approvals / counts.defect_reviews)
            if counts.clean_reviews:
                false_block.append(counts.false_blocks / counts.clean_reviews)
    intervals = {
        f"{name}_interval_95": (_percentile(values, 0.025), _percentile(values, 0.975))
        if values
        else None
        for name, values in (
            ("precision", precision),
            ("recall", recall),
            ("unsafe_approval_rate", unsafe),
            ("false_block_rate", false_block),
        )
    }
    if not verified:
        # A review with no recorded verdict is unknown, not safe: the two
        # verdict-based rates are undefined for the whole provider.
        intervals["unsafe_approval_rate_interval_95"] = None
        intervals["false_block_rate_interval_95"] = None
    return intervals


def provider_metrics(model: str, runs: Sequence[RunRecords]) -> dict[str, object]:
    """Compute one provider's summary metrics from its runs, in repetition order.

    Args:
        model: The provider/model slug.
        runs: The provider's runs in repetition order; each run's rows in case-id order.

    Returns:
        dict[str, object]: The provider block of a campaign summary.
    """
    clusters: dict[str, list[CaseCounts]] = {}
    per_run: list[dict[str, float | None]] = []
    costs: list[float] = []
    lower_bound_costs: list[float] = []
    superseded_costs: list[float] = []
    latencies: list[float] = []
    for run in runs:
        lower_bound_costs.extend(run.recorded_costs.values())
        superseded_costs.extend(run.superseded_costs)
        for row in run.rows:
            clusters.setdefault(row.case_id, []).append(row.counts)
            latencies.append(row.elapsed_seconds)
            if row.cost_usd is not None:
                costs.append(row.cost_usd)
        pooled = _sum_counts([row.counts for row in run.rows])
        per_run.append(
            {
                "precision": _ratio(pooled.found, pooled.reported),
                "recall": _ratio(pooled.found, pooled.issues),
                "unsafe_approval_rate": (
                    None
                    if pooled.unverified_reviews
                    else _ratio(pooled.unsafe_approvals, pooled.defect_reviews)
                ),
                "false_block_rate": (
                    None
                    if pooled.unverified_reviews
                    else _ratio(pooled.false_blocks, pooled.clean_reviews)
                ),
            }
        )
    count_clusters = [_sum_counts(rows) for _, rows in sorted(clusters.items())]
    total = _sum_counts(count_clusters)
    stdev: dict[str, float | None] = {}
    for metric in ("precision", "recall", "unsafe_approval_rate", "false_block_rate"):
        values = [value for row in per_run if (value := row[metric]) is not None]
        stdev[f"{metric}_run_stdev"] = statistics.stdev(values) if len(values) > 1 else None
    reviews = len(latencies)
    cost_complete = len(costs) == reviews
    spent = [*lower_bound_costs, *superseded_costs]
    return {
        "model": model,
        "provider": model.split("/", 1)[0],
        "completed_reviews": reviews,
        "counts": total._asdict(),
        "precision": _ratio(total.found, total.reported),
        "recall": _ratio(total.found, total.issues),
        "f1": _ratio(2 * total.found, total.issues + total.reported),
        "unsafe_approval_rate": (
            None
            if total.unverified_reviews
            else _ratio(total.unsafe_approvals, total.defect_reviews)
        ),
        "false_block_rate": (
            None if total.unverified_reviews else _ratio(total.false_blocks, total.clean_reviews)
        ),
        **_intervals(count_clusters),
        **stdev,
        "per_run": per_run,
        "clean_case_fp_rate": _ratio(total.clean_reviews_with_findings, total.clean_reviews),
        "findings_per_clean_review": _ratio(total.clean_findings, total.clean_reviews),
        "median_latency_seconds": statistics.median(latencies) if latencies else 0.0,
        "cost_known_reviews": len(costs),
        "cost_partial_reviews": len(lower_bound_costs) - len(costs),
        "known_spend_usd": math.fsum(spent) if spent else None,
        "total_cost_usd": math.fsum(costs) if cost_complete else None,
        "median_cost_usd": statistics.median(costs) if cost_complete else None,
    }


def _number_mismatch(stated: object, computed: object) -> bool:
    if isinstance(computed, bool) or isinstance(stated, bool):
        return stated != computed
    if isinstance(computed, int) and isinstance(stated, int):
        return stated != computed
    if isinstance(computed, int | float) and isinstance(stated, int | float):
        if isinstance(computed, int):
            return float(stated) != float(computed)
        return not math.isclose(stated, computed, rel_tol=0.0, abs_tol=RATIO_TOLERANCE)
    return stated != computed


def metrics_mismatch(stated: Any, computed: Any, *, path: str = "") -> str | None:
    """Return the dotted path of the first stated number that differs, else ``None``.

    Counts compare exactly and ratios within :data:`RATIO_TOLERANCE`. A missing
    stated value, ``None`` against a number, or a different list length is a
    mismatch.

    Args:
        stated: The value the summary states.
        computed: The value recomputed from the records.
        path: The dotted path of ``stated`` inside the summary.

    Returns:
        str | None: The first differing path, or ``None`` when every value agrees.
    """
    if isinstance(computed, dict):
        if not isinstance(stated, dict):
            return path or "."
        for key in computed:
            child = f"{path}.{key}" if path else str(key)
            if key not in stated:
                return child
            found = metrics_mismatch(stated[key], computed[key], path=child)
            if found is not None:
                return found
        return None
    if isinstance(computed, list | tuple):
        if not isinstance(stated, list | tuple) or len(stated) != len(computed):
            return path or "."
        for index, (left, right) in enumerate(zip(stated, computed, strict=True)):
            found = metrics_mismatch(left, right, path=f"{path}[{index}]")
            if found is not None:
                return found
        return None
    if computed is None or stated is None:
        return None if computed is stated else (path or ".")
    return (path or ".") if _number_mismatch(stated, computed) else None


__all__ = [
    "BOOTSTRAP_SAMPLES",
    "BOOTSTRAP_SEED",
    "RATIO_TOLERANCE",
    "CaseCounts",
    "CaseRecord",
    "RunRecords",
    "metrics_mismatch",
    "provider_metrics",
    "score_case",
]
