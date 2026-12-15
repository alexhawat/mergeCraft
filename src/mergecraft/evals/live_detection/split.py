"""Deterministic hold-out split for detection cases."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from mergecraft.evals.live_detection.schema import DetectionCaseRecord


@dataclass(frozen=True)
class CaseSplit:
    seed: int
    holdout_fraction: float
    train_ids: tuple[str, ...]
    holdout_ids: tuple[str, ...]


def _bucket(case_id: str, seed: int) -> float:
    digest = hashlib.sha256(f"{seed}:{case_id}".encode()).digest()
    return int.from_bytes(digest[:8], "big") / (2**64)


def split_cases(
    cases: Sequence[DetectionCaseRecord],
    *,
    seed: int = 1379,
    holdout_fraction: float = 1.0 / 3.0,
) -> CaseSplit:
    if not 0 < holdout_fraction < 1:
        msg = "holdout_fraction must be between 0 and 1"
        raise ValueError(msg)
    train: list[str] = []
    holdout: list[str] = []
    for case in sorted(cases, key=lambda row: row.case_id):
        if _bucket(case.case_id, seed) < holdout_fraction:
            holdout.append(case.case_id)
        else:
            train.append(case.case_id)
    return CaseSplit(
        seed=seed,
        holdout_fraction=holdout_fraction,
        train_ids=tuple(train),
        holdout_ids=tuple(holdout),
    )


__all__ = ["CaseSplit", "split_cases"]
