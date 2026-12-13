"""``mergecraft eval gate`` — structural bank integrity and release regression checks."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import typer

from mergecraft.cli.consoles import err_console as console
from mergecraft.cli.errors import cli_bail
from mergecraft.cli.eval_cli_output import default_permanent_dir
from mergecraft.cli.exits import CLI_CONFIGURATION_EXIT_CODE
from mergecraft.cli.global_surface import emit_cli_json, wants_json_output
from mergecraft.evals import permanent_test_path
from mergecraft.evals.adversarial_corpora import eval_adversarial_gate
from mergecraft.evals.gate import (
    DEFAULT_GATE_TOLERANCE,
    StructuralReplayGateReport,
    eval_gate,
    eval_structural_replay_gate,
    format_delta_value,
    format_pr_gate_summary,
    format_structural_replay_gate_summary,
    load_result_set,
)
from mergecraft.evals.release import check_published_detection
from mergecraft.evals.store import (
    CASE_FILE_SUFFIX,
    DEFAULT_BANK_DIR,
    load_case,
)
from mergecraft.utils.step_summary import append_step_summary


def _bank_dir(bank: Path | None) -> Path:
    # Only the default bank may be absent (the empty-bank pass); an explicit
    # --bank that does not exist is a typo, not an empty bank.
    if bank is not None and not bank.is_dir():
        cli_bail(f"eval bank {bank} does not exist")
    return bank if bank is not None else DEFAULT_BANK_DIR


def register_gate_command(app: typer.Typer) -> None:
    """Attach the ``gate`` subcommand to the eval Typer app."""

    @app.command("gate")
    def gate(
        ctx: typer.Context,
        bank: Path | None = typer.Option(
            None,
            "--bank",
            help="Bank directory (default: evals/cases/).",
        ),
        require_promoted: bool = typer.Option(
            False,
            "--require-promoted",
            help="Also fail when a case has no permanent test (default: warn only).",
        ),
        baseline: Path | None = typer.Option(
            None,
            "--baseline",
            help="Baseline benchmark result set (JSON) for the release regression gate.",
        ),
        candidate: Path | None = typer.Option(
            None,
            "--candidate",
            help="Candidate benchmark result set (JSON) for the release regression gate.",
        ),
        tolerance: float = typer.Option(
            DEFAULT_GATE_TOLERANCE,
            "--tolerance",
            help=(
                "Declared tolerance band for the live-detection and convergence "
                "metrics; structural replay is deterministic and always exact."
            ),
        ),
        structural_zero_regression: bool = typer.Option(
            False,
            "--structural-zero-regression",
            help=(
                "Compare structural replay by case id: every baseline-passing "
                "case must still pass; no percentage tolerance."
            ),
        ),
        require_halves: bool = typer.Option(
            False,
            "--require-halves",
            help=(
                "Fail when the candidate drops a result-set half the baseline "
                "carries (release mode); the PR check keeps the skip."
            ),
        ),
        require_published_detection: Path | None = typer.Option(
            None,
            "--require-published-detection",
            help=(
                "Fail unless this campaign results directory holds a publishable "
                "live detection result (summary, three complete runs per provider, "
                "release-bar counts, not synthetic)."
            ),
        ),
        published_manifest_root: Path | None = typer.Option(
            None,
            "--published-manifest-root",
            help=(
                "Directory holding the sealed campaign inputs (manifest, cases, "
                "label sets, resolution) for --require-published-detection; "
                "defaults to the results directory itself."
            ),
        ),
        json_output: bool = typer.Option(
            False,
            "--json",
            help="Emit the result as JSON.",
        ),
    ) -> None:
        """Check the eval bank's integrity and adversarial corpora — the CI-safe half.

        This gate is **structural, not behavioural**. It proves every durable case
        still parses against the current schema and provenance model, that ids are
        unique, and (optionally) that each case has been promoted into a permanent
        test. It deliberately does **not** replay verdicts: that is ``mergecraft eval replay-bank``,
        which recomputes each case's decision from its recorded findings (no live agent
        run) and which CI runs separately.

        It also runs the **adversarial corpora** gate (prompt injection, malicious
        repository, malicious ticket/comment). A regression there blocks the
        release; those corpora are not the human/reference bank and do not
        publish precision/recall numbers.

        The behavioural regression signal is ``mergecraft eval promote``: a promoted
        case becomes a permanent pytest that ``make test`` already runs. This gate's
        job is to stop the bank itself from silently rotting in the meantime.

        An empty bank passes with a notice, so the target can be wired into CI now
        and grow teeth as cases accumulate.

        With ``--baseline`` and ``--candidate`` (both required together) the
        command also runs the **release regression gate**: the candidate
        result set is compared against the published baseline with the declared
        ``--tolerance`` band via ``mergecraft.evals.gate.eval_gate`` — a metric
        that regresses beyond the band fails the release, noise inside it passes.

        ``--require-halves`` (release mode) additionally fails when the
        candidate drops a half the baseline carries (e.g. its detection join);
        without it the absent half is skipped, which is what the PR check wants
        because its candidate never carries detection.

        ``--require-published-detection`` adds the release bar for the live
        detection campaign: the named directory's summary, manifest, two-rater
        label receipt and run result sets must validate, every input hash must
        match, each provider must have three complete runs, the case counts must
        reach the bar, and no input may be synthetic. Without the flag the gate
        behaves exactly as before.
        """
        if (baseline is None) != (candidate is None):
            cli_bail("--baseline and --candidate must be given together")

        if published_manifest_root is not None and require_published_detection is None:
            cli_bail("--published-manifest-root requires --require-published-detection")
        if require_published_detection is not None:
            published = check_published_detection(
                require_published_detection, manifest_root=published_manifest_root
            )
            if not published.passed:
                cli_bail(published.reason)
            if not wants_json_output(ctx, json_flag=json_output):
                console.print(f"published detection: {published.reason}")

        gate_report = None
        structural_gate_report: StructuralReplayGateReport | None = None
        if baseline is not None and candidate is not None:
            loaded_baseline = load_result_set(baseline)
            loaded_candidate = load_result_set(candidate)
            if structural_zero_regression:
                structural_gate_report = eval_structural_replay_gate(
                    candidate=loaded_candidate,
                    baseline=loaded_baseline,
                )
                append_step_summary(
                    format_structural_replay_gate_summary(structural_gate_report)
                )
                if require_halves and loaded_baseline.detection is not None:
                    half_check = eval_gate(
                        candidate=loaded_candidate,
                        baseline=loaded_baseline,
                        tolerance=tolerance,
                        require_halves=True,
                    )
                    if not half_check.passed:
                        structural_gate_report = structural_gate_report.model_copy(
                            update={"passed": False}
                        )
            else:
                gate_report = eval_gate(
                    candidate=loaded_candidate,
                    baseline=loaded_baseline,
                    tolerance=tolerance,
                    require_halves=require_halves,
                )
                append_step_summary(format_pr_gate_summary(gate_report))

        bank_dir = _bank_dir(bank)
        permanent_dir = default_permanent_dir()
        adversarial_report = eval_adversarial_gate(bank=bank_dir)

        if not bank_dir.is_dir():
            if wants_json_output(ctx, json_flag=json_output):
                emit_cli_json(
                    {
                        "status": "empty",
                        "bank": str(bank_dir),
                        "cases": 0,
                        "adversarial_gate": adversarial_report.model_dump(mode="json"),
                    }
                )
            else:
                console.print(f"[yellow]eval bank {bank_dir} does not exist yet[/yellow]")
            structural_failed = (
                structural_gate_report is not None and not structural_gate_report.passed
            )
            if (
                (gate_report is not None and not gate_report.passed)
                or structural_failed
                or not adversarial_report.passed
            ):
                raise typer.Exit(code=CLI_CONFIGURATION_EXIT_CODE)
            return

        paths = sorted(bank_dir.glob(f"*{CASE_FILE_SUFFIX}"))
        broken: list[dict[str, str]] = []
        seen: dict[str, str] = {}
        duplicates: list[dict[str, str]] = []
        unpromoted: list[str] = []

        for path in paths:
            try:
                case = load_case(path)
            except Exception as exc:  # any parse failure is itself the finding
                broken.append({"path": str(path), "error": str(exc)})
                continue
            if case.id in seen:
                duplicates.append({"id": case.id, "path": str(path), "first": seen[case.id]})
            else:
                seen[case.id] = str(path)
            if not permanent_test_path(permanent_dir, case.id).is_file():
                unpromoted.append(case.id)

        gate_failed = gate_report is not None and not gate_report.passed
        if structural_gate_report is not None and not structural_gate_report.passed:
            gate_failed = True

        failures = len(broken) + len(duplicates)
        if require_promoted:
            failures += len(unpromoted)
        if gate_failed:
            failures += 1
        if not adversarial_report.passed:
            failures += 1

        if wants_json_output(ctx, json_flag=json_output):
            payload: dict[str, Any] = {
                "status": "fail" if failures else "pass",
                "bank": str(bank_dir),
                "cases": len(paths),
                "loaded": len(seen),
                "broken": broken,
                "duplicates": duplicates,
                "unpromoted": unpromoted,
                "adversarial_gate": adversarial_report.model_dump(mode="json"),
            }
            if gate_report is not None:
                payload["regression_gate"] = gate_report.model_dump(mode="json")
            if structural_gate_report is not None:
                payload["structural_replay_gate"] = structural_gate_report.model_dump(
                    mode="json"
                )
            emit_cli_json(payload)
        else:
            console.print(f"eval bank: {bank_dir}")
            console.print(f"  cases    : {len(paths)}")
            console.print(f"  loaded   : {len(seen)}")
            for row in broken:
                console.print(f"  [red]unparsable[/red]: {row['path']} — {row['error']}")
            for row in duplicates:
                console.print(
                    f"  [red]duplicate id[/red]: {row['id']} in {row['path']} "
                    f"(first seen {row['first']})"
                )
            if unpromoted:
                colour = "red" if require_promoted else "yellow"
                console.print(f"  [{colour}]not promoted[/{colour}]: {', '.join(unpromoted)}")
            console.print(
                "adversarial corpora gate: "
                + ("[green]passed[/green]" if adversarial_report.passed else "[red]failed[/red]")
            )
            if structural_gate_report is not None:
                summary = (
                    "[green]passed[/green]"
                    if structural_gate_report.passed
                    else "[red]failed[/red]"
                )
                console.print(f"structural replay gate (zero regression): {summary}")
                console.print(
                    f"  baseline cases: {structural_gate_report.cases_total_baseline} "
                    f"({structural_gate_report.baseline_passing} passed on baseline)"
                )
                console.print(
                    f"  candidate cases: {structural_gate_report.cases_total_candidate}"
                )
                console.print(f"  regressions: {len(structural_gate_report.regressions)}")
                for case_id in structural_gate_report.regressions:
                    console.print(f"    - {case_id}")
                if structural_gate_report.missing:
                    console.print(f"  missing: {len(structural_gate_report.missing)}")
                    for case_id in structural_gate_report.missing:
                        console.print(f"    - {case_id}")
                if structural_gate_report.fixes:
                    console.print(
                        "  fixes: "
                        + ", ".join(structural_gate_report.fixes)
                        + " (refresh baseline when intentional)"
                    )
            elif gate_report is not None:
                console.print(
                    f"release regression gate (tolerance {gate_report.tolerance:.2%}): "
                    + ("[green]passed[/green]" if gate_report.passed else "[red]failed[/red]")
                )
                for delta in gate_report.deltas:
                    marker = " [red]REGRESSED[/red]" if delta.regressed else ""
                    console.print(
                        f"  {delta.metric}: {format_delta_value(delta, delta.baseline)} → "
                        f"{format_delta_value(delta, delta.candidate)} "
                        f"(Δ {format_delta_value(delta, delta.delta, signed=True)}){marker}"
                    )
            if not paths:
                console.print(
                    "  [yellow]bank is empty — the gate passes, but it is not yet "
                    "measuring anything[/yellow]"
                )
            elif failures == 0:
                console.print("  [green]bank is healthy[/green]")

        if failures:
            raise typer.Exit(code=CLI_CONFIGURATION_EXIT_CODE)


__all__ = ["register_gate_command"]
