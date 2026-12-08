"""A re-finalised evidence packet reaches the same gate conclusion as its first assembly.

The audit's §G3 observation: a run whose diff is invalid is ``neutral`` on first
assembly, and ``success`` when the prepared packet is finalised again from the
cache — the cached path dropped the ``invalid_diff`` fact the first path folded
into ``run_succeeded``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from mergecraft.evidence.run_packet import resolve_prepared_run_packet
from tests.evidence.test_packet_dispositions import _closed_ledger, _hit, _record
from tests.support.publication import (
    APP_DIFF,
    RecordingReviewGitHub,
    publication_ctx,
    record_accepted,
)

if TYPE_CHECKING:
    from pathlib import Path

INVALID_DIFF = APP_DIFF + "diff --git a/d b/x b/e b/y\n"


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_cached_refinalisation_keeps_invalid_diff_neutral(tmp_path: Path) -> None:
    """An unparseable diff stays ``neutral`` when the prepared packet is finalised twice."""
    ctx = publication_ctx(
        tmp_path,
        github=RecordingReviewGitHub(),
        trust_tier="trusted",
        diff_text=INVALID_DIFF,
    )
    record_accepted(ctx, "approve")

    first = resolve_prepared_run_packet(ctx, run_succeeded=True)
    second = resolve_prepared_run_packet(ctx, run_succeeded=True)

    assert first is not None
    assert second is not None
    assert first.decision is not None
    assert second.decision is not None
    assert first.decision.verdict == "neutral"
    assert second.decision.verdict == "neutral", second.decision.reason
    assert "diff paths could not be parsed" in second.decision.reason


def test_cached_refinalisation_keeps_open_ledger_neutral(tmp_path: Path) -> None:
    """An open analyzer ledger stays ``neutral`` on the cached path too (#941)."""
    ctx = publication_ctx(tmp_path, github=RecordingReviewGitHub(), trust_tier="trusted")
    kept = [_hit(line=3)]
    lost = [_hit(line=4, message="swallowed by a stage")]
    _record(ctx, kept, _closed_ledger(kept, lost=lost))
    record_accepted(ctx, "approve")

    first = resolve_prepared_run_packet(ctx, run_succeeded=True)
    second = resolve_prepared_run_packet(ctx, run_succeeded=True)

    assert first is not None
    assert second is not None
    assert first.decision is not None
    assert second.decision is not None
    assert first.decision.verdict == "neutral"
    assert second.decision.verdict == "neutral", second.decision.reason
    assert "ledger open" in second.decision.reason
