"""P1 — Langfuse bank discovery, digest stability, exact gate."""

from __future__ import annotations

from pathlib import Path

import pytest
from evals.langfuse_bank.bank import discover_bank_files
from evals.langfuse_bank.digest import (
    content_digest,
    evaluator_digest_inputs,
    experiment_item_digest,
)
from evals.langfuse_bank.exact_gate import exact_zero_regression_gate
from evals.langfuse_bank.experiment import run_bank_experiment
from evals.langfuse_bank.memory_client import InMemoryLangfuseClient

from mergecraft.evals.benchmark import replay_bank
from mergecraft.evals.store import DEFAULT_BANK_DIR


@pytest.fixture
def bank_root() -> Path:
    return Path("evals/cases")


def test_case_file_counts_match_test_branch(bank_root: Path) -> None:
    files = discover_bank_files(bank_root)
    assert len(files) == 79
    top = [f for f in files if f.bucket == "top_level"]
    assert len(top) == 49
    assert sum(1 for f in top if f.category == "missed_finding") == 34
    assert sum(1 for f in top if f.category == "false_positive") == 12
    assert sum(1 for f in top if f.category == "multi_round_convergence") == 3
    assert sum(1 for f in files if f.bucket == "adversarial") == 6
    assert sum(1 for f in files if f.bucket == "golden") == 18
    assert sum(1 for f in files if f.bucket == "mutation") == 2
    assert sum(1 for f in files if f.bucket == "skill") == 4


def test_evaluator_version_changes_experiment_digest_not_body_digest(bank_root: Path) -> None:
    sample = next(p for p in bank_root.rglob("*.md") if p.parent == bank_root)
    raw = sample.read_bytes()
    body = content_digest(raw)
    d1 = experiment_item_digest(
        evaluator_digest_inputs(body_digest=body, evaluator_version="structural-replay/1")
    )
    d2 = experiment_item_digest(
        evaluator_digest_inputs(body_digest=body, evaluator_version="structural-replay/2")
    )
    assert d1 != d2
    assert body == content_digest(raw)


def test_exact_gate_fails_on_planted_regression(tmp_path: Path) -> None:
    baseline, _ = replay_bank(DEFAULT_BANK_DIR, results_dir=tmp_path / "base", update_latest=False)
    candidate = baseline.model_copy(deep=True)
    passed_row = next(row for row in candidate.case_results if row.status == "passed")
    replaced = passed_row.model_copy(update={"status": "regression"})
    candidate.case_results = [
        replaced if row.case_id == passed_row.case_id else row for row in candidate.case_results
    ]
    report = exact_zero_regression_gate(baseline=baseline, candidate=candidate)
    assert not report.passed
    assert passed_row.case_id in report.regressions


def test_run_bank_experiment_memory_client() -> None:
    client = InMemoryLangfuseClient()
    result = run_bank_experiment(client, dataset_name="test-bank", dry_run=True)
    assert result["counts"]["total"] == 79
    assert result["evaluation"]["evaluated_items"] == 49
    assert result["evaluation"]["not_evaluated_items"] == 30
    assert client.datasets["test-bank"]
    assert client.experiments
    rows = client.experiments[0]["task_results"]
    not_evaluated = [r for r in rows if not r.get("evaluated")]
    assert len(not_evaluated) == 30
    assert all(r.get("status") == "not_evaluated" for r in not_evaluated)


def test_dry_run_does_not_touch_latest_json(tmp_path: Path) -> None:
    latest = Path("evals/results/latest.json")
    before = latest.read_bytes()
    baseline, baseline_path = replay_bank(
        DEFAULT_BANK_DIR, results_dir=tmp_path / "base", update_latest=False
    )
    _ = baseline
    client = InMemoryLangfuseClient()
    run_bank_experiment(
        client,
        dataset_name="dry",
        dry_run=True,
        baseline_path=baseline_path,
    )
    assert latest.read_bytes() == before


def test_langsmith_tracing_unset() -> None:
    import os

    assert os.environ.get("LANGSMITH_TRACING") in (None, "")
