"""Experiment runner wrapping structural replay (no bespoke replay logic)."""

from __future__ import annotations

from pathlib import Path  # noqa: TC003 — runtime path IO
from typing import Any

from evals.langfuse_bank.bank import load_bank_manifest, resolve_bank_root
from evals.langfuse_bank.client_protocol import LangfuseBankClient  # noqa: TC001 — Protocol param
from evals.langfuse_bank.digest import evaluator_digest_inputs, experiment_item_digest
from evals.langfuse_bank.exact_gate import exact_zero_regression_gate
from evals.langfuse_bank.json_cases import json_case_results
from mergecraft.evals.benchmark import BenchmarkResultSet, run_structural_replay, write_result_set
from mergecraft.evals.store import load_case


def _structural_case_results(
    bank_dir: Path,
) -> tuple[list[dict[str, Any]], BenchmarkResultSet]:
    """Replay top-level markdown cases via existing mergecraft store/replay."""
    result = run_structural_replay(bank_dir)
    rows: list[dict[str, Any]] = []
    for row in result.case_results:
        rows.append(
            {
                "case_id": row.case_id,
                "status": row.status,
                "evaluated": True,
                "replayable": row.replayable,
                "expected_decision": row.expected_decision,
                "current_decision": row.current_decision,
            }
        )
    return rows, result


def run_bank_experiment(
    client: LangfuseBankClient,
    *,
    dataset_name: str = "mergecraft-eval-bank",
    experiment_name: str = "structural-replay",
    bank_dir: Path | None = None,
    baseline_path: Path | None = None,
    candidate_out: Path | None = None,
    dry_run: bool = False,
    evaluator_version: str = "structural-replay/1",
) -> dict[str, Any]:
    """Upload-shaped manifest + task results; optional exact gate vs baseline JSON."""
    root = resolve_bank_root(bank_dir)
    manifest = load_bank_manifest(
        bank_root=root,
        dataset_name=dataset_name,
        evaluator_version=evaluator_version,
    )
    client.create_dataset(dataset_name)
    client.upsert_dataset_items(dataset_name, manifest.items)

    structural_rows, replay_result = _structural_case_results(root)
    json_rows = json_case_results(root)
    task_rows = structural_rows + json_rows

    digest_by_id = {item.id: item.input.get("body_sha256", "") for item in manifest.items}
    for row in task_rows:
        body = digest_by_id.get(row["case_id"], "")
        row["experiment_digest"] = experiment_item_digest(
            evaluator_digest_inputs(body_digest=body, evaluator_version=evaluator_version)
        )

    experiment = client.run_experiment(
        name=experiment_name,
        dataset_name=dataset_name,
        task_results=task_rows,
        metadata={"evaluator_version": evaluator_version},
    )

    evaluated = [r for r in task_rows if r.get("evaluated")]
    not_evaluated = [r for r in task_rows if not r.get("evaluated")]
    passed_evaluated = [r for r in evaluated if r.get("status") == "passed"]

    gate_report: dict[str, Any] | None = None
    candidate_path: Path | None = None
    if baseline_path is not None:
        baseline = BenchmarkResultSet.model_validate_json(baseline_path.read_text(encoding="utf-8"))
        candidate = replay_result
        if not dry_run and candidate_out is not None:
            candidate_out.parent.mkdir(parents=True, exist_ok=True)
            candidate_path = write_result_set(
                replay_result,
                results_dir=candidate_out.parent,
                filename=candidate_out.name,
                update_latest=False,
            )
        report = exact_zero_regression_gate(baseline=baseline, candidate=candidate)
        gate_report = report.model_dump(mode="json")

    return {
        "counts": manifest.counts,
        "evaluation": {
            "total_items": len(task_rows),
            "evaluated_items": len(evaluated),
            "not_evaluated_items": len(not_evaluated),
            "structural_passed": len(passed_evaluated),
            "structural_regressions": len(
                [r for r in evaluated if r.get("status") == "regression"]
            ),
        },
        "experiment": experiment,
        "gate": gate_report,
        "candidate_result_path": str(candidate_path) if candidate_path is not None else None,
        "dry_run": dry_run,
    }


def run_structural_replay_for_case(case_path: Path) -> dict[str, Any]:
    """Single-case helper used by tests to plant breaks."""
    case = load_case(case_path)
    from mergecraft.evals.store import replay_case

    diff = replay_case(case, current_decision=None)
    return {"case_id": case.id, "status": diff.status}


__all__ = ["run_bank_experiment", "run_structural_replay_for_case"]
