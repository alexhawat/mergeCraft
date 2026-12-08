"""The campaign records each review's terminal verdict on its execution receipt.

Unsafe-approval and false-block rates need the verdict a review actually
submitted, not an inference from its findings. A review that never submitted
one records ``none`` — never ``approve``.

Synthetic fixtures only.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from mergecraft.evals.benchmark import DetectionCase
from mergecraft.evals.live_run import ReviewOutcome, run_live_detection


def _case(tmp_path: Path) -> DetectionCase:
    folder = tmp_path / "bench-synthetic-verdict"
    folder.mkdir()
    patch = folder / "task.patch"
    patch.write_text("--- a/a.py\n+++ b/a.py\n@@ -1 +1,2 @@\n x\n+y\n", encoding="utf-8")
    baseline = folder / "baseline.json"
    baseline.write_text(
        json.dumps(
            {
                "closed_world": True,
                "issues": [
                    {
                        "id": "i",
                        "path": "a.py",
                        "start_line": 2,
                        "end_line": 2,
                        "provenance": "human",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return DetectionCase(
        case_id="bench-synthetic-verdict",
        patch_path=patch,
        baseline_path=baseline,
        closed_world=True,
    )


def _run(tmp_path: Path, review_fn: object) -> Any:
    return run_live_detection(
        [_case(tmp_path)],
        provider="anthropic",
        model="anthropic/synthetic-a",
        review_fn=review_fn,  # type: ignore[arg-type]
        results_dir=tmp_path / "results",
    )


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_a_submitted_approval_is_recorded_on_the_receipt(tmp_path: Path) -> None:
    metrics = _run(
        tmp_path,
        lambda case: ReviewOutcome(
            findings=[{"path": "a.py", "start_line": 2, "end_line": 2}],
            verdict="approve",
        ),
    )
    receipt = metrics.case_results[0].execution_receipt  # type: ignore[attr-defined]
    assert receipt is not None
    assert receipt.verdict == "approve"


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_a_request_changes_verdict_is_recorded_unchanged(tmp_path: Path) -> None:
    metrics = _run(
        tmp_path,
        lambda case: ReviewOutcome(
            findings=[{"path": "a.py", "start_line": 2, "end_line": 2}],
            verdict="request_changes",
        ),
    )
    receipt = metrics.case_results[0].execution_receipt  # type: ignore[attr-defined]
    assert receipt is not None
    assert receipt.verdict == "request_changes"


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_a_missing_verdict_is_none_and_never_approve(tmp_path: Path) -> None:
    metrics = _run(
        tmp_path,
        lambda case: ReviewOutcome(findings=[]),
    )
    receipt = metrics.case_results[0].execution_receipt  # type: ignore[attr-defined]
    assert receipt is not None
    assert receipt.verdict == "none"


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_a_bare_findings_list_records_none(tmp_path: Path) -> None:
    metrics = _run(tmp_path, lambda case: [])
    receipt = metrics.case_results[0].execution_receipt  # type: ignore[attr-defined]
    assert receipt is not None
    assert receipt.verdict == "none"
