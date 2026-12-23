"""Compatibility re-export of the synthetic campaign builder in ``evals``.

The builder is canonical in ``evals.synthetic_campaign`` so the campaign dry
run does not import from ``tests`` at runtime; tests keep importing it from
this fixture path.
"""

from __future__ import annotations

from evals.synthetic_campaign import (
    CAMPAIGN_ID,
    EXCLUDED_CASE_ID,
    LABELED_AT,
    LINE_SLACK,
    MAX_ATTEMPTS_PER_CASE,
    MERGECRAFT_COMMIT,
    MODELS,
    RATER_A,
    RATER_B,
    REPETITIONS,
    RESOLVED_AT,
    SEALED_AT,
    CaseSpec,
    SyntheticCampaign,
    build,
    case_locations,
    case_specs,
    cohen_kappa,
    default_verdict,
    location_agreement,
    stub_review,
    stub_review_fn,
    write_runs,
)

__all__ = [
    "CAMPAIGN_ID",
    "EXCLUDED_CASE_ID",
    "LABELED_AT",
    "LINE_SLACK",
    "MAX_ATTEMPTS_PER_CASE",
    "MERGECRAFT_COMMIT",
    "MODELS",
    "RATER_A",
    "RATER_B",
    "REPETITIONS",
    "RESOLVED_AT",
    "SEALED_AT",
    "CaseSpec",
    "SyntheticCampaign",
    "build",
    "case_locations",
    "case_specs",
    "cohen_kappa",
    "default_verdict",
    "location_agreement",
    "stub_review",
    "stub_review_fn",
    "write_runs",
]
