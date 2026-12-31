"""EV2 — cost/latency reporting: p50 and p95.

RED suite for PR EV2 (sub-wave EV2.1; implementation EV2.2). Wave plan:
``.ignorelocal/waves/04-observability-eval-wave-plan.md``; test-plan doc:
``https://github.com/alexhawat/mergeCraft/blob/3ef7745a803f4737d3093944cab5f20823e1ba51/docs/test-plans/04-observability-eval.md``.

A benchmark run's latency story is its tail, not its mean — so the published
result set reports percentiles (plan §EV2.1: ``test_p50_and_p95_reported``).
The pinned contract lives in ``evals/benchmark.py`` (the result-set side —
global convention 7: production emits per-case durations, scoring folds them
here):

- ``LatencySummary`` (new model): ``p50_ms: float`` and ``p95_ms: float``.
- ``summarize_latencies(durations_ms: list[float]) -> LatencySummary``.
- Percentile method is pinned so two implementations cannot disagree: **linear
  interpolation between closest ranks over the sorted sample** (the numpy
  default). The worked example below is hand-computed against that rule.

Both symbols are imported lazily inside the test (ImportError at RED time;
collection stays clean). Keyless and pure: ``skipped: no live gate``.

Reconciled post-EV2.2 (2026-08-17): EV2.2 (commit ``3d64488``) made all tests
in this file XPASS; the non-strict ``green after EV2.2`` xfail markers were
removed, so every test here is now a clean real pass.

"""

from __future__ import annotations

import pytest


def test_p50_and_p95_reported() -> None:
    """20 durations, 10..200ms in 10ms steps. Linear interpolation between
    closest ranks: p50 sits at rank 9.5 -> (100 + 110) / 2 = 105.0; p95 at
    rank 18.05 -> 190 + 0.05 * (200 - 190) = 190.5."""
    from mergecraft.evals.benchmark import summarize_latencies

    summary = summarize_latencies([float(10 * i) for i in range(1, 21)])

    assert summary.p50_ms == pytest.approx(105.0)
    assert summary.p95_ms == pytest.approx(190.5)
