"""CLI harness: replay (fixture outputs) and live (offline diff review)."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from pydantic_evals import Case, Dataset

from evals.labeled_pr_accuracy.evaluators import F1Evaluator, PrecisionEvaluator, RecallEvaluator
from evals.labeled_pr_accuracy.schema import CorpusManifest, LabeledCase, load_corpus, replay_dir
from evals.labeled_pr_accuracy.scoring import (
    SuiteMetrics,
    aggregate_suite,
    reported_rows_to_findings,
    score_labeled_case,
)
from mergecraft.evals.scoring import ScoreReport
from mergecraft.utils.agent_resolve import has_credentials_for_slug

DEFAULT_MODEL_ENV = "MERGECRAFT_LABELED_EVAL_MODEL"
DEFAULT_MODEL = "gpt-4.1-mini"


def _maybe_configure_logfire() -> None:
    token = os.environ.get("LOGFIRE_TOKEN", "").strip()
    if not token:
        return
    try:
        import logfire
    except ImportError:
        return
    logfire.configure(
        token=token,
        send_to_logfire="if-token-present",
        advanced=logfire.AdvancedOptions(base_url="https://logfire-eu.pydantic.dev"),
    )


def _load_replay_findings(case_id: str) -> list[dict[str, Any]]:
    path = replay_dir() / f"{case_id}.json"
    if not path.is_file():
        msg = f"missing replay fixture for case {case_id!r}: {path}"
        raise FileNotFoundError(msg)
    payload = json.loads(path.read_text(encoding="utf-8"))
    rows = payload.get("findings", []) if isinstance(payload, dict) else []
    return [row for row in rows if isinstance(row, dict)]


def _materialize_case_workspace(case: LabeledCase, root: Path) -> Path:
    root_resolved = root.resolve()
    for file_ctx in case.files:
        target = (root / file_ctx.path).resolve()
        if root_resolved not in target.parents and target != root_resolved:
            msg = f"refusing to write outside workspace: {file_ctx.path!r}"
            raise ValueError(msg)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(file_ctx.content, encoding="utf-8")
    diff_path = root / "case.diff"
    diff_path.write_text(case.diff, encoding="utf-8")
    return diff_path


def _score_corpus(
    corpus: CorpusManifest,
    *,
    mode: str,
    findings_for_case: dict[str, list[dict[str, Any]]],
    pipeline_test_only: bool,
    slack: int | None = None,
) -> SuiteMetrics:
    line_slack = corpus.default_line_slack if slack is None else slack
    per_case: list[tuple[str, ScoreReport]] = []
    for case in corpus.cases:
        rows = findings_for_case.get(case.id, [])
        findings = reported_rows_to_findings(rows)
        report = score_labeled_case(case, findings, slack=line_slack)
        per_case.append((case.id, report))
    return aggregate_suite(per_case, mode=mode, pipeline_test_only=pipeline_test_only)


def collect_replay_findings(corpus: CorpusManifest) -> dict[str, list[dict[str, Any]]]:
    return {case.id: _load_replay_findings(case.id) for case in corpus.cases}


def run_replay(corpus: CorpusManifest, *, slack: int | None = None) -> SuiteMetrics:
    findings_by_case = collect_replay_findings(corpus)
    return _score_corpus(
        corpus,
        mode="replay",
        findings_for_case=findings_by_case,
        pipeline_test_only=True,
        slack=slack,
    )


async def _live_review_case(case: LabeledCase, *, model: str) -> list[dict[str, Any]]:
    from mergecraft.offline_review import run_offline_diff_review

    with tempfile.TemporaryDirectory(prefix="mergecraft-labeled-eval-") as tmp:
        scratch = Path(tmp)
        diff_path = _materialize_case_workspace(case, scratch)
        json_path = scratch / "findings.json"
        result = await run_offline_diff_review(
            cwd=scratch,
            diff_file=diff_path,
            model=model,
            json_path=json_path,
            dry_run=False,
        )
        if not result.success:
            msg = f"{case.id}: live review failed: {result.error or 'unknown error'}"
            raise RuntimeError(msg)
        if not json_path.is_file():
            return []
        payload = json.loads(json_path.read_text(encoding="utf-8"))
        rows = payload.get("findings", []) if isinstance(payload, dict) else []
        return [row for row in rows if isinstance(row, dict)]


def collect_live_findings(corpus: CorpusManifest, *, model: str) -> dict[str, list[dict[str, Any]]]:
    findings_by_case: dict[str, list[dict[str, Any]]] = {}
    for case in corpus.cases:
        findings_by_case[case.id] = asyncio.run(_live_review_case(case, model=model))
    return findings_by_case


def run_live(corpus: CorpusManifest, *, model: str, slack: int | None = None) -> SuiteMetrics:
    if not has_credentials_for_slug(model):
        sys.stderr.write(
            f"SKIP: no credentials for model {model!r}. "
            f"Set a provider API key (e.g. OPENAI_API_KEY) and optional {DEFAULT_MODEL_ENV}.\n"
        )
        raise SystemExit(0)
    findings_by_case = collect_live_findings(corpus, model=model)
    return _score_corpus(
        corpus,
        mode="live",
        findings_for_case=findings_by_case,
        pipeline_test_only=False,
        slack=slack,
    )


def _print_metrics(metrics: SuiteMetrics) -> None:
    label = "pipeline test (recorded outputs)" if metrics.pipeline_test_only else "live reviewer"
    lines = [
        f"labeled PR accuracy — mode={metrics.mode} ({label})",
        f"cases={metrics.total_cases}",
        f"precision={metrics.precision:.4f} recall={metrics.recall:.4f} f1={metrics.f1:.4f}",
    ]
    if metrics.severity_agreement is not None:
        lines.append(f"severity_agreement={metrics.severity_agreement:.4f}")
    lines.append(
        f"clean_case_fp_rate={metrics.clean_case_fp_rate:.4f} "
        f"false_positives_on_clean={metrics.false_positives_on_clean}"
    )
    if metrics.pipeline_test_only:
        lines.append(
            "(replay metrics validate the scoring pipeline only — not real reviewer accuracy)"
        )
    sys.stdout.write("\n".join(lines) + "\n")


def _case_metrics(
    case: LabeledCase,
    findings_by_case: dict[str, list[dict[str, Any]]],
    *,
    slack: int,
) -> dict[str, float]:
    rows = findings_by_case.get(case.id, [])
    findings = reported_rows_to_findings(rows)
    report = score_labeled_case(case, findings, slack=slack)
    return {
        "recall": float(report.recall),
        "precision": float(report.precision),
        "f1": float(report.f1),
    }


def _run_pydantic_eval(
    corpus: CorpusManifest,
    findings_by_case: dict[str, list[dict[str, Any]]],
    *,
    slack: int,
) -> None:
    cases = [
        Case(name=row.id, inputs=row.id, metadata={"title": row.title, "clean": row.clean})
        for row in corpus.cases
    ]
    dataset = Dataset(
        name="labeled_pr_accuracy",
        cases=cases,
        evaluators=[RecallEvaluator(), PrecisionEvaluator(), F1Evaluator()],
    )
    case_by_id = {row.id: row for row in corpus.cases}

    def _task(case_id: str) -> dict[str, float]:
        case = case_by_id[case_id]
        return _case_metrics(case, findings_by_case, slack=slack)

    dataset.evaluate_sync(_task)


def main(argv: list[str] | None = None) -> int:
    _maybe_configure_logfire()
    parser = argparse.ArgumentParser(description="Labeled PR review accuracy eval harness")
    parser.add_argument("mode", choices=("replay", "live"))
    parser.add_argument("--corpus", type=Path, default=None, help="Path to corpus.yaml")
    parser.add_argument("--slack", type=int, default=None, help="Line slack override")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable summary")
    args = parser.parse_args(argv)

    corpus = load_corpus(args.corpus)

    slack = args.slack if args.slack is not None else corpus.default_line_slack
    if args.mode == "replay":
        findings_by_case = collect_replay_findings(corpus)
        metrics = _score_corpus(
            corpus,
            mode="replay",
            findings_for_case=findings_by_case,
            pipeline_test_only=True,
            slack=slack,
        )
    else:
        model = os.environ.get(DEFAULT_MODEL_ENV, DEFAULT_MODEL).strip() or DEFAULT_MODEL
        if not has_credentials_for_slug(model):
            sys.stderr.write(
                f"SKIP: no credentials for model {model!r}. "
                f"Set a provider API key (e.g. OPENAI_API_KEY) and optional {DEFAULT_MODEL_ENV}.\n"
            )
            raise SystemExit(0)
        findings_by_case = collect_live_findings(corpus, model=model)
        metrics = _score_corpus(
            corpus,
            mode="live",
            findings_for_case=findings_by_case,
            pipeline_test_only=False,
            slack=slack,
        )

    if args.json:
        sys.stdout.write(
            json.dumps(
                {
                    "mode": metrics.mode,
                    "pipeline_test_only": metrics.pipeline_test_only,
                    "total_cases": metrics.total_cases,
                    "precision": metrics.precision,
                    "recall": metrics.recall,
                    "f1": metrics.f1,
                    "severity_agreement": metrics.severity_agreement,
                    "clean_case_fp_rate": metrics.clean_case_fp_rate,
                    "false_positives_on_clean": metrics.false_positives_on_clean,
                },
                indent=2,
            )
            + "\n"
        )
    else:
        _print_metrics(metrics)

    _run_pydantic_eval(corpus, findings_by_case, slack=slack)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
