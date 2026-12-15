"""Deterministic hold-out split."""

from __future__ import annotations

from mergecraft.evals.live_detection.schema import DetectionCaseRecord
from mergecraft.evals.live_detection.split import split_cases


def _case(case_id: str) -> DetectionCaseRecord:
    return DetectionCaseRecord(
        case_id=case_id,
        kind="clean",
        repo="alexhawat/mergeCraft",
        pr_number=1,
        merge_sha="d" * 40,
        human_confirmed=False,
    )


def test_split_is_stable_for_seed() -> None:
    cases = [_case(f"ld-clean-pr-{index}") for index in range(1, 10)]
    first = split_cases(cases, seed=42)
    second = split_cases(cases, seed=42)
    assert first.train_ids == second.train_ids
    assert first.holdout_ids == second.holdout_ids
    assert len(first.holdout_ids) >= 2
