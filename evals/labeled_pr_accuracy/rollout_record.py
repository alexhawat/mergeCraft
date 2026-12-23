"""Operator rollout decision record built from measured sizing and quality evidence."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any, Final, cast

from evals.labeled_pr_accuracy.rollout_corpus import (
    _BINDING_FIELDS,
    _SHA,
    MIN_BOUNDARY_CHANGES,
    MIN_PROMOTION_DAYS,
    QUALITY_KIND,
    QUALITY_SOURCE_RECORDED,
    RECORD_KIND,
    REPETITIONS_PER_CHANGE,
    REQUIRED_ARMS,
    SCHEMA_VERSION,
    RolloutValidationError,
    _normalize_binding,
    _split_review,
    load_boundary_corpus,
)
from evals.labeled_pr_accuracy.rollout_quality import evaluate_quality

_ROLLOUT_RECORD_NAME: Final[str] = "rollout_record.json"


def rollout_record_path() -> Path:
    return Path(__file__).resolve().parent / _ROLLOUT_RECORD_NAME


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

    def pending(
        reason: str,
        *,
        source: Any = None,
        synthetic: Any = None,
        criteria: Any = None,
        measured_at: Any = None,
    ) -> dict[str, Any]:
        return {
            "present": True,
            "source": source,
            "synthetic": synthetic,
            "criteria_passed": False,
            "criteria": criteria,
            "measured_at": measured_at,
            "reason": reason,
            "pending": True,
            "hold": False,
        }

    required_keys = {
        "schemaVersion",
        "kind",
        "source",
        "synthetic",
        "pipeline_test_only",
        "measured_at",
        "head_sha",
        "binding",
        "changes",
        "planned_observations",
        "paired",
        "single_attrition",
        "boundary_recall",
        "per_arm",
        "incomplete_approvals_total",
        "criteria",
        "status",
        "reasons",
        "pairing",
        "slack",
        "bootstrap",
        "observations",
    }
    missing = sorted(required_keys - set(quality))
    if missing:
        return pending(
            "recorded quality evidence is missing required fields: " + ", ".join(missing),
            source=quality.get("source"),
            synthetic=quality.get("synthetic"),
            criteria=quality.get("criteria"),
            measured_at=quality.get("measured_at"),
        )
    source = quality.get("source")
    synthetic_flag = quality.get("synthetic")
    pipeline_only = quality.get("pipeline_test_only")
    criteria_raw = quality.get("criteria")
    criteria = (
        dict(cast("Mapping[str, Any]", criteria_raw)) if isinstance(criteria_raw, Mapping) else None
    )
    measured_at = quality.get("measured_at")
    if (
        source != QUALITY_SOURCE_RECORDED
        or synthetic_flag is not False
        or pipeline_only is not False
    ):
        return pending(
            "quality measurements are synthetic pipeline-test fixtures or lack an "
            "explicit recorded-review label, not recorded review results",
            source=source,
            synthetic=synthetic_flag,
            criteria=criteria,
            measured_at=measured_at,
        )
    if quality.get("schemaVersion") != SCHEMA_VERSION or quality.get("kind") != QUALITY_KIND:
        return pending(
            "recorded quality evidence has an unsupported schema or kind",
            source=source,
            synthetic=synthetic_flag,
            criteria=criteria,
            measured_at=measured_at,
        )
    quality_binding = quality.get("binding")
    if not isinstance(quality_binding, Mapping) or dict(quality_binding) != binding:
        return pending(
            "quality measurements were recorded for another reviewer binding or omit "
            "the exact binding",
            source=source,
            synthetic=synthetic_flag,
            criteria=criteria,
            measured_at=measured_at,
        )
    if not isinstance(measured_at, str):
        return pending(
            "recorded quality measurement date is missing",
            source=source,
            synthetic=synthetic_flag,
            criteria=criteria,
            measured_at=measured_at,
        )
    try:
        _iso_date(measured_at, field="quality measured_at")
    except RolloutValidationError:
        return pending(
            "recorded quality measurement date is invalid or missing",
            source=source,
            synthetic=synthetic_flag,
            criteria=criteria,
            measured_at=measured_at,
        )
    head_sha = quality.get("head_sha")
    if not isinstance(head_sha, str) or not _SHA.fullmatch(head_sha):
        return pending(
            "recorded quality evidence has no complete reviewed head commit",
            source=source,
            synthetic=synthetic_flag,
            criteria=criteria,
            measured_at=measured_at,
        )
    corpus = load_boundary_corpus()
    expected_changes = len(corpus.cases)
    expected_observations = expected_changes * len(REQUIRED_ARMS) * REPETITIONS_PER_CHANGE
    if (
        expected_changes < MIN_BOUNDARY_CHANGES
        or quality.get("changes") != expected_changes
        or quality.get("planned_observations") != expected_observations
    ):
        return pending(
            "recorded quality evidence does not cover the required "
            f"{MIN_BOUNDARY_CHANGES} changes x {REPETITIONS_PER_CHANGE} repetitions x "
            f"{len(REQUIRED_ARMS)} arms",
            source=source,
            synthetic=synthetic_flag,
            criteria=criteria,
            measured_at=measured_at,
        )
    observations_raw = quality.get("observations")
    if not isinstance(observations_raw, list):
        return pending(
            "recorded quality evidence is missing its underlying observations",
            source=source,
            synthetic=synthetic_flag,
            criteria=criteria,
            measured_at=measured_at,
        )
    if len(observations_raw) != expected_observations:
        return pending(
            "recorded quality observations are incomplete for the required "
            f"{expected_observations} change/arm/repetition slots",
            source=source,
            synthetic=synthetic_flag,
            criteria=criteria,
            measured_at=measured_at,
        )
    slack = quality.get("slack")
    if isinstance(slack, bool) or not isinstance(slack, int) or slack < 0:
        return pending(
            "recorded quality evidence has an invalid line slack",
            source=source,
            synthetic=synthetic_flag,
            criteria=criteria,
            measured_at=measured_at,
        )
    bootstrap = quality.get("bootstrap")
    if not isinstance(bootstrap, Mapping):
        return pending(
            "recorded quality evidence is missing its bootstrap settings",
            source=source,
            synthetic=synthetic_flag,
            criteria=criteria,
            measured_at=measured_at,
        )
    resamples = bootstrap.get("resamples")
    seed = bootstrap.get("seed")
    if (
        isinstance(resamples, bool)
        or not isinstance(resamples, int)
        or resamples < 1
        or isinstance(seed, bool)
        or not isinstance(seed, int)
    ):
        return pending(
            "recorded quality evidence has invalid bootstrap settings",
            source=source,
            synthetic=synthetic_flag,
            criteria=criteria,
            measured_at=measured_at,
        )
    try:
        recomputed = evaluate_quality(
            corpus,
            cast("list[Mapping[str, Any]]", observations_raw),
            head_sha=head_sha,
            binding=binding,
            slack=slack,
            bootstrap_resamples=resamples,
            seed=seed,
            source=QUALITY_SOURCE_RECORDED,
            measured_at=measured_at,
        )
    except (RolloutValidationError, TypeError, ValueError, KeyError) as err:
        return pending(
            f"recorded quality evidence is incomplete or inconsistent: {err}",
            source=source,
            synthetic=synthetic_flag,
            criteria=criteria,
            measured_at=measured_at,
        )
    consistent = (
        recomputed["criteria"] == quality.get("criteria")
        and recomputed["status"] == quality.get("status")
        and recomputed["paired"] == quality.get("paired")
        and recomputed["single_attrition"] == quality.get("single_attrition")
        and recomputed["boundary_recall"] == quality.get("boundary_recall")
        and recomputed["per_arm"] == quality.get("per_arm")
        and recomputed["incomplete_approvals_total"] == quality.get("incomplete_approvals_total")
        and recomputed["pairing"] == quality.get("pairing")
        and recomputed["binding"] == quality.get("binding")
        and recomputed["head_sha"] == quality.get("head_sha")
        and recomputed["changes"] == quality.get("changes")
        and recomputed["planned_observations"] == quality.get("planned_observations")
        and recomputed["slack"] == quality.get("slack")
        and recomputed["bootstrap"] == quality.get("bootstrap")
    )
    if not consistent:
        return pending(
            "recorded quality evidence is inconsistent with its underlying observations",
            source=source,
            synthetic=synthetic_flag,
            criteria=recomputed["criteria"],
            measured_at=measured_at,
        )
    recomputed_criteria = dict(cast("Mapping[str, Any]", recomputed["criteria"]))
    if recomputed_criteria.get("pass") is not True:
        quality_reasons = recomputed.get("reasons")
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
            "criteria": recomputed_criteria,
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
        "criteria": recomputed_criteria,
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
        table = _split_review().validate_sizing_table(dict(sizing_table))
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

    recorded_measured_at = cast("str | None", quality_verdict["measured_at"])
    date_mismatch_reason: str | None = None
    if quality_verdict["present"]:
        measured_at = recorded_measured_at
        if (
            quality_measured_at is not None
            and recorded_measured_at is not None
            and quality_measured_at != recorded_measured_at
        ):
            date_mismatch_reason = (
                f"quality_measured_at {quality_measured_at} does not match recorded "
                f"quality measurement date {recorded_measured_at}"
            )
    else:
        measured_at = (
            quality_measured_at if quality_measured_at is not None else recorded_measured_at
        )
    measured_day: date | None = None
    measured_reason: str | None = None
    if measured_at is not None:
        try:
            measured_day = date.fromisoformat(_iso_date(measured_at, field="quality_measured_at"))
        except RolloutValidationError:
            # A bad recorded date is already a pending reason; a caller's own must fail.
            if measured_at != recorded_measured_at:
                raise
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
    if date_mismatch_reason is not None:
        pending_reasons.append(date_mismatch_reason)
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
        and date_mismatch_reason is None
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
