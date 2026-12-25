"""Offline repeated-observation scoring for the split-review paired boundary suite."""

from __future__ import annotations

import math
import random
import re
from collections.abc import Mapping
from typing import Any, cast

from evals.labeled_pr_accuracy.rollout_corpus import (
    _SHA,
    BOUNDARY_RECALL_MIN,
    QUALITY_KIND,
    QUALITY_SOURCE_RECORDED,
    QUALITY_SOURCE_SYNTHETIC,
    REPETITIONS_PER_CHANGE,
    REQUIRED_ARMS,
    SCHEMA_VERSION,
    SEVERE_RECALL_MARGIN,
    BoundaryCase,
    BoundaryCorpus,
    RolloutValidationError,
    _normalize_binding,
    _require_bool,
    boundary_postimages,
    validate_boundary_corpus,
)
from evals.labeled_pr_accuracy.scoring import reported_rows_to_findings
from mergecraft.evals.scoring import ReportedFinding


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
            "head_sha": obs_head,
            "binding": obs_binding,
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


def _diagnoses_seed(
    case: BoundaryCase, finding: ReportedFinding, files: dict[str, str], slack: int
) -> bool:
    seed = case.expected_findings[0]
    if finding.path == seed.path:
        start, end = seed.start_line, seed.end_line
    elif finding.path == (case.unchanged_reader or case.enforced_cut.neighbor_path):
        start = end = case.consumer_line
    else:
        return False
    if finding.end_line > len(files[finding.path].splitlines()):
        return False
    if finding.start_line > end + slack or finding.end_line < start - slack:
        return False
    # Require the contract and its affected use in the same finding. An identifier
    # in a code excerpt or in a different finding cannot fill a missing concept.
    prose = re.sub(r"(?ms)^[ ]{0,3}(`{3,}|~{3,}).*?(?:^ *\1.*?$|\Z)", "", finding.message)
    prose = re.sub(r"(?m)^(?: *> |    |\t).*", "", prose)
    # Match literal phrases within a line. Keep punctuation and sentence boundaries
    # intact, but allow a Markdown code span around a word such as `region`.
    prose = prose.casefold()
    words = set(re.findall(r"[a-z0-9_]+", prose))
    for group in case.diagnosis_terms:
        if words.intersection(group):
            continue
        phrases = (term for term in group if " " in term)
        if not any(
            re.search(
                r"(?<![a-z0-9_])" + r"`?[ \t]+`?".join(term.split()) + r"(?![a-z0-9_])", prose
            )
            for term in phrases
        ):
            return False
    return True


def _score_observation(
    case: BoundaryCase,
    observation: Mapping[str, Any],
    *,
    slack: int,
) -> dict[str, int]:
    rows = observation["findings"]
    findings = reported_rows_to_findings([dict(row) for row in rows])
    files = boundary_postimages(case)
    # Each boundary case has one severe seed. Count it once even if both sides
    # report it. Keep every other finding in the precision denominator.
    # Severity belongs to the ground truth, independent of the reviewer classification.
    found = int(any(_diagnoses_seed(case, finding, files, slack) for finding in findings))
    return {
        "severe_found": found,
        "severe_total": 1,
        "all_found": found,
        "all_total": 1,
        "false_positives": len(rows) - found,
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
            cluster_row = cluster_rows[rng.randrange(cluster_count)]
            s_found += cluster_row[0]
            s_total += cluster_row[1]
            f_found += cluster_row[2]
            f_total += cluster_row[3]
            b_found += cluster_row[4]
            b_total += cluster_row[5]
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
        "slack": line_slack,
        "bootstrap": {"resamples": bootstrap_resamples, "seed": seed},
        "observations": [
            rows[(case.id, arm, repetition)]
            for case in corpus.cases
            for arm in REQUIRED_ARMS
            for repetition in range(1, REPETITIONS_PER_CHANGE + 1)
        ],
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
