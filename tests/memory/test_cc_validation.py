"""Live memory validation and the bounded dismissal-signal eligibility contract.

Dismissal reason codes belong to findings/materiality. The memory contract
requires repeated evidence or explicit approval; it does not persist learnings.
Actual negative-memory filtering is covered by the utils/memory integration tests.
"""

from __future__ import annotations

import pytest

from mergecraft.memory import ingest_dismissal_signal


@pytest.mark.parametrize(
    ("evidence_count", "approved", "durable"),
    [(0, False, False), (1, False, False), (2, False, True), (1, True, True)],
)
def test_dismissal_signal_requires_repetition_or_approval(
    evidence_count: int, approved: bool, durable: bool
) -> None:
    result = ingest_dismissal_signal(
        reason_code="false_positive",
        fingerprint="fp-1",
        evidence_count=evidence_count,
        approved=approved,
    )
    assert result.durable is durable


@pytest.mark.parametrize("reason", ["", "   "])
def test_dismissal_signal_requires_a_reason(reason: str) -> None:
    with pytest.raises(ValueError, match="reason_code"):
        ingest_dismissal_signal(reason_code=reason, fingerprint="fp-1", evidence_count=2)
