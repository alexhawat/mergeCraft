"""Semantic dedupe keeps the strongest survivor (RA1.3, D7/D8).

``findings/dedup.py`` runs before ``evidence/merge.merge_findings`` and used to
keep ``cluster[0]`` unconditionally, so a weaker paraphrase arriving first could
turn a blocker green. The survivor must be the strongest member, its evidence
must unite the discarded members, and ``kept_indices`` must point at the row
actually kept (lane B's RB6 realigns on those indices).
"""

from __future__ import annotations

import itertools
from typing import Any

from tests.findings.support import make_finding


def _finding(severity: str, message: str, *, evidence: list[str] | None = None) -> Any:
    return make_finding(
        tool="agent",
        rule_id="agent:retry-timeout",
        category="Functional Correctness",
        severity=severity,
        confidence="likely",
        message=message,
        path="src/app.py",
        start_line=42,
        end_line=42,
        source="agent",
        evidence=evidence or [],
    )


def _minor() -> Any:
    return _finding("Minor", "Missing timeout on the retry loop", evidence=["minor-evidence"])


def _major() -> Any:
    return _finding("Major", "The retry loop never sets a timeout", evidence=["major-evidence"])


def test_semantic_dedupe_keeps_the_strongest_survivor() -> None:
    """The paraphrased retry-loop-timeout pair collapses to the Major row."""
    from mergecraft.findings.dedup import dedupe_findings_with_indices

    result = dedupe_findings_with_indices([_minor(), _major()])

    assert len(result.findings) == 1
    assert result.findings[0].severity == "Major"


def test_dedupe_result_is_permutation_invariant() -> None:
    """Both orderings of the same pair produce the same survivor severity."""
    from mergecraft.findings.dedup import dedupe_findings_with_indices

    orderings = list(itertools.permutations([_minor(), _major()]))
    assert orderings
    severities_by_ordering = []
    for ordering in orderings:
        result = dedupe_findings_with_indices(list(ordering))
        severities_by_ordering.append(tuple(sorted(f.severity for f in result.findings)))
    assert severities_by_ordering
    assert len(set(severities_by_ordering)) == 1, (
        f"ordering produced different severities: {severities_by_ordering!r}"
    )


def test_evidence_from_discarded_members_is_retained() -> None:
    """A discarded paraphrase's evidence survives on the survivor."""
    from mergecraft.findings.dedup import dedupe_findings_with_indices

    result = dedupe_findings_with_indices([_minor(), _major()])

    assert len(result.findings) == 1
    evidence = " ".join(result.findings[0].evidence)
    assert "minor-evidence" in evidence
    assert "major-evidence" in evidence


def test_kept_indices_still_point_at_the_surviving_row() -> None:
    """The cross-lane contract RB6 depends on: indices name the row actually kept."""
    from mergecraft.findings.dedup import dedupe_findings_with_indices

    source = [_minor(), _major()]
    result = dedupe_findings_with_indices(source)

    assert len(result.kept_indices) == len(result.findings) == 1
    survivor = source[result.kept_indices[0]]
    assert survivor is result.findings[0]
    assert survivor.severity == "Major"
