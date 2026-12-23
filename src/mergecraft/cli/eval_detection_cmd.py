"""``mergecraft eval detection`` — live detection eval (off CI gate)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import typer

from mergecraft.cli.consoles import err_console as console
from mergecraft.cli.errors import cli_bail
from mergecraft.cli.exits import CLI_CONFIGURATION_EXIT_CODE, CLI_USAGE_EXIT_CODE
from mergecraft.cli.global_surface import emit_cli_json, wants_json_output
from mergecraft.evals.live_detection.compare import (
    CompareRefused,
    assert_single_learnings_change,
    compare_against_baseline,
)
from mergecraft.evals.live_detection.mining import MiningConfig, classify_pr, list_merged_prs
from mergecraft.evals.live_detection.results import write_run_results
from mergecraft.evals.live_detection.runner import (
    LiveRunRefused,
    RunConfig,
    estimate_cost,
    run_detection_eval,
)
from mergecraft.evals.live_detection.schema import (
    BugLocation,
    DetectionCaseKind,
    DetectionCaseRecord,
    case_file_for,
    dump_case_file,
)
from mergecraft.evals.live_detection.scoring import DetectionScoringReport
from mergecraft.evals.live_detection.split import split_cases
from mergecraft.evals.live_detection.storage import DEFAULT_CASES_DIR, list_detection_cases

detection_app = typer.Typer(
    help="Live detection eval: mine cases, replay at merge, score and compare (off CI gate).",
    no_args_is_help=True,
)


def register_detection_command(app: typer.Typer) -> None:
    app.add_typer(detection_app, name="detection")


@detection_app.command("add-case")
def add_case_cmd(
    ctx: typer.Context,
    case_id: str = typer.Option(..., "--id"),
    kind: str = typer.Option(..., "--kind", help="bug or clean"),
    repo: str = typer.Option(..., "--repo"),
    pr_number: int = typer.Option(..., "--pr"),
    merge_sha: str = typer.Option(..., "--merge-sha"),
    fix_sha: str | None = typer.Option(None, "--fix-sha"),
    bug_path: str | None = typer.Option(None, "--bug-path"),
    bug_start: int | None = typer.Option(None, "--bug-start-line"),
    bug_end: int | None = typer.Option(None, "--bug-end-line"),
    cases_dir: Path = typer.Option(DEFAULT_CASES_DIR, "--cases-dir"),
    notes: str = typer.Option("", "--notes"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Record one detection case (``human_confirmed`` stays false)."""
    if kind not in ("bug", "clean"):
        cli_bail("--kind must be bug or clean", code=CLI_USAGE_EXIT_CODE)
    case_kind: DetectionCaseKind = "bug" if kind == "bug" else "clean"
    locations: list[BugLocation] = []
    if case_kind == "bug":
        if not fix_sha or bug_path is None or bug_start is None or bug_end is None:
            cli_bail("bug cases require --fix-sha and --bug-path/--bug-start-line/--bug-end-line")
        locations = [
            BugLocation(path=bug_path, start_line=bug_start, end_line=bug_end),
        ]
    case = DetectionCaseRecord(
        case_id=case_id,
        kind=case_kind,
        repo=repo,
        pr_number=pr_number,
        merge_sha=merge_sha,
        fix_or_revert_sha=fix_sha,
        locations=locations,
        human_confirmed=False,
        mined_at=datetime.now(UTC).isoformat(),
        notes=notes,
    )
    path = case_file_for(case_id, cases_dir)
    dump_case_file(case, path)
    if wants_json_output(ctx, json_flag=json_output):
        emit_cli_json({"accepted": True, "path": str(path)})
    else:
        console.print(f"detection case written: {path}")


@detection_app.command("mine")
def mine_cmd(
    ctx: typer.Context,
    repo: str = typer.Option("alexhawat/mergeCraft", "--repo"),
    repo_root: Path = typer.Option(Path("."), "--repo-root", exists=True, file_okay=False),
    limit: int = typer.Option(40, "--limit", min=1),
    window_days: int = typer.Option(30, "--window-days", min=1),
    cases_dir: Path = typer.Option(DEFAULT_CASES_DIR, "--cases-dir"),
    max_write: int | None = typer.Option(
        None,
        "--max-write",
        help="Stop after writing this many new cases (default: no cap).",
    ),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Mine bug and clean detection cases from merged PR history."""
    cfg = MiningConfig(window_days=window_days, repo=repo)
    snapshots = list_merged_prs(repo_root, repo=cfg.repo, limit=limit)
    written: list[str] = []
    skipped = 0
    for pr in snapshots:
        case = classify_pr(repo_root, pr, window_days=cfg.window_days)
        if case is None:
            skipped += 1
            continue
        out = case_file_for(case.case_id, cases_dir)
        if out.is_file():
            skipped += 1
            continue
        dump_case_file(case, out)
        written.append(case.case_id)
        if max_write is not None and len(written) >= max_write:
            break
    payload = {"written": written, "skipped": skipped, "cases_dir": str(cases_dir)}
    if wants_json_output(ctx, json_flag=json_output):
        emit_cli_json(payload)
    else:
        console.print(f"mined {len(written)} case(s); skipped {skipped}")
        for cid in written:
            console.print(f"  {cid}")


@detection_app.command("run")
def run_cmd(
    ctx: typer.Context,
    cases_dir: Path = typer.Option(DEFAULT_CASES_DIR, "--cases-dir"),
    stub_dir: Path = typer.Option(Path("evals/live_detection/stub"), "--stub-dir"),
    source_repo: Path = typer.Option(Path("."), "--source-repo", exists=True, file_okay=False),
    repeats: int = typer.Option(3, "--repeats", min=1),
    line_slack: int = typer.Option(3, "--line-slack", min=0),
    results_dir: Path = typer.Option(Path("evals/results"), "--results-dir"),
    include_holdout: bool = typer.Option(False, "--include-holdout"),
    live: bool = typer.Option(
        False,
        "--live",
        help="Live detection is not available in this build; --live always refuses.",
    ),
    assume_yes: bool = typer.Option(False, "--yes"),
    model_pin: str = typer.Option("stub/no-model", "--model-pin"),
    config_pin: str = typer.Option("default/offline-stub", "--config-pin"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Replay detection cases (stub by default) and write scored results."""
    cases = list_detection_cases(cases_dir)
    if not cases:
        cli_bail(f"no cases under {cases_dir}")
    cost = estimate_cost(cases, repeats=repeats)
    if not wants_json_output(ctx, json_flag=json_output):
        console.print(f"cost estimate (live): {cost.format_human()}")
    if live and not assume_yes:
        cli_bail(
            "refusing live run without --yes after reviewing the cost estimate",
            code=CLI_USAGE_EXIT_CODE,
        )
    config = RunConfig(
        cases_dir=cases_dir,
        stub_dir=stub_dir,
        source_repo=source_repo,
        repeats=repeats,
        line_slack=line_slack,
        include_holdout=include_holdout,
        model_pin=model_pin,
        config_pin=config_pin,
        live=live,
    )
    try:
        report = run_detection_eval(config, assume_yes=assume_yes)
    except LiveRunRefused as exc:
        cli_bail(str(exc), code=CLI_CONFIGURATION_EXIT_CODE)
    json_path, md_path = write_run_results(
        report,
        results_dir=results_dir,
        extra={"cost_estimate": cost.format_human(), "live": live},
    )
    if wants_json_output(ctx, json_flag=json_output):
        emit_cli_json(
            {
                "recall": report.recall,
                "clean_fp_rate": report.clean_fp_rate,
                "false_positives_on_clean": report.false_positives_on_clean,
                "confirmed_cases": report.confirmed_cases,
                "unconfirmed_cases": report.unconfirmed_cases,
                "json_path": str(json_path),
                "markdown_path": str(md_path),
            }
        )
    else:
        recall_text = "no data" if report.recall is None else f"{report.recall:.3f}"
        fp_text = "no data" if report.clean_fp_rate is None else f"{report.clean_fp_rate:.3f}"
        console.print(f"recall={recall_text} clean_fp_rate={fp_text}")
        console.print(f"results: {json_path}")
        console.print(f"summary: {md_path}")


@detection_app.command("compare")
def compare_cmd(
    ctx: typer.Context,
    baseline_json: Path = typer.Option(..., "--baseline-json", exists=True),
    candidate_json: Path = typer.Option(..., "--candidate-json", exists=True),
    baseline_learnings: Path = typer.Option(..., "--baseline-learnings", exists=True),
    candidate_learnings: Path = typer.Option(..., "--candidate-learnings", exists=True),
    duplicate_baseline_json: Path | None = typer.Option(
        None,
        "--duplicate-baseline-json",
        exists=True,
        help="Second unchanged baseline run for noise floor measurement.",
    ),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Accept at most one learnings change when recall beats the noise floor."""
    try:
        assert_single_learnings_change(baseline_learnings, candidate_learnings)
    except CompareRefused as exc:
        cli_bail(str(exc), code=CLI_USAGE_EXIT_CODE)

    def _load_report(path: Path) -> DetectionScoringReport:
        payload = json.loads(path.read_text(encoding="utf-8"))
        report = payload.get("report", payload)

        def _optional_float(value: object) -> float | None:
            return None if value is None else float(str(value))

        def _optional_interval(value: object) -> tuple[float, float] | None:
            if value is None:
                return None
            if not isinstance(value, (list, tuple)) or len(value) != 2:
                raise ValueError("a report interval must hold two numbers")
            return (float(value[0]), float(value[1]))

        def _empty() -> DetectionScoringReport:
            return DetectionScoringReport(
                mode=str(report.get("mode", "stub")),
                line_slack=int(report.get("line_slack", 3)),
                repeats=int(report.get("repeats", 1)),
                per_repeat=(),
                recall=_optional_float(report.get("recall")),
                recall_wilson_95=_optional_interval(report.get("recall_wilson_95")),
                clean_fp_rate=_optional_float(report.get("clean_fp_rate")),
                clean_fp_bootstrap_95=_optional_interval(report.get("clean_fp_bootstrap_95")),
                false_positives_on_clean=int(report.get("false_positives_on_clean", 0)),
                recall_run_stdev=_optional_float(report.get("recall_run_stdev")),
                model_pin=str(report.get("model_pin", "")),
                config_pin=str(report.get("config_pin", "")),
                confirmed_cases=int(report.get("confirmed_cases", 0)),
                unconfirmed_cases=int(report.get("unconfirmed_cases", 0)),
            )

        return _empty()

    baseline_runs = [_load_report(baseline_json)]
    if duplicate_baseline_json is not None:
        baseline_runs.append(_load_report(duplicate_baseline_json))
    if len(baseline_runs) < 2:
        cli_bail(
            "pass --duplicate-baseline-json to measure the noise floor", code=CLI_USAGE_EXIT_CODE
        )
    candidate = _load_report(candidate_json)
    verdict = compare_against_baseline(baseline_runs=baseline_runs, candidate=candidate)
    if wants_json_output(ctx, json_flag=json_output):
        emit_cli_json(
            {
                "accepted": verdict.accepted,
                "reason": verdict.reason,
                "noise_floor": {
                    "recall_stdev": verdict.noise_floor.recall_stdev,
                    "clean_fp_stdev": verdict.noise_floor.clean_fp_stdev,
                },
            }
        )
    else:
        label = "accepted" if verdict.accepted else "rejected"
        console.print(f"compare {label}: {verdict.reason}")


@detection_app.command("split")
def split_cmd(
    ctx: typer.Context,
    cases_dir: Path = typer.Option(DEFAULT_CASES_DIR, "--cases-dir"),
    seed: int = typer.Option(1379, "--seed"),
    holdout_fraction: float = typer.Option(1.0 / 3.0, "--holdout-fraction"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Show the deterministic train/holdout partition."""
    split = split_cases(
        list_detection_cases(cases_dir), seed=seed, holdout_fraction=holdout_fraction
    )
    if wants_json_output(ctx, json_flag=json_output):
        emit_cli_json(
            {
                "seed": split.seed,
                "holdout_fraction": split.holdout_fraction,
                "train_ids": list(split.train_ids),
                "holdout_ids": list(split.holdout_ids),
            }
        )
    else:
        console.print(f"train ({len(split.train_ids)}): {', '.join(split.train_ids)}")
        console.print(f"holdout ({len(split.holdout_ids)}): {', '.join(split.holdout_ids)}")
