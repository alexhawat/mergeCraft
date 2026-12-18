"""RS1.5 — taxonomy drift gates against code constants (RS4, D8)."""

from __future__ import annotations

import copy

from mergecraft.findings.severity import BLOCKING_SEVERITIES
from mergecraft.review_taxonomy import (
    FINDING_CATEGORIES,
    FINDING_CONFIDENCES,
    FINDING_EFFORTS,
    FINDING_SEVERITIES,
    WITHDRAWN_FINDINGS_HEADING,
)


def _skill_text() -> str:
    from tests.context.review_skill_support import skill_root

    root = skill_root()
    parts = [root / "SKILL.md"]
    refs = root / "references"
    if refs.is_dir():
        parts.extend(sorted(refs.glob("*.md")))
    return "\n".join(path.read_text(encoding="utf-8") for path in parts)


def test_skill_names_every_finding_category() -> None:
    text = _skill_text()
    assert FINDING_CATEGORIES
    for category in FINDING_CATEGORIES:
        assert category in text


def test_skill_names_every_severity_effort_and_confidence() -> None:
    text = _skill_text()
    values = (*FINDING_SEVERITIES, *FINDING_EFFORTS, *FINDING_CONFIDENCES)
    assert values
    for value in values:
        assert value in text


def test_skill_names_every_blocking_severity() -> None:
    text = _skill_text()
    severities = sorted(BLOCKING_SEVERITIES)
    assert severities
    for severity in severities:
        assert severity in text


def test_skill_names_the_withdrawn_findings_heading() -> None:
    assert WITHDRAWN_FINDINGS_HEADING in _skill_text()


def test_gate_fails_when_a_taxonomy_value_is_added() -> None:
    from mergecraft.evals.skill_taxonomy_gate import taxonomy_values_covered_by_skill

    baseline = taxonomy_values_covered_by_skill()
    assert baseline.missing == []

    mutated = copy.deepcopy(baseline.taxonomy)
    mutated["FINDING_CATEGORIES"] = (*mutated["FINDING_CATEGORIES"], "Synthetic Drift Category")
    drift = taxonomy_values_covered_by_skill(taxonomy=mutated)
    assert drift.missing == ["Synthetic Drift Category"]
