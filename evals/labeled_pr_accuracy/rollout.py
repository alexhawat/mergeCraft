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

import re
from collections.abc import Mapping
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
    del bootstrap_resamples, seed  # interval estimates are added by the decision record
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
            "severe_denominator": full_total,
        },
        "single_attrition": {
            "incomplete": len(single_incomplete),
            "total": single_total_attempts,
            "rate": len(single_incomplete) / single_total_attempts,
            "reasons": attrition_reasons,
        },
        "boundary_recall": {
            "value": _recall(boundary_found, boundary_total),
            "found": boundary_found,
            "denominator": boundary_total,
        },
        "per_arm": per_arm,
        "incomplete_approvals_total": incomplete_approvals_total,
        "pairing": pairing,
    }
