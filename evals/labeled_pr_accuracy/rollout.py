"""Offline evaluation for the automatic split-review rollout.

The paired boundary corpus holds synthetic changes whose seeded defect crosses
the enforced split cut in two parts. This module validates that corpus, plans
three repeated observations per change (single review, split without the
integration run, and the full split), and scores recorded observations without
calling a model or touching repository settings or workflows.

Synthetic fixture scores are pipeline tests only. The operator decision record
stays pending until a measured sizing row and recorded review results exist.
"""

from __future__ import annotations

import json
import math
import random
import re
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any, Final, Literal, cast

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from evals.labeled_pr_accuracy.schema import LabeledCase, validate_case_anchors
from evals.labeled_pr_accuracy.scoring import reported_rows_to_findings, score_labeled_case
from scripts import split_review

SCHEMA_VERSION: Final[int] = 1
MIN_BOUNDARY_CHANGES: Final[int] = 40
REPETITIONS_PER_CHANGE: Final[int] = 3
REQUIRED_ARMS: Final[tuple[str, ...]] = ("single", "split_no_integration", "full_split")
BOUNDARY_CATEGORIES: Final[tuple[str, ...]] = (
    "stale_caller",
    "removed_authorization",
    "incompatible_migration",
    "renamed_configuration",
)
SEVERE_SEVERITIES: Final[frozenset[str]] = frozenset({"Critical", "Major"})
SEVERE_RECALL_MARGIN: Final[float] = 0.05
BOUNDARY_RECALL_MIN: Final[float] = 0.90
MIN_PROMOTION_DAYS: Final[int] = 14
QUALITY_SOURCE_SYNTHETIC: Final[str] = "synthetic_fixture"
QUALITY_SOURCE_RECORDED: Final[str] = "recorded_live"
QUALITY_KIND: Final[str] = "mergecraft-split-rollout-quality"
RECORD_KIND: Final[str] = "mergecraft-split-rollout-record"
_ROLLOUT_RECORD_NAME: Final[str] = "rollout_record.json"
_SHA: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{40}$")
_IMAGE_DIGEST: Final[re.Pattern[str]] = re.compile(r"^sha256:[0-9a-f]{64}$")
_BINDING_FIELDS: Final[tuple[str, ...]] = split_review.BINDING_FIELDS
_Outcome = Literal["completed", "incomplete"]
_Arm = Literal["single", "split_no_integration", "full_split"]


class RolloutValidationError(ValueError):
    """The paired boundary corpus, observations or record are not usable."""


class EnforcedCut(BaseModel):
    """The split cut a boundary case must cross."""

    model_config = ConfigDict(extra="forbid")

    parts: int = Field(default=2, ge=2, le=20)
    seed_part: int = Field(ge=1)
    neighbor_path: str
    neighbor_part: int = Field(ge=1)

    @field_validator("neighbor_path")
    @classmethod
    def _neighbor_path(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized or ".." in Path(normalized).parts:
            raise ValueError("neighbor_path must be a repository-relative path")
        return normalized


class BoundaryCase(LabeledCase):
    """One synthetic paired boundary change with its seeded metadata."""

    category: str
    seeded_interaction: str
    enforced_cut: EnforcedCut

    @field_validator("category")
    @classmethod
    def _known_category(cls, value: str) -> str:
        if value not in BOUNDARY_CATEGORIES:
            msg = f"category must be one of {BOUNDARY_CATEGORIES!r}, got {value!r}"
            raise ValueError(msg)
        return value

    @field_validator("seeded_interaction")
    @classmethod
    def _interaction(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("seeded_interaction must be non-empty")
        return value.strip()

    @model_validator(mode="after")
    def _boundary_metadata(self) -> BoundaryCase:
        if self.clean:
            raise ValueError("boundary case must seed a defect, not a clean change")
        if not self.expected_findings:
            raise ValueError("boundary case must declare its seeded finding")
        if any(finding.severity not in SEVERE_SEVERITIES for finding in self.expected_findings):
            raise ValueError("boundary seeded findings must be severe (Critical or Major)")
        return self


class BoundaryCorpus(BaseModel):
    """Versioned synthetic paired boundary corpus."""

    model_config = ConfigDict(extra="forbid")

    version: int
    default_line_slack: int = Field(default=3, ge=0)
    cases: list[BoundaryCase]

    @field_validator("version")
    @classmethod
    def _version(cls, value: int) -> int:
        if value != SCHEMA_VERSION:
            msg = f"unsupported boundary corpus version {value}; expected {SCHEMA_VERSION}"
            raise ValueError(msg)
        return value

    @model_validator(mode="after")
    def _unique_ids(self) -> BoundaryCorpus:
        seen: set[str] = set()
        for case in self.cases:
            if case.id in seen:
                msg = f"duplicate boundary case id {case.id!r}"
                raise ValueError(msg)
            seen.add(case.id)
        return self


def boundary_corpus_path() -> Path:
    return Path(__file__).resolve().parent / "cases" / "rollout_boundary_cases.yaml"


def load_boundary_corpus(path: Path | None = None) -> BoundaryCorpus:
    target = path or boundary_corpus_path()
    raw: Any = yaml.safe_load(target.read_text(encoding="utf-8"))
    return BoundaryCorpus.model_validate(raw)


def rollout_record_path() -> Path:
    return Path(__file__).resolve().parent / _ROLLOUT_RECORD_NAME


def _case_part_owners(case: BoundaryCase) -> dict[str, set[int]]:
    try:
        planned = split_review.plan_parts(case.diff, case.enforced_cut.parts)
    except split_review.SplitReviewError as err:
        msg = f"{case.id}: cannot cut the diff for validation: {err}"
        raise RolloutValidationError(msg) from err
    owners: dict[str, set[int]] = {}
    for part in planned:
        number = int(part["part"])
        for path, _start, _end in part["rows"]:
            owners.setdefault(str(path), set()).add(number)
    return owners


def validate_boundary_case(case: BoundaryCase) -> None:
    """Reject a case whose seeded defect does not cross the enforced cut."""
    try:
        validate_case_anchors(case)
    except ValueError as err:
        msg = f"{case.id}: {err}"
        raise RolloutValidationError(msg) from err
    owners = _case_part_owners(case)
    cut = case.enforced_cut
    seed_path = case.expected_findings[0].path
    if seed_path == cut.neighbor_path:
        msg = f"{case.id}: seeded defect does not cross the enforced cut (same file)"
        raise RolloutValidationError(msg)
    seed_problems = [
        finding.id
        for finding in case.expected_findings
        if owners.get(finding.path) != {cut.seed_part}
    ]
    if seed_problems:
        msg = (
            f"{case.id}: seeded findings {seed_problems} are not wholly owned by "
            f"part {cut.seed_part} of the enforced cut"
        )
        raise RolloutValidationError(msg)
    if owners.get(cut.neighbor_path) != {cut.neighbor_part}:
        msg = (
            f"{case.id}: neighbor {cut.neighbor_path!r} is not owned by part "
            f"{cut.neighbor_part} of the enforced cut"
        )
        raise RolloutValidationError(msg)
    if cut.seed_part == cut.neighbor_part:
        msg = f"{case.id}: seeded defect stays inside one part of the enforced cut"
        raise RolloutValidationError(msg)


def validate_boundary_corpus(corpus: BoundaryCorpus) -> None:
    """Validate the corpus size, distinct changes, categories and enforced cuts."""
    cases = corpus.cases
    if len(cases) < MIN_BOUNDARY_CHANGES:
        msg = (
            f"paired boundary corpus needs at least {MIN_BOUNDARY_CHANGES} distinct "
            f"changes, got {len(cases)}"
        )
        raise RolloutValidationError(msg)
    ids = [case.id for case in cases]
    if len(set(ids)) != len(ids):
        raise RolloutValidationError("paired boundary corpus repeats a change id")
    diffs = [case.diff for case in cases]
    if len(set(diffs)) != len(diffs):
        raise RolloutValidationError("paired boundary corpus repeats a change diff")
    seed_paths = [case.expected_findings[0].path for case in cases if case.expected_findings]
    if len(set(seed_paths)) != len(seed_paths):
        raise RolloutValidationError("paired boundary corpus repeats a seeded location")
    missing_categories = sorted(set(BOUNDARY_CATEGORIES) - {case.category for case in cases})
    if missing_categories:
        msg = f"paired boundary corpus is missing categories: {missing_categories}"
        raise RolloutValidationError(msg)
    for case in cases:
        validate_boundary_case(case)


def plan_pairs(corpus: BoundaryCorpus) -> list[dict[str, Any]]:
    """Return the planned change/repetition pair slots for all three arms."""
    validate_boundary_corpus(corpus)
    pairs: list[dict[str, Any]] = []
    for case in corpus.cases:
        for repetition in range(1, REPETITIONS_PER_CHANGE + 1):
            pairs.append(
                {
                    "pair_id": f"{case.id}:rep{repetition}",
                    "change_id": case.id,
                    "repetition": repetition,
                    "arms": list(REQUIRED_ARMS),
                    "eligibility": "planned",
                }
            )
    return pairs


def _normalize_binding(value: Any, *, where: str) -> dict[str, str]:
    if not isinstance(value, Mapping):
        msg = f"{where} binding must be a mapping"
        raise RolloutValidationError(msg)
    try:
        normalized = split_review.normalize_binding(value)
    except split_review.SplitReviewError as err:
        msg = f"{where} binding is invalid: {err}"
        raise RolloutValidationError(msg) from err
    if not _IMAGE_DIGEST.fullmatch(normalized["action_image"]):
        msg = f"{where} binding action_image must be a sha256 digest"
        raise RolloutValidationError(msg)
    return normalized


def _require_bool(row: Mapping[str, Any], key: str, where: str) -> bool:
    value = row.get(key)
    if not isinstance(value, bool):
        msg = f"{where}.{key} must be a boolean"
        raise RolloutValidationError(msg)
    return value


def _validate_observations(
    corpus: BoundaryCorpus,
    observations: list[Mapping[str, Any]],
    *,
    head_sha: str,
    binding: dict[str, str],
) -> dict[tuple[str, str, int], dict[str, Any]]:
    if not _SHA.fullmatch(head_sha):
        raise RolloutValidationError("evaluation head must be a full 40-hex commit SHA")
    case_by_id = {case.id: case for case in corpus.cases}
    expected_keys = {
        (case.id, arm, repetition)
        for case in corpus.cases
        for arm in REQUIRED_ARMS
        for repetition in range(1, REPETITIONS_PER_CHANGE + 1)
    }
    seen: dict[tuple[str, str, int], dict[str, Any]] = {}
    for index, raw in enumerate(observations):
        where = f"observation[{index}]"
        if not isinstance(raw, Mapping):
            msg = f"{where} must be a mapping"
            raise RolloutValidationError(msg)
        change_id = raw.get("change_id")
        if not isinstance(change_id, str) or change_id not in case_by_id:
            msg = f"{where} names unknown change {change_id!r}"
            raise RolloutValidationError(msg)
        arm = raw.get("arm")
        if arm not in REQUIRED_ARMS:
            msg = f"{where} has unknown arm {arm!r}"
            raise RolloutValidationError(msg)
        repetition = raw.get("repetition")
        if isinstance(repetition, bool) or not isinstance(repetition, int):
            msg = f"{where} repetition must be an integer"
            raise RolloutValidationError(msg)
        if repetition < 1 or repetition > REPETITIONS_PER_CHANGE:
            msg = f"{where} repetition {repetition} is outside 1..{REPETITIONS_PER_CHANGE}"
            raise RolloutValidationError(msg)
        key = (change_id, str(arm), repetition)
        if key in seen:
            msg = f"duplicate observation for change {change_id!r} arm {arm!r} rep {repetition}"
            raise RolloutValidationError(msg)
        obs_head = raw.get("head_sha")
        if obs_head != head_sha:
            msg = f"{where} head {obs_head!r} does not match the evaluated head {head_sha!r}"
            raise RolloutValidationError(msg)
        obs_binding = _normalize_binding(raw.get("binding"), where=where)
        if obs_binding != binding:
            msg = f"{where} binding does not match the evaluated reviewer binding"
            raise RolloutValidationError(msg)
        outcome = raw.get("outcome")
        if outcome not in {"completed", "incomplete"}:
            msg = f"{where} outcome must be completed or incomplete"
            raise RolloutValidationError(msg)
        approved = _require_bool(raw, "approved", where)
        evidence_complete = _require_bool(raw, "required_evidence_complete", where)
        reason: str | None = None
        findings: list[dict[str, object]] = []
        if outcome == "incomplete":
            if arm != "single":
                msg = (
                    f"{where} is an incomplete {arm} observation; only a documented "
                    "single-review noncompletion is preserved"
                )
                raise RolloutValidationError(msg)
            raw_reason = raw.get("incomplete_reason")
            if not isinstance(raw_reason, str) or not raw_reason.strip():
                msg = (
                    f"{where} is an incomplete single review without a documented incomplete_reason"
                )
                raise RolloutValidationError(msg)
            reason = raw_reason.strip()
        else:
            raw_findings = raw.get("findings")
            if not isinstance(raw_findings, list):
                msg = f"{where} findings must be a list"
                raise RolloutValidationError(msg)
            for finding_index, finding in enumerate(raw_findings):
                if not isinstance(finding, Mapping):
                    msg = f"{where} findings[{finding_index}] must be a mapping"
                    raise RolloutValidationError(msg)
                findings.append(dict(finding))
        seen[key] = {
            "change_id": change_id,
            "arm": str(arm),
            "repetition": repetition,
            "outcome": outcome,
            "incomplete_reason": reason,
            "findings": findings,
            "approved": approved,
            "required_evidence_complete": evidence_complete,
        }
    missing = sorted(expected_keys - set(seen))
    if missing:
        shown = ", ".join(f"{change}/{arm}/rep{rep}" for change, arm, rep in missing[:5])
        msg = f"missing {len(missing)} observation slot(s) for arm or repetition: {shown}"
        raise RolloutValidationError(msg)
    return seen


def _score_observation(
    case: BoundaryCase,
    observation: Mapping[str, Any],
    *,
    slack: int,
) -> dict[str, int]:
    findings = reported_rows_to_findings([dict(row) for row in observation["findings"]])
    report = score_labeled_case(case, findings, slack=slack)
    matched = {match.issue_id for match in report.matches}
    severe_ids = {
        finding.id for finding in case.expected_findings if finding.severity in SEVERE_SEVERITIES
    }
    all_ids = {finding.id for finding in case.expected_findings}
    return {
        "severe_found": len(matched & severe_ids),
        "severe_total": len(severe_ids),
        "all_found": len(matched & all_ids),
        "all_total": len(all_ids),
        "false_positives": len(report.unmatched_finding_indexes),
    }


def _recall(found: int, total: int) -> float | None:
    if total <= 0:
        return None
    return found / total


def evaluate_quality(
    corpus: BoundaryCorpus,
    observations: list[Mapping[str, Any]],
    *,
    head_sha: str,
    binding: Mapping[str, str],
    slack: int | None = None,
    bootstrap_resamples: int = 2000,
    seed: int = 0,
    source: str = QUALITY_SOURCE_SYNTHETIC,
    measured_at: str | None = None,
) -> dict[str, Any]:
    """Validate and score repeated observations of the paired boundary corpus."""
    if isinstance(bootstrap_resamples, bool) or bootstrap_resamples < 1:
        raise RolloutValidationError("bootstrap_resamples must be a positive integer")
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise RolloutValidationError("bootstrap seed must be an integer")
    if source not in {QUALITY_SOURCE_SYNTHETIC, QUALITY_SOURCE_RECORDED}:
        msg = f"unknown quality source {source!r}"
        raise RolloutValidationError(msg)
    validate_boundary_corpus(corpus)
    normalized_binding = _normalize_binding(binding, where="expected")
    rows = _validate_observations(
        corpus,
        observations,
        head_sha=head_sha,
        binding=normalized_binding,
    )
    line_slack = corpus.default_line_slack if slack is None else slack
    case_by_id = {case.id: case for case in corpus.cases}
    scored: dict[tuple[str, str, int], dict[str, int] | None] = {}
    for key, row in rows.items():
        if row["outcome"] == "incomplete":
            scored[key] = None
        else:
            scored[key] = _score_observation(
                case_by_id[row["change_id"]],
                row,
                slack=line_slack,
            )

    pairing: list[dict[str, Any]] = []
    for case in corpus.cases:
        for repetition in range(1, REPETITIONS_PER_CHANGE + 1):
            pair_id = f"{case.id}:rep{repetition}"
            single = rows[(case.id, "single", repetition)]
            full = rows[(case.id, "full_split", repetition)]
            single_score = scored[(case.id, "single", repetition)]
            full_score = scored[(case.id, "full_split", repetition)]
            eligible = single["outcome"] == "completed"
            pairing.append(
                {
                    "pair_id": pair_id,
                    "change_id": case.id,
                    "repetition": repetition,
                    "eligibility": ("paired" if eligible else "unpaired_single_incomplete"),
                    "single_outcome": single["outcome"],
                    "single_incomplete_reason": single["incomplete_reason"],
                    "single_severe_found": (
                        None if single_score is None else single_score["severe_found"]
                    ),
                    "full_split_severe_found": (
                        None if full_score is None else full_score["severe_found"]
                    ),
                    "single_all_found": (
                        None if single_score is None else single_score["all_found"]
                    ),
                    "full_split_all_found": (
                        None if full_score is None else full_score["all_found"]
                    ),
                    "full_split_outcome": full["outcome"],
                }
            )

    paired_changes: set[str] = set()
    paired_observations = 0
    single_found = single_total = full_found = full_total = 0
    for case in corpus.cases:
        for repetition in range(1, REPETITIONS_PER_CHANGE + 1):
            single_row = rows[(case.id, "single", repetition)]
            if single_row["outcome"] != "completed":
                continue
            paired_changes.add(case.id)
            paired_observations += 1
            single_score = scored[(case.id, "single", repetition)]
            full_score = scored[(case.id, "full_split", repetition)]
            assert single_score is not None
            assert full_score is not None
            single_found += single_score["severe_found"]
            single_total += single_score["severe_total"]
            full_found += full_score["severe_found"]
            full_total += full_score["severe_total"]
    single_recall = _recall(single_found, single_total)
    full_recall = _recall(full_found, full_total)
    difference = (
        None if single_recall is None or full_recall is None else full_recall - single_recall
    )

    single_rows = [row for row in rows.values() if row["arm"] == "single"]
    single_incomplete = [row for row in single_rows if row["outcome"] == "incomplete"]
    attrition_reasons = [
        {
            "pair_id": f"{row['change_id']}:rep{row['repetition']}",
            "reason": str(row["incomplete_reason"]),
        }
        for row in sorted(
            single_incomplete,
            key=lambda item: (item["change_id"], item["repetition"]),
        )
    ]
    single_total_attempts = len(corpus.cases) * REPETITIONS_PER_CHANGE

    def score_of(change_id: str, arm: str, repetition: int) -> dict[str, int]:
        return cast("dict[str, int]", scored[(change_id, arm, repetition)])

    full_completed = [
        row for row in rows.values() if row["arm"] == "full_split" and row["outcome"] == "completed"
    ]
    boundary_found = sum(
        score_of(row["change_id"], "full_split", row["repetition"])["all_found"]
        for row in full_completed
    )
    boundary_total = sum(
        score_of(row["change_id"], "full_split", row["repetition"])["all_total"]
        for row in full_completed
    )

    per_arm: dict[str, dict[str, Any]] = {}
    for arm_value in REQUIRED_ARMS:
        arm = str(arm_value)
        arm_observations = [row for row in rows.values() if row["arm"] == arm]
        arm_completed = [row for row in arm_observations if row["outcome"] == "completed"]
        false_positives = sum(
            score_of(row["change_id"], arm, row["repetition"])["false_positives"]
            for row in arm_completed
        )
        severe_found_arm = sum(
            score_of(row["change_id"], arm, row["repetition"])["severe_found"]
            for row in arm_completed
        )
        severe_total_arm = sum(
            score_of(row["change_id"], arm, row["repetition"])["severe_total"]
            for row in arm_completed
        )
        incomplete_approvals = sum(
            1
            for row in arm_observations
            if row["approved"] and not row["required_evidence_complete"]
        )
        per_arm[arm] = {
            "observations": len(arm_observations),
            "completed": len(arm_completed),
            "incomplete": len(arm_observations) - len(arm_completed),
            "approved": sum(1 for row in arm_observations if row["approved"]),
            "false_positives": false_positives,
            "false_positives_per_change": false_positives / len(corpus.cases),
            "incomplete_approvals": incomplete_approvals,
            "severe_found": severe_found_arm,
            "severe_denominator": severe_total_arm,
            "severe_recall": _recall(severe_found_arm, severe_total_arm),
        }

    incomplete_approvals_total = sum(int(arm["incomplete_approvals"]) for arm in per_arm.values())

    cluster_rows: list[tuple[int, int, int, int, int, int]] = []
    for case in corpus.cases:
        single_f = single_t = full_f = full_t = boundary_f = boundary_t = 0
        for repetition in range(1, REPETITIONS_PER_CHANGE + 1):
            single_row = rows[(case.id, "single", repetition)]
            full_score = score_of(case.id, "full_split", repetition)
            boundary_f += full_score["all_found"]
            boundary_t += full_score["all_total"]
            if single_row["outcome"] != "completed":
                continue
            single_score = score_of(case.id, "single", repetition)
            single_f += single_score["severe_found"]
            single_t += single_score["severe_total"]
            full_f += full_score["severe_found"]
            full_t += full_score["severe_total"]
        cluster_rows.append((single_f, single_t, full_f, full_t, boundary_f, boundary_t))

    rng = random.Random(seed)
    cluster_count = len(cluster_rows)
    difference_samples: list[float] = []
    boundary_samples: list[float] = []
    for _ in range(bootstrap_resamples):
        s_found = s_total = f_found = f_total = b_found = b_total = 0
        for _draw in range(cluster_count):
            row = cluster_rows[rng.randrange(cluster_count)]
            s_found += row[0]
            s_total += row[1]
            f_found += row[2]
            f_total += row[3]
            b_found += row[4]
            b_total += row[5]
        if s_total > 0 and f_total > 0:
            difference_samples.append(f_found / f_total - s_found / s_total)
        if b_total > 0:
            boundary_samples.append(b_found / b_total)
    difference_ci = _percentile_interval(difference_samples)
    boundary_ci = _percentile_interval(boundary_samples)

    paired_margin_met = (
        difference_ci is not None and difference_ci[0] >= -SEVERE_RECALL_MARGIN - 1e-12
    )
    boundary_value = _recall(boundary_found, boundary_total)
    boundary_recall_met = (
        boundary_value is not None and boundary_value >= BOUNDARY_RECALL_MIN - 1e-12
    )
    zero_incomplete_approvals_met = incomplete_approvals_total == 0
    reasons: list[str] = []
    if not paired_margin_met:
        if difference_ci is None:
            reasons.append("paired severe recall interval is unavailable")
        else:
            reasons.append(
                "paired severe recall 95% interval lower bound "
                f"{difference_ci[0]:.4f} is below -{SEVERE_RECALL_MARGIN:.2f}"
            )
    if not boundary_recall_met:
        shown = "unavailable" if boundary_value is None else f"{boundary_value:.4f}"
        reasons.append(f"boundary recall {shown} is below {BOUNDARY_RECALL_MIN:.2f}")
    if not zero_incomplete_approvals_met:
        reasons.append(
            f"{incomplete_approvals_total} incomplete approval(s) were recorded across arms"
        )
    passed = paired_margin_met and boundary_recall_met and zero_incomplete_approvals_met
    synthetic = source == QUALITY_SOURCE_SYNTHETIC
    return {
        "schemaVersion": SCHEMA_VERSION,
        "kind": QUALITY_KIND,
        "source": source,
        "synthetic": synthetic,
        "pipeline_test_only": synthetic,
        "measured_at": measured_at,
        "head_sha": head_sha,
        "binding": normalized_binding,
        "changes": len(corpus.cases),
        "planned_observations": single_total_attempts * len(REQUIRED_ARMS),
        "paired": {
            "changes": len(paired_changes),
            "observations": paired_observations,
            "clusters": len(corpus.cases),
            "cluster_unit": "change_id",
            "single_severe_recall": single_recall,
            "full_split_severe_recall": full_recall,
            "severe_recall_difference": difference,
            "severe_recall_difference_ci95": difference_ci,
            "severe_denominator": full_total,
        },
        "single_attrition": {
            "incomplete": len(single_incomplete),
            "total": single_total_attempts,
            "rate": len(single_incomplete) / single_total_attempts,
            "reasons": attrition_reasons,
        },
        "boundary_recall": {
            "value": boundary_value,
            "found": boundary_found,
            "denominator": boundary_total,
            "ci95": boundary_ci,
            "clusters": cluster_count,
            "cluster_unit": "change_id",
        },
        "per_arm": per_arm,
        "incomplete_approvals_total": incomplete_approvals_total,
        "criteria": {
            "paired_margin_met": paired_margin_met,
            "boundary_recall_met": boundary_recall_met,
            "zero_incomplete_approvals_met": zero_incomplete_approvals_met,
            "pass": passed,
        },
        "status": "pass" if passed else "hold",
        "reasons": [] if passed else reasons,
        "pairing": pairing,
    }


def _percentile_interval(samples: list[float]) -> list[float] | None:
    if not samples:
        return None
    ordered = sorted(samples)
    return [_percentile(ordered, 0.025), _percentile(ordered, 0.975)]


def _percentile(ordered: list[float], quantile: float) -> float:
    position = (len(ordered) - 1) * quantile
    low = math.floor(position)
    high = math.ceil(position)
    if low == high:
        return ordered[low]
    fraction = position - low
    return ordered[low] * (1 - fraction) + ordered[high] * fraction


def _iso_date(value: Any, *, field: str) -> str:
    if not isinstance(value, str) or len(value) != 10:
        msg = f"{field} must be an ISO YYYY-MM-DD date"
        raise RolloutValidationError(msg)
    try:
        parsed = date.fromisoformat(value)
    except ValueError as err:
        msg = f"{field} must be an ISO YYYY-MM-DD date"
        raise RolloutValidationError(msg) from err
    if parsed.isoformat() != value:
        msg = f"{field} must be an ISO YYYY-MM-DD date"
        raise RolloutValidationError(msg)
    return value


def _quality_verdict(
    quality: Mapping[str, Any] | None,
    *,
    binding: dict[str, str],
) -> dict[str, Any]:
    if quality is None:
        return {
            "present": False,
            "source": None,
            "synthetic": None,
            "criteria_passed": False,
            "criteria": None,
            "measured_at": None,
            "reason": "quality measurements are missing; no recorded review results exist",
            "pending": True,
            "hold": False,
        }
    if not isinstance(quality, Mapping):
        msg = "quality measurements must be a mapping"
        raise RolloutValidationError(msg)
    source = quality.get("source")
    synthetic = bool(
        quality.get("synthetic") is True
        or quality.get("pipeline_test_only") is True
        or source != QUALITY_SOURCE_RECORDED
    )
    criteria_raw = quality.get("criteria")
    criteria = (
        dict(cast("Mapping[str, Any]", criteria_raw)) if isinstance(criteria_raw, Mapping) else None
    )
    criteria_passed = bool(criteria is not None and criteria.get("pass") is True)
    measured_at = quality.get("measured_at")
    quality_binding = quality.get("binding")
    binding_matches = isinstance(quality_binding, Mapping) and dict(quality_binding) == binding
    if synthetic:
        return {
            "present": True,
            "source": source,
            "synthetic": True,
            "criteria_passed": criteria_passed,
            "criteria": criteria,
            "measured_at": measured_at,
            "reason": (
                "quality measurements are synthetic pipeline-test fixtures, not "
                "recorded review results"
            ),
            "pending": True,
            "hold": False,
        }
    if not binding_matches:
        return {
            "present": True,
            "source": source,
            "synthetic": False,
            "criteria_passed": criteria_passed,
            "criteria": criteria,
            "measured_at": measured_at,
            "reason": "quality measurements were recorded for another reviewer binding",
            "pending": True,
            "hold": False,
        }
    if not criteria_passed:
        quality_reasons = quality.get("reasons")
        text = (
            "; ".join(str(item) for item in quality_reasons)
            if isinstance(quality_reasons, list) and quality_reasons
            else "quality criteria failed"
        )
        return {
            "present": True,
            "source": source,
            "synthetic": False,
            "criteria_passed": False,
            "criteria": criteria,
            "measured_at": measured_at,
            "reason": f"recorded review results failed the quality criteria: {text}",
            "pending": False,
            "hold": True,
        }
    return {
        "present": True,
        "source": source,
        "synthetic": False,
        "criteria_passed": True,
        "criteria": criteria,
        "measured_at": measured_at,
        "reason": None,
        "pending": False,
        "hold": False,
    }


def _sizing_verdict(
    sizing_table: Mapping[str, Any] | None,
    *,
    binding: dict[str, str],
) -> dict[str, Any]:
    if sizing_table is None:
        return {
            "resolved": False,
            "row": None,
            "date": None,
            "reason": "sizing table is missing; no measured sizing row exists for the binding",
            "pending": True,
        }
    try:
        table = split_review.validate_sizing_table(dict(sizing_table))
    except ValueError as err:
        return {
            "resolved": False,
            "row": None,
            "date": None,
            "reason": f"sizing table is invalid: {err}; no measured sizing row exists",
            "pending": True,
        }
    for raw_row in table["rows"]:
        row = dict(cast("Mapping[str, Any]", raw_row))
        if all(row.get(field) == binding[field] for field in _BINDING_FIELDS):
            return {
                "resolved": True,
                "row": row,
                "date": str(row["date"]),
                "reason": None,
                "pending": False,
            }
    other_fields_match = any(
        all(
            row.get(field) == binding[field] for field in _BINDING_FIELDS if field != "action_image"
        )
        for row in table["rows"]
        if isinstance(row, Mapping)
    )
    if other_fields_match:
        reason = (
            "no measured sizing row matches the exact reviewer binding "
            f"(action image {binding['action_image']} differs from the recorded row)"
        )
    else:
        reason = (
            "no measured sizing row matches the exact reviewer binding "
            f"(model {binding['model']}, action image {binding['action_image']})"
        )
    return {
        "resolved": False,
        "row": None,
        "date": None,
        "reason": reason,
        "pending": True,
    }


def _artifact_paths(values: Sequence[str]) -> list[str]:
    paths: list[str] = []
    for value in values:
        if not isinstance(value, str) or not value.strip():
            msg = "source artifacts must be non-empty strings"
            raise RolloutValidationError(msg)
        text = value.strip()
        if text.startswith("/") or "\\" in text or ".." in Path(text).parts:
            msg = f"source artifact must be a relative reference, got {value!r}"
            raise RolloutValidationError(msg)
        paths.append(text)
    return paths


def evaluate_readiness(
    *,
    binding: Mapping[str, str],
    sizing_table: Mapping[str, Any] | None,
    quality: Mapping[str, Any] | None,
    record_date: str,
    quality_measured_at: str | None = None,
    promotion_started: str | None = None,
    disputed_approvals: int = 0,
    source_artifacts: Sequence[str] = (),
) -> dict[str, Any]:
    """Build the operator rollout decision record from measured inputs."""
    normalized_binding = _normalize_binding(binding, where="record")
    record_day = date.fromisoformat(_iso_date(record_date, field="record_date"))
    if isinstance(disputed_approvals, bool) or not isinstance(disputed_approvals, int):
        raise RolloutValidationError("disputed_approvals must be an integer")
    if disputed_approvals < 0:
        raise RolloutValidationError("disputed_approvals cannot be negative")
    artifacts = _artifact_paths(source_artifacts)
    sizing = _sizing_verdict(sizing_table, binding=normalized_binding)
    quality_verdict = _quality_verdict(quality, binding=normalized_binding)

    measured_at = (
        quality_measured_at
        if quality_measured_at is not None
        else cast("str | None", quality_verdict["measured_at"])
    )
    measured_day: date | None = None
    measured_reason: str | None = None
    if measured_at is not None:
        measured_day = date.fromisoformat(_iso_date(measured_at, field="quality_measured_at"))
    elif quality_verdict["present"] and not quality_verdict["synthetic"]:
        measured_reason = "quality measurement date is missing"

    pending_reasons: list[str] = []
    hold_reasons: list[str] = []
    if sizing["pending"]:
        pending_reasons.append(str(sizing["reason"]))
    if quality_verdict["pending"]:
        pending_reasons.append(str(quality_verdict["reason"]))
    elif quality_verdict["hold"]:
        hold_reasons.append(str(quality_verdict["reason"]))
    if measured_reason is not None:
        pending_reasons.append(measured_reason)
    if measured_day is not None and measured_day > record_day:
        pending_reasons.append(
            f"quality measurement date {measured_at} is in the future relative to {record_date}"
        )
    if quality_verdict["present"] and not artifacts:
        pending_reasons.append("quality source artifacts are missing")

    sizing_day: date | None = None
    if sizing["date"] is not None:
        sizing_day = date.fromisoformat(_iso_date(sizing["date"], field="sizing row date"))
        if sizing_day > record_day:
            pending_reasons.append(
                f"sizing row date {sizing['date']} is in the future relative to {record_date}"
            )

    promotion_eligible = (
        bool(sizing["resolved"])
        and bool(quality_verdict["present"])
        and not bool(quality_verdict["synthetic"])
        and bool(quality_verdict["criteria_passed"])
        and not bool(quality_verdict["pending"])
        and not bool(quality_verdict["hold"])
        and measured_reason is None
        and measured_day is not None
        and measured_day <= record_day
        and (sizing_day is None or sizing_day <= record_day)
        and bool(artifacts)
    )
    promotion_reasons: list[str] = []
    if not promotion_eligible:
        promotion_reasons.extend(
            pending_reasons or hold_reasons or ["promotion evidence is incomplete"]
        )

    observed_days: int | None = None
    pr_reasons: list[str] = []
    if not promotion_eligible:
        pr_reasons.extend(promotion_reasons)
    elif promotion_started is None:
        pr_reasons.append(
            "promotion_started date is missing; ordinary test PRs need two weeks "
            "of promotions first"
        )
    else:
        start_day = date.fromisoformat(_iso_date(promotion_started, field="promotion_started"))
        if start_day > record_day:
            pr_reasons.append(
                f"promotion_started {promotion_started} is in the future relative to {record_date}"
            )
        else:
            observed_days = (record_day - start_day).days
            earliest_candidates = [day for day in (measured_day, sizing_day) if day is not None]
            earliest = max(earliest_candidates) if earliest_candidates else record_day
            if start_day < earliest:
                pr_reasons.append(
                    f"promotion_started {promotion_started} is before promotion "
                    f"eligibility date {earliest.isoformat()}; pre-promotion window "
                    "is not counted"
                )
            elif observed_days < MIN_PROMOTION_DAYS:
                pr_reasons.append(
                    f"promotion window has {observed_days} of {MIN_PROMOTION_DAYS} required days"
                )
    if disputed_approvals > 0:
        disputed_reason = (
            f"{disputed_approvals} disputed approval(s) were recorded during the promotion window"
        )
        pr_reasons.append(disputed_reason)
        hold_reasons.append(disputed_reason)
    pr_eligible = promotion_eligible and not pr_reasons

    if pending_reasons:
        status = "pending"
    elif not promotion_eligible or hold_reasons:
        status = "hold"
    else:
        status = "pass"

    reasons = list(dict.fromkeys([*pending_reasons, *hold_reasons, *pr_reasons]))
    if status == "pending" and not reasons:
        reasons.append("rollout record is pending missing evidence")
    return {
        "schemaVersion": SCHEMA_VERSION,
        "kind": RECORD_KIND,
        "status": status,
        "promotion_eligible": promotion_eligible,
        "ordinary_test_prs_require_operator_consent": True,
        "binding": normalized_binding,
        "sizing": {
            "resolved": bool(sizing["resolved"]),
            "row": sizing["row"],
            "reason": sizing["reason"],
        },
        "quality": {
            "present": bool(quality_verdict["present"]),
            "source": quality_verdict["source"],
            "synthetic": quality_verdict["synthetic"],
            "criteria_passed": bool(quality_verdict["criteria_passed"]),
            "criteria": quality_verdict["criteria"],
            "reason": quality_verdict["reason"],
        },
        "dates": {
            "record_date": record_date,
            "quality_measured_at": measured_at,
            "promotion_started": promotion_started,
            "observation_days": observed_days,
            "disputed_approvals": disputed_approvals,
        },
        "source_artifacts": artifacts,
        "stages": {
            "promotions": {
                "eligible": promotion_eligible,
                "requires_operator_consent": True,
                "reasons": promotion_reasons,
            },
            "pull_requests": {
                "eligible": pr_eligible,
                "requires_operator_consent": True,
                "observed_days": observed_days,
                "required_days": MIN_PROMOTION_DAYS,
                "promotion_started": promotion_started,
                "disputed_approvals": disputed_approvals,
                "reasons": pr_reasons,
            },
        },
        "reasons": reasons,
        "rollback": {"setting": "review.splitReview.mode", "value": "manual"},
    }


def load_rollout_record(path: Path | None = None) -> dict[str, Any]:
    """Load the committed operator rollout decision record."""
    target = path or rollout_record_path()
    raw: Any = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        msg = f"rollout record at {target} must be a JSON object"
        raise RolloutValidationError(msg)
    return cast("dict[str, Any]", raw)
