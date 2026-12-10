"""Experiment runner wrapping structural replay (no bespoke replay logic)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from evals.langfuse_bank.bank import load_bank_manifest
from evals.langfuse_bank.client_protocol import LangfuseBankClient
from evals.langfuse_bank.digest import evaluator_digest_inputs, experiment_item_digest
from evals.langfuse_bank.exact_gate import exact_zero_regression_gate
from mergecraft.evals.benchmark import BenchmarkResultSet, replay_bank, run_structural_replay
from mergecraft.evals.store import DEFAULT_BANK_DIR, load_case


def _structural_case_results(bank_dir: Path) -> list[dict[str, Any]]:
    """Replay top-level markdown cases via existing mergecraft store/replay."""
    result = run_structural_replay(bank_dir)
    rows: list[dict[str, Any]] = []
    for row in result.case_results:
        rows.append(
            {
                "case_id": row.case_id,
                "status": row.status,
                "replayable": row.replayable,
                "expected_decision": row.expected_decision,
                "current_decision": row.current_decision,
            }
        )
    return rows


def _json_integrity_results(bank_root: Path) -> list[dict[str, Any]]:
    """JSON subfolder items: validate JSON parses (schema gate only)."""
    rows: list[dict[str, Any]] = []
    for sub in ("adversarial", "golden", "mutation", "skill"):
        folder = bank_root / sub
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.json")):
            payload = json.loads(path.read_text(encoding="utf-8"))
            case_id = payload.get("id") or payload.get("case_id") or path.stem
            rows.append({"case_id": case_id, "status": "passed", "replayable": False})
    return rows


def run_bank_experiment(
    client: LangfuseBankClient,
    *,
    dataset_name: str = "mergecraft-eval-bank",
    experiment_name: str = "structural-replay",
    bank_dir: Path | None = None,
    baseline_path: Path | None = None,
    evaluator_version: str = "structural-replay/1",
) -> dict[str, Any]:
    """Upload-shaped manifest + task results; optional exact gate vs baseline JSON."""
    root = bank_dir if bank_dir is not None else DEFAULT_BANK_DIR
    manifest = load_bank_manifest(dataset_name=dataset_name, evaluator_version=evaluator_version)
    client.create_dataset(dataset_name)
    client.upsert_dataset_items(dataset_name, manifest.items)

    task_rows = _structural_case_results(root)
    cases_root = root if bank_dir is not None else Path("evals/cases")
    task_rows.extend(_json_integrity_results(cases_root))

    for row in task_rows:
        digest = experiment_item_digest(
            evaluator_digest_inputs(
                body_digest=row["case_id"],
                evaluator_version=evaluator_version,
            )
        )
        row["experiment_digest"] = digest

    experiment = client.run_experiment(
        name=experiment_name,
        dataset_name=dataset_name,
        task_results=task_rows,
        metadata={"evaluator_version": evaluator_version},
    )

    gate_report: dict[str, Any] | None = None
    if baseline_path is not None:
        baseline = BenchmarkResultSet.model_validate_json(baseline_path.read_text(encoding="utf-8"))
        _, candidate_path = replay_bank(root)
        candidate = BenchmarkResultSet.model_validate_json(
            candidate_path.read_text(encoding="utf-8")
        )
        report = exact_zero_regression_gate(baseline=baseline, candidate=candidate)
        gate_report = report.model_dump(mode="json")

    return {
        "counts": manifest.counts,
        "experiment": experiment,
        "gate": gate_report,
        "structural_cases": len([r for r in task_rows if r.get("replayable")]),
    }


def run_structural_replay_for_case(case_path: Path) -> dict[str, Any]:
    """Single-case helper used by tests to plant breaks."""
    case = load_case(case_path)
    from mergecraft.evals.store import replay_case

    diff = replay_case(case, current_decision=None)
    return {"case_id": case.id, "status": diff.status}


__all__ = ["run_bank_experiment", "run_structural_replay_for_case"]
