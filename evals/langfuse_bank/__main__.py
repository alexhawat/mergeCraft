"""CLI: ``uv run python -m evals.langfuse_bank upload|run|gate``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from evals.langfuse_bank.bank import load_bank_manifest, resolve_bank_root
from evals.langfuse_bank.config import load_langfuse_credentials
from evals.langfuse_bank.control_log import append_control_log
from evals.langfuse_bank.exact_gate import exact_zero_regression_gate
from evals.langfuse_bank.experiment import run_bank_experiment
from evals.langfuse_bank.langfuse_client import LangfuseSdkClient
from evals.langfuse_bank.memory_client import InMemoryLangfuseClient
from mergecraft.evals.benchmark import BenchmarkResultSet
from mergecraft.evals.store import DEFAULT_BANK_DIR

_CONTROL_LOG = Path("evals/langfuse_bank/control_log.jsonl")


def _build_client(
    *, dry_run: bool, env_file: Path | None
) -> LangfuseSdkClient | InMemoryLangfuseClient:
    if dry_run:
        return InMemoryLangfuseClient()
    host, public_key, lf_secret = load_langfuse_credentials(env_file=env_file)
    return LangfuseSdkClient(public_key=public_key, langfuse_secret=lf_secret, host=host)


def _cmd_upload(args: argparse.Namespace) -> int:
    client = _build_client(dry_run=args.dry_run, env_file=args.env_file)
    bank_root = resolve_bank_root(Path(args.bank) if args.bank else None)
    manifest = load_bank_manifest(dataset_name=args.dataset_name, bank_root=bank_root)
    if not args.dry_run:
        client.create_dataset(args.dataset_name, description="mergeCraft eval bank")
        client.upsert_dataset_items(args.dataset_name, manifest.items)
    entry = append_control_log(
        _CONTROL_LOG,
        action="upload",
        dataset_name=args.dataset_name,
        item_count=len(manifest.items),
        dry_run=args.dry_run,
        details={"counts": manifest.counts},
    )
    print(  # noqa: T201 — CLI stdout JSON
        json.dumps({"control": entry.model_dump(mode="json"), "counts": manifest.counts}, indent=2)
    )
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    client = _build_client(dry_run=args.dry_run, env_file=args.env_file)
    bank_dir = Path(args.bank) if args.bank else DEFAULT_BANK_DIR
    baseline = Path(args.baseline) if args.baseline else None
    candidate_out = Path(args.out) if args.out else None
    result = run_bank_experiment(
        client,
        dataset_name=args.dataset_name,
        experiment_name=args.experiment_name,
        bank_dir=bank_dir,
        baseline_path=baseline,
        candidate_out=candidate_out,
        dry_run=args.dry_run,
        evaluator_version=args.evaluator_version,
    )
    append_control_log(
        _CONTROL_LOG,
        action="run",
        dataset_name=args.dataset_name,
        item_count=result["counts"]["total"],
        dry_run=args.dry_run,
        details={"experiment_name": args.experiment_name, "evaluation": result["evaluation"]},
    )
    print(json.dumps(result, indent=2, default=str))  # noqa: T201
    gate = result.get("gate")
    if gate is not None and not gate.get("passed", False):
        return 1
    return 0


def _cmd_gate(args: argparse.Namespace) -> int:
    baseline = BenchmarkResultSet.model_validate_json(
        Path(args.baseline).read_text(encoding="utf-8")
    )
    candidate = BenchmarkResultSet.model_validate_json(
        Path(args.candidate).read_text(encoding="utf-8")
    )
    report = exact_zero_regression_gate(baseline=baseline, candidate=candidate)
    append_control_log(
        _CONTROL_LOG,
        action="gate",
        dataset_name=args.dataset_name,
        item_count=len(baseline.case_results),
        dry_run=args.dry_run,
        details={"passed": report.passed, "regressions": report.regressions},
    )
    print(json.dumps(report.model_dump(mode="json"), indent=2))  # noqa: T201
    return 0 if report.passed else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="evals.langfuse_bank")
    parser.add_argument("--dry-run", action="store_true", help="Use in-memory client; skip writes")
    parser.add_argument("--env-file", type=Path, default=None, help="Dotenv file for Langfuse keys")
    sub = parser.add_subparsers(dest="command", required=True)

    upload = sub.add_parser("upload", help="Create dataset and upsert bank items")
    upload.add_argument("--dataset-name", default="mergecraft-eval-bank")
    upload.add_argument("--bank", default=None)
    upload.set_defaults(func=_cmd_upload)

    run = sub.add_parser("run", help="Run experiment over the bank")
    run.add_argument("--dataset-name", default="mergecraft-eval-bank")
    run.add_argument("--experiment-name", default="structural-replay")
    run.add_argument("--bank", default=None)
    run.add_argument("--baseline", default=None)
    run.add_argument(
        "--out", default=None, help="Write candidate result set here (never latest.json)"
    )
    run.add_argument("--evaluator-version", default="structural-replay/1")
    run.set_defaults(func=_cmd_run)

    gate = sub.add_parser("gate", help="Exact zero-regression gate on result sets")
    gate.add_argument("--baseline", required=True)
    gate.add_argument("--candidate", required=True)
    gate.add_argument("--dataset-name", default="mergecraft-eval-bank")
    gate.set_defaults(func=_cmd_gate)

    args = parser.parse_args(argv)
    code: int = args.func(args)
    return code


if __name__ == "__main__":
    sys.exit(main())
