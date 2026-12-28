"""A broken fixture import can obscure the interaction being evaluated."""

import pytest
from evals.labeled_pr_accuracy.rollout_corpus import (
    RolloutValidationError,
    boundary_postimages,
    load_boundary_corpus,
    validate_boundary_case,
)


@pytest.mark.parametrize(
    ("case_id", "original", "broken"),
    [
        (
            "report-shape-stale_caller",
            "from pkg.report.build import build_report",
            "from pkg/report.build import build_report",
        ),
        (
            "section-rename-renamed_configuration",
            "from pkg.config.document import SECTIONS",
            "from pkg/workflow/loader.py",
        ),
    ],
)
def test_consumer_import_survives_the_change(case_id: str, original: str, broken: str) -> None:
    case = next(c for c in load_boundary_corpus().cases if c.id == case_id)
    validate_boundary_case(case)
    path = case.enforced_cut.neighbor_path
    assert boundary_postimages(case)[path].splitlines()[0] == original
    diff = case.diff.replace(f" {original}\n", f"-{original}\n+{broken}\n")
    with pytest.raises(RolloutValidationError, match="invalid Python postimage"):
        validate_boundary_case(case.model_copy(update={"diff": diff}))
