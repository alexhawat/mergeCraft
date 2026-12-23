"""Offline evaluation for the automatic split-review rollout.

The public API is split across corpus validation, quality scoring and the operator
decision record. Synthetic fixture scores are pipeline tests only; the decision
record stays pending until measured sizing and recorded review results exist.
"""

from __future__ import annotations

from evals.labeled_pr_accuracy.rollout_corpus import (
    BOUNDARY_CATEGORIES,
    BOUNDARY_RECALL_MIN,
    MIN_BOUNDARY_CHANGES,
    MIN_PROMOTION_DAYS,
    QUALITY_KIND,
    QUALITY_SOURCE_RECORDED,
    QUALITY_SOURCE_SYNTHETIC,
    RECORD_KIND,
    REPETITIONS_PER_CHANGE,
    REQUIRED_ARMS,
    SCHEMA_VERSION,
    SEVERE_RECALL_MARGIN,
    SEVERE_SEVERITIES,
    BoundaryCase,
    BoundaryCorpus,
    EnforcedCut,
    RolloutValidationError,
    boundary_corpus_path,
    load_boundary_corpus,
    plan_pairs,
    validate_boundary_case,
    validate_boundary_corpus,
)
from evals.labeled_pr_accuracy.rollout_quality import evaluate_quality
from evals.labeled_pr_accuracy.rollout_record import (
    evaluate_readiness,
    load_rollout_record,
    rollout_record_path,
)

__all__ = [
    "BOUNDARY_CATEGORIES",
    "BOUNDARY_RECALL_MIN",
    "MIN_BOUNDARY_CHANGES",
    "MIN_PROMOTION_DAYS",
    "QUALITY_KIND",
    "QUALITY_SOURCE_RECORDED",
    "QUALITY_SOURCE_SYNTHETIC",
    "RECORD_KIND",
    "REPETITIONS_PER_CHANGE",
    "REQUIRED_ARMS",
    "SCHEMA_VERSION",
    "SEVERE_RECALL_MARGIN",
    "SEVERE_SEVERITIES",
    "BoundaryCase",
    "BoundaryCorpus",
    "EnforcedCut",
    "RolloutValidationError",
    "boundary_corpus_path",
    "evaluate_quality",
    "evaluate_readiness",
    "load_boundary_corpus",
    "load_rollout_record",
    "plan_pairs",
    "rollout_record_path",
    "validate_boundary_case",
    "validate_boundary_corpus",
]
