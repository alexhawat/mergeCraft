"""Finding lens attribution (RC8, D9) — W5.1 RED suite."""

from __future__ import annotations

from mergecraft.review_taxonomy import FINDING_CATEGORIES
from tests.analyzers.finding_inputs import FindingInputs


def _base_kwargs() -> FindingInputs:
    return {
        "tool": "agent",
        "rule_id": "agent:security-1",
        "category": FINDING_CATEGORIES[0],
        "severity": "Major",
        "confidence": "likely",
        "message": "Missing auth check on refund endpoint",
        "path": "src/billing/refunds.py",
        "start_line": 42,
        "end_line": 42,
        "source": "agent",
    }


def test_finding_carries_optional_lens_attribution() -> None:
    """D9 — findings may carry the lens id that produced them."""
    import mergecraft.analyzers.finding as finding_mod

    finding = finding_mod.make_finding(**_base_kwargs(), lens="security")

    assert finding.lens == "security"


def test_existing_finding_construction_sites_still_work_without_lens() -> None:
    """D9 compatibility — ``make_finding`` and ``Finding()`` default lens to None."""
    import mergecraft.analyzers.finding as finding_mod

    kwargs = _base_kwargs()

    via_helper = finding_mod.make_finding(**kwargs)
    assert getattr(via_helper, "lens", None) is None

    via_direct = finding_mod.Finding(
        **kwargs,
        fingerprint="abc123",
        evidence=[],
        remediation=None,
        autofix=None,
        introduced_by_pr="unknown",
        cluster_id=None,
    )
    assert getattr(via_direct, "lens", None) is None
