"""The README's review-quality block is generated from the published result.

``scripts/gen_review_quality_block.py`` renders the block between the
``BEGIN:review-quality`` / ``END:review-quality`` markers. A passing published
campaign supplies every rate with its 95% interval, the case counts per class,
the campaign id and date, and a link to the report; any refusal (including a
synthetic tree) renders the not-yet-measured note instead. ``make docs-check``
covers the block through ``scripts/gen_docs.py``.

Synthetic fixtures only: ``tests/evals/fixtures/synthetic_campaign/``.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests.docs.support import load_script_module
from tests.evals.fixtures.synthetic_campaign import build, write_runs

_REPO_ROOT = Path(__file__).resolve().parents[2]
_GENERATOR = _REPO_ROOT / "scripts" / "gen_review_quality_block.py"
_BEGIN = "<!-- BEGIN:review-quality -->"
_END = "<!-- END:review-quality -->"


def _generator() -> ModuleType:
    assert _GENERATOR.is_file(), "scripts/gen_review_quality_block.py is missing"
    return load_script_module(_GENERATOR)


def _summary() -> dict[str, Any]:
    return {
        "schema_version": "1.0.0",
        "campaign_id": "published",
        "split": "held-out",
        "protocol_sha256": "a" * 64,
        "campaign_sha256": "b" * 64,
        "campaign_date": "2026-12-15",
        "corpus_commit": "b" * 40,
        "mergecraft_commit": "c" * 40,
        "input_result_sha256": {},
        "case_count": 8,
        "repetitions": 3,
        "bootstrap_samples": 10000,
        "bootstrap_seed": 0,
        "label_receipt": {},
        "providers": [
            {
                "model": "anthropic/example-a",
                "provider": "anthropic",
                "completed_reviews": 15,
                "precision": 0.80,
                "precision_interval_95": [0.70, 0.90],
                "recall": 0.60,
                "recall_interval_95": [0.50, 0.70],
                "unsafe_approval_rate": 0.10,
                "unsafe_approval_rate_interval_95": [0.05, 0.15],
                "false_block_rate": 0.20,
                "false_block_rate_interval_95": [0.10, 0.30],
            }
        ],
    }


def _case_entry(index: int, case_class: str) -> dict[str, Any]:
    repo = f"example-org/example-{case_class}-{index}"
    provenance: dict[str, Any] = {
        "source_repo": repo,
        "pull_url": f"https://github.com/{repo}/pull/1",
        "base_sha": "a" * 40,
        "head_sha": "b" * 40,
        "fix_commit_url": (
            f"https://github.com/{repo}/commit/{'c' * 40}" if case_class == "defective" else None
        ),
        "licence_spdx": "MIT",
        "licence_url": f"https://github.com/{repo}/blob/{'b' * 40}/LICENSE",
        "selected_by": f"sample:1:{'d' * 64}:1",
        "class": case_class,
    }
    return {"case_id": f"{case_class}-{index}", "provenance": provenance}


def _cases() -> dict[str, Any]:
    rows = [_case_entry(index, "defective") for index in range(1, 5)] + [
        _case_entry(index, "clean") for index in range(1, 5)
    ]
    return {"schema_version": "1.0.0", "campaign_id": "published", "cases": rows}


def test_the_formatter_validates_the_summary_contract() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        _generator().format_review_quality_block({"campaign_id": "published"})


def test_the_formatter_writes_each_rate_with_its_interval() -> None:
    block = _generator().format_review_quality_block(_summary(), _cases())
    for expected in (
        "80.00% [70.00%, 90.00%]",
        "60.00% [50.00%, 70.00%]",
        "10.00% [5.00%, 15.00%]",
        "20.00% [10.00%, 30.00%]",
    ):
        assert expected in block, f"missing {expected!r} in:\n{block}"
    assert "anthropic/example-a" in block
    assert "published" in block
    assert "2026-12-15" in block
    assert "4 defect-bearing, 4 clean" in block
    assert "evals/results/campaigns/published/report.md" in block


def test_the_generator_renders_not_measured_on_a_refused_synthetic_tree(
    tmp_path: Path,
) -> None:
    campaign = build(tmp_path / "campaign", clean=30, defective=30)
    write_runs(campaign)
    module = _generator()
    block = module.render_readme_block(campaign.root, campaign.root)
    lowered = block.lower()
    assert "not yet measured" in lowered
    assert "https://github.com/alexhawat/mergeCraft/issues/1379" in block


def test_the_readme_carries_the_markers_and_the_generator_check_fits_docs_check(
    tmp_path: Path,
) -> None:
    readme = (_REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert _BEGIN in readme
    assert _END in readme
    assert "gen_review_quality_block" in (_REPO_ROOT / "scripts" / "gen_docs.py").read_text(
        encoding="utf-8"
    )
    module = _generator()
    current = module.render_readme_block()
    assert current in readme

    scratch = tmp_path / "README.md"
    scratch.write_text(f"{_BEGIN}\nstale\n{_END}\n", encoding="utf-8")
    setattr(module, "README_PATH", scratch)  # noqa: B010 — test override of module path
    assert module.main(["--check"]) == 1
    assert module.main([]) == 0
    assert module.main(["--check"]) == 0

    result = subprocess.run(
        [sys.executable, str(_REPO_ROOT / "scripts" / "gen_docs.py"), "--check"],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
