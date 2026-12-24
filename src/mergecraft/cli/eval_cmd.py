"""``mergecraft eval`` — file-backed Failure Memory and Eval Bank (#51).

The CLI is the **I/O shell** around the pure store at
``mergecraft.evals.store``. It owns the prompt for the ``add`` flow,
the file walking for ``list``, and the deterministic ``replay`` rule.
The replay engine itself is a pure function the caller can drive from
tests; the CLI hands the rule the verdict the running code produced.

Subcommands:

- ``add`` — capture a new case from a merge-evidence packet.
- ``list`` — list cases, with optional filters and JSON output.
- ``replay`` — re-run a case and report the diff vs. the recorded
  expected decision.

The bank is **local** (D13) — no database, no hosted service. The
default path is the ``evals/cases/`` directory that PR #54 first
scaffolded; the CLI accepts an override so tests can use a tmpdir.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import typer
from pydantic import ValidationError

from mergecraft.agents.resolution.chain import resolve_effective_model_slug
from mergecraft.agents.resolution.runtime import resolve_model
from mergecraft.cli.consoles import err_console as console
from mergecraft.cli.errors import cli_bail
from mergecraft.cli.eval_cli_output import (
    case_to_json,
    default_permanent_dir,
    format_diff_human,
    format_diff_json,
    format_human,
    read_json_or_jsonl,
    replay_inputs_from_packet,
)
from mergecraft.cli.eval_detection_cmd import register_detection_command
from mergecraft.cli.eval_gate_cmd import register_gate_command
from mergecraft.cli.exits import (
    CLI_CONFIGURATION_EXIT_CODE,
    CLI_FAILED_EXIT_CODE,
    CLI_USAGE_EXIT_CODE,
)
from mergecraft.cli.global_surface import emit_cli_json, wants_json_output
from mergecraft.cli.typer_group import mergecraft_typer
from mergecraft.config import load_repo_settings
from mergecraft.evals import (
    CASE_FILE_SUFFIX,
    DEFAULT_BANK_DIR,
    Case,
    add_case,
    list_cases,
    load_case,
    replay_case,
    write_permanent_test,
)
from mergecraft.evals.adjudication import (
    AdjudicatorKind,
    AdjudicatorNotApproved,
    SelfAdjudicationRefused,
    adjudicate_label,
    provenance_for,
)
from mergecraft.evals.benchmark import (
    DEFAULT_BENCHMARK_PROVIDERS,
    DEFAULT_RESULTS_DIR,
    replay_bank,
    write_result_set,
)
from mergecraft.evals.convergence_benchmark import replay_convergence
from mergecraft.evals.corpora import CorpusCase
from mergecraft.evals.judge_calibration import load_and_evaluate
from mergecraft.evals.live_run import (
    DEFAULT_DETECTION_CORPUS_DIR,
    ReviewBudget,
    run_full_benchmark,
)
from mergecraft.evals.publication import build_publication, write_publication
from mergecraft.evals.scoring import (
    DEFAULT_LINE_SLACK,
    format_report,
    load_baseline_issues,
    load_reported_findings,
    score_findings,
)
from mergecraft.evals.store import CATEGORY_REJECTED, CATEGORY_REVERTED, FAILURE_CATEGORIES
from mergecraft.evals.trajectory_scoring import (
    DEFAULT_TRAJECTORY_PROTOCOL_PATH,
    TrajectoryScoreReport,
    compare_trajectory_report,
    load_trajectory_label_sets,
    load_trajectory_protocol,
    score_trajectory_labels,
)
from mergecraft.models import get_model_provider
from mergecraft.utils.learnings import LearningProvenance

app = mergecraft_typer(
    help=(
        "Manage the file-backed Failure Memory and Eval Bank. "
        "Cases live under evals/cases/ by default."
    ),
    no_args_is_help=True,
)

register_gate_command(app)
register_detection_command(app)


# ── helpers ────────────────────────────────────────────────────────────


def _bank_dir(bank: Path | None) -> Path:
    """Return the resolved bank directory (default = ``evals/cases/``)."""
    return bank if bank is not None else DEFAULT_BANK_DIR


def _existing_bank_dir(bank: Path | None) -> Path:
    """Like :func:`_bank_dir`, but an explicit ``--bank`` must exist (read commands)."""
    if bank is not None and not bank.is_dir():
        cli_bail(f"eval bank {bank} does not exist")
    return _bank_dir(bank)


def _case_path(bank_dir: Path, case_id: str) -> Path:
    """Return the on-disk path for ``case_id`` under ``bank_dir``."""
    if not case_id or not case_id.replace("-", "").replace("_", "").replace(".", "").isalnum():
        cli_bail(f"invalid case id: {case_id!r}")
    return bank_dir / f"{case_id}{CASE_FILE_SUFFIX}"


def _atomic_write_text(path: Path, text: str) -> None:
    """Replace *path* atomically, preserving an existing file's mode."""
    mode = path.stat().st_mode & 0o777 if path.is_file() else None
    tmp_fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            tmp_path.chmod(mode)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _validate_adjudication_candidate(
    rendered: str,
    *,
    was_jsonl: bool,
    is_corpus_object: bool,
) -> None:
    """Decode and validate the complete candidate before replacing the source."""

    def validate_baseline_rows(rows: list[Any]) -> None:
        if not rows or any(not isinstance(row, dict) for row in rows):
            raise ValueError("baseline rows must all be objects")
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("baseline rows must all be objects")
            if not str(row.get("id") or row.get("cluster_id") or "").strip():
                raise ValueError("baseline rows must have a non-empty id")
            if not str(row.get("path") or "").strip():
                raise ValueError("baseline rows must have a non-empty path")
        parsed = load_baseline_issues(rows)
        if len(parsed) != len(rows):
            raise ValueError("not every baseline row could be validated")
        if any(not issue.id.strip() or not issue.path.strip() for issue in parsed):
            raise ValueError("baseline row anchors must remain non-empty after normalization")

    if was_jsonl:
        rows = [
            json.loads(line)
            for line in rendered.splitlines()
            if line.strip() and not line.lstrip().startswith("//")
        ]
        validate_baseline_rows(rows)
        return

    payload = json.loads(rendered)
    if is_corpus_object:
        CorpusCase.model_validate(payload)
        return
    if isinstance(payload, dict) and isinstance(payload.get("issues"), list):
        rows = payload["issues"]
    elif isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        rows = [payload]
    else:
        raise ValueError("expected baseline rows or an 'issues' envelope")
    validate_baseline_rows(rows)


def _resolve_synthetic_provenance(
    *,
    run_id: str,
    pr_number: int | None,
    author: str,
    trust_tier: str,
) -> LearningProvenance:
    """Build a synthetic provenance record for the ``add`` flow.

    The CLI prompts for the fields it does not have a default for. The
    default is a *trusted* synthetic record so the test suite can drop
    cases in without an actual GitHub run. Operators in production use
    the same CLI by passing ``--author`` and ``--pr-number`` to override
    the synthetic defaults.
    """
    return LearningProvenance(
        run_id=run_id,
        pr_number=pr_number,
        source_field="eval_bank",
        author_login=author,
        author_association="OWNER",
        trust_tier=trust_tier,  # type: ignore[arg-type]  # — trust_tier is str; callee expects TrustTier literal narrowing
        timestamp=datetime.now(UTC),
    )


# ── add ────────────────────────────────────────────────────────────────


@app.command("add")
def add(
    case_id: str = typer.Option(
        ...,
        "--id",
        help="Stable identifier for the case (e.g. 'synthetic-001').",
    ),
    title: str = typer.Option(
        ...,
        "--title",
        help="Short, operator-readable description of the failure.",
    ),
    category: str = typer.Option(
        ...,
        "--category",
        help="Failure category (e.g. 'missed_finding', 'false_positive').",
    ),
    failure_mode: str = typer.Option(
        ...,
        "--failure-mode",
        help="What went wrong (e.g. 'missed_finding', 'ignored_tool_error').",
    ),
    expected_finding: str = typer.Option(
        ...,
        "--expected-finding",
        help="The finding the merge evidence packet should have produced.",
    ),
    expected_decision: str = typer.Option(
        ...,
        "--expected-decision",
        help="The verdict the packet should have produced (block, auto_merge, ...).",
    ),
    run_id: str = typer.Option(
        "synthetic",
        "--run-id",
        help="The run id the case came from (default 'synthetic').",
    ),
    pr_number: int | None = typer.Option(
        None,
        "--pr-number",
        help="Optional PR number the case is attached to.",
    ),
    author: str = typer.Option(
        "synthetic",
        "--author",
        help="Author login to record in the provenance (default 'synthetic').",
    ),
    trust_tier: str = typer.Option(
        "trusted",
        "--trust-tier",
        help="Trust tier for the provenance record (default 'trusted').",
    ),
    body: str = typer.Option(
        "",
        "--body",
        help="Free-form description of the failure mode (markdown).",
    ),
    from_packet: Path | None = typer.Option(
        None,
        "--from-packet",
        help=(
            "Merge evidence packet (JSON) to record as the case's replay input. "
            "Without it the case cannot be re-decided and a promoted test only "
            "checks that the case still parses."
        ),
    ),
    bank: Path | None = typer.Option(
        None,
        "--bank",
        help="Bank directory (default: evals/cases/).",
    ),
    overwrite: bool = typer.Option(
        False,
        "--overwrite",
        help="Overwrite an existing case with the same id.",
    ),
) -> None:
    """Add a case to the bank.

    Validates the front-matter against the schema and the
    embedded :class:`LearningProvenance`. Prompts are not used:
    every flag is supplied so the add flow is non-interactive and
    automatable.

    The script-friendly flags match the ``render_case_text`` shape
    one-to-one; the rendered file is the audit record.
    """
    bank_dir = _bank_dir(bank)
    provenance = _resolve_synthetic_provenance(
        run_id=run_id,
        pr_number=pr_number,
        author=author,
        trust_tier=trust_tier,
    )
    recorded_findings: list[dict[str, Any]] | None = None
    run_succeeded = True
    trust_tier_recorded = "trusted"
    if from_packet is not None:
        recorded_findings, run_succeeded, trust_tier_recorded = replay_inputs_from_packet(
            from_packet
        )
    try:
        case = Case(
            id=case_id,
            title=title,
            category=category,
            submitted_at=datetime.now(UTC),
            run_id=run_id,
            pr_number=pr_number,
            failure_mode=failure_mode,
            expected_finding=expected_finding,
            expected_decision=expected_decision,
            replay_command=f"mergecraft eval replay {case_id}",
            provenance=provenance,
            body=body,
            recorded_findings=recorded_findings,
            run_succeeded=run_succeeded,
            trust_tier=trust_tier_recorded,
        )
    except ValidationError as exc:
        cli_bail(f"case failed validation: {exc}")
    try:
        target = add_case(bank_dir, case, overwrite=overwrite)
    except FileExistsError:
        cli_bail(f"case {case_id!r} already exists at {bank_dir}; use --overwrite to replace")
    except OSError as exc:
        cli_bail(f"could not write case to {bank_dir}: {exc}")
    console.print(f"[green]added case {case_id}[/green] → {target}")


# ── list ───────────────────────────────────────────────────────────────


@app.command("list")
def list_cmd(
    ctx: typer.Context,
    category: str | None = typer.Option(
        None,
        "--category",
        help="Filter by exact category.",
    ),
    since: str | None = typer.Option(
        None,
        "--since",
        help="Filter by submitted_at >= ISO-8601 timestamp (e.g. 2026-08-01).",
    ),
    id_prefix: str | None = typer.Option(
        None,
        "--id-prefix",
        help="Filter by case id prefix (e.g. 'synthetic').",
    ),
    bank: Path | None = typer.Option(
        None,
        "--bank",
        help="Bank directory (default: evals/cases/).",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit JSON instead of a human-readable listing.",
    ),
) -> None:
    """List cases in the bank.

    Filters are optional; without them the command lists every case.
    The listing is sorted by ``submitted_at`` ascending. The JSON
    output mirrors the case schema one-to-one.
    """
    bank_dir = _existing_bank_dir(bank)
    since_dt: datetime | None = None
    if since is not None:
        try:
            since_dt = datetime.fromisoformat(since)
        except ValueError:
            cli_bail(f"--since must be an ISO-8601 timestamp; got {since!r}")
    cases = list_cases(
        bank_dir,
        category=category,
        since=since_dt,
        id_prefix=id_prefix,
    )
    if wants_json_output(ctx, json_flag=json_output):
        emit_cli_json({"cases": [case_to_json(c) for c in cases]})
        return
    if not cases:
        console.print(f"[yellow]no cases in {bank_dir}[/yellow]")
        return
    for case in cases:
        console.print(format_human(case))


# ── replay ─────────────────────────────────────────────────────────────


@app.command("replay")
def replay(
    ctx: typer.Context,
    case_id: str = typer.Argument(..., help="Case id to replay."),
    current_decision: str | None = typer.Option(
        None,
        "--current-decision",
        help=(
            "The verdict the current code produced. When omitted, the replay "
            "marks the case as 'blocked' (the replay engine cannot compute a "
            "verdict without one)."
        ),
    ),
    bank: Path | None = typer.Option(
        None,
        "--bank",
        help="Bank directory (default: evals/cases/).",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit the diff as JSON.",
    ),
) -> None:
    """Replay a case and report the diff.

    The function is deterministic: the current verdict is an operator
    input. The replay engine (``mergecraft.evals.store.replay_case``) is
    pure and side-effect-free; the CLI is the I/O shell that asks the
    caller for the verdict, looks up the case, and prints the diff.
    """
    bank_dir = _bank_dir(bank)
    case_path = _case_path(bank_dir, case_id)
    if not case_path.is_file():
        cli_bail(f"case {case_id!r} not found at {case_path}", code=CLI_USAGE_EXIT_CODE)
    try:
        case = load_case(case_path)
    except Exception as exc:
        cli_bail(f"could not load case {case_id!r}: {exc}")
    diff = replay_case(case, current_decision=current_decision)
    if wants_json_output(ctx, json_flag=json_output):
        emit_cli_json(format_diff_json(diff))
    else:
        console.print(format_diff_human(diff))
    if diff.status == "regression":
        # Exit non-zero so a CI loop can latch on the regression.
        raise typer.Exit(CLI_FAILED_EXIT_CODE)


# ── promote ────────────────────────────────────────────────────────────


@app.command("promote")
def promote(
    case_id: str = typer.Argument(
        ...,
        help="Case id to promote into a permanent pytest test.",
    ),
    target_dir: Path | None = typer.Option(
        None,
        "--target-dir",
        help=("Directory to write the promoted test into (default: tests/evals/permanent/)."),
    ),
    bank: Path | None = typer.Option(
        None,
        "--bank",
        help="Bank directory (default: evals/cases/).",
    ),
    overwrite: bool = typer.Option(
        False,
        "--overwrite",
        help="Overwrite an existing permanent test for the same case.",
    ),
) -> None:
    """Promote a case into a permanent pytest test file.

    The promoted test re-runs the case against the current code via
    ``mergecraft.evals.store.replay_case`` and fails when the replay
    verdict drifts from the case's recorded expected decision. The
    default replay verdict is ``None`` so a fresh promotion does not
    break the suite; operators wire the running code's verdict via
    the ``MERGECRAFT_PERMANENT_CURRENT_DECISION`` env var to surface
    drift.
    """
    bank_dir = _bank_dir(bank)
    case_path = _case_path(bank_dir, case_id)
    if not case_path.is_file():
        cli_bail(f"case {case_id!r} not found at {case_path}", code=CLI_USAGE_EXIT_CODE)
    try:
        case = load_case(case_path)
    except Exception as exc:
        cli_bail(f"could not load case {case_id!r}: {exc}")
    out_dir = target_dir if target_dir is not None else default_permanent_dir()
    try:
        target = write_permanent_test(out_dir, case, overwrite=overwrite)
    except FileExistsError:
        cli_bail(
            f"permanent test for case {case_id!r} already exists at {out_dir}; "
            "use --overwrite to replace"
        )
    except ValueError as exc:
        cli_bail(str(exc))
    except OSError as exc:
        cli_bail(f"could not write permanent test to {out_dir}: {exc}")
    console.print(f"[green]promoted case {case_id}[/green] → {target}")


@app.command("replay-bank")
def replay_bank_cmd(
    ctx: typer.Context,
    bank: Path | None = typer.Option(
        None,
        "--bank",
        help="Bank directory (default: evals/cases/).",
    ),
    results_dir: Path | None = typer.Option(
        None,
        "--results-dir",
        help="Directory for result sets (default: evals/results/).",
    ),
    provider: list[str] = typer.Option(
        list(DEFAULT_BENCHMARK_PROVIDERS),
        "--provider",
        help="Providers to pin in the result set (repeatable; default claude+openai).",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit the result set as JSON on stdout.",
    ),
    no_update_latest: bool = typer.Option(
        False,
        "--no-update-latest",
        help="Do not overwrite evals/results/latest.json (advisory rescoring, partial runs).",
    ),
    gate: bool = typer.Option(
        False,
        "--gate",
        help="Also print the directional gate matrix (unsafe-approval / clean-block rates).",
    ),
) -> None:
    """Replay the eval bank and write a versioned benchmark result set.

    Structural replay is deterministic and keyless — every replayable case is
    re-decided by the current ``decide_approval`` gate. Finding-location
    precision/recall/F1 against live providers is a separate future path and is
    not recorded by structural replay.
    """
    bank_dir = _existing_bank_dir(bank)
    out_dir = results_dir if results_dir is not None else DEFAULT_RESULTS_DIR
    providers = tuple(provider) if provider else DEFAULT_BENCHMARK_PROVIDERS
    result, path = replay_bank(
        bank_dir,
        results_dir=out_dir,
        providers=providers,
        update_latest=not no_update_latest,
    )
    if wants_json_output(ctx, json_flag=json_output):
        emit_cli_json(result.model_dump(mode="json"))
        return
    console.print(f"[green]benchmark result set[/green] → {path}")
    console.print(f"  cases     : {result.metrics.cases_total}")
    console.print(f"  replayable: {result.metrics.cases_replayable}")
    console.print(f"  passed    : {result.metrics.cases_passed}")
    console.print(f"  regression: {result.metrics.cases_regression}")
    console.print(f"  blocked   : {result.metrics.cases_blocked}")
    console.print(f"  pass rate : {result.metrics.decision_replay_pass_rate:.2%}")
    if result.lens_routing_capability is not None:
        lens_report = result.lens_routing_capability
        console.print(
            f"  lens macro: precision {lens_report.macro_precision:.2%}, "
            f"recall {lens_report.macro_recall:.2%}"
        )
    console.print(f"  corpus @  : {result.pins.corpus_commit[:12]}")
    console.print(f"  rubric    : {result.pins.rubric_version}")
    if gate:
        matrix = result.metrics.gate_matrix
        console.print("  gate matrix (directional, #140):")
        console.print(
            f"    buggy : {matrix.buggy_total} total, "
            f"{matrix.buggy_correct_block} correctly blocked, "
            f"{matrix.buggy_unsafe_approval} unsafe approvals, "
            f"{matrix.buggy_inconclusive} inconclusive"
        )
        console.print(
            f"    clean : {matrix.clean_total} total, "
            f"{matrix.clean_correct_approval} correctly approved, "
            f"{matrix.clean_unsafe_block} unsafe blocks, "
            f"{matrix.clean_inconclusive} inconclusive"
        )
        console.print(f"  unsafe approval rate: {result.metrics.unsafe_approval_rate:.2%}")
        console.print(f"  clean block rate    : {result.metrics.clean_block_rate:.2%}")
        console.print(f"  inconclusive rate   : {result.metrics.inconclusive_rate:.2%}")


@app.command("convergence")
def convergence_cmd(
    ctx: typer.Context,
    results_dir: Path | None = typer.Option(
        None,
        "--results-dir",
        help="Directory for result sets (default: evals/results/).",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit the result set as JSON on stdout.",
    ),
) -> None:
    """Score multi-round convergence scenarios and write a versioned result set.

    Runs built-in ledger-only scenarios (including the overflow-leakage
    baseline) via :func:`mergecraft.evals.convergence.score_convergence`. No live
    GitHub or review runs are required.
    """
    out_dir = results_dir if results_dir is not None else DEFAULT_RESULTS_DIR
    result, path = replay_convergence(results_dir=out_dir)
    if wants_json_output(ctx, json_flag=json_output):
        emit_cli_json(result.model_dump(mode="json"))
        return
    convergence = result.convergence
    if convergence is None:
        cli_bail("convergence eval produced no convergence block")
    console.print(f"[green]convergence result set[/green] → {path}")
    console.print(f"  cases              : {convergence.cases_total}")
    console.print(f"  mean first-pass recall: {convergence.mean_first_pass_recall:.2%}")
    console.print(f"  mean leakage rate  : {convergence.mean_leakage_rate:.2%}")
    for row in convergence.case_results:
        console.print(
            f"  {row.case_id}: recall={row.report.first_pass_recall:.2%} "
            f"leakage={row.report.leakage_rate:.2%}"
        )


# ── bench ──────────────────────────────────────────────────────────────


@app.command("bench")
def bench_cmd(
    ctx: typer.Context,
    bank: Path | None = typer.Option(
        None,
        "--bank",
        help="Bank directory for structural replay (default: evals/cases/).",
    ),
    detection_corpus: Path = typer.Option(
        DEFAULT_DETECTION_CORPUS_DIR,
        "--detection-corpus",
        help="Patch-bearing detection-corpus directory.",
    ),
    results_dir: Path | None = typer.Option(
        None,
        "--results-dir",
        help="Directory for result sets (default: evals/results/).",
    ),
    model: str | None = typer.Option(
        None,
        "--model",
        "-m",
        help="Model slug to drive live detection with (otherwise .mergecraft/config.yaml / "
        "MERGECRAFT_MODEL — same resolution as `diff-review`).",
    ),
    model_pin: str | None = typer.Option(
        None,
        "--model-pin",
        help="Operator-declared model pin; must exactly equal the requested model slug and "
        "does not verify provider execution identity or make a floating alias immutable.",
    ),
    per_review_timeout: float | None = typer.Option(
        None,
        "--per-review-timeout-seconds",
        min=0.001,
        help="Wall-clock bound for each live review; a case over it is recorded as failed.",
    ),
    per_review_token_limit: int | None = typer.Option(
        None,
        "--per-review-token-limit",
        min=1,
        help="Token bound for each live review.",
    ),
    per_review_cost_usd: float | None = typer.Option(
        None,
        "--per-review-cost-usd",
        min=0.000001,
        help="Cost bound in USD for each live review.",
    ),
    campaign_cost_ceiling_usd: float | None = typer.Option(
        None,
        "--campaign-cost-ceiling-usd",
        min=0.000001,
        help="Stop running cases once reported spend reaches this ceiling.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit the joined result set as JSON on stdout.",
    ),
) -> None:
    """Join structural decision replay with a live finding-location run.

    Structural replay (keyless) always runs. Live detection additionally runs
    ``diff-review`` against the patch-bearing detection corpus, if credentials
    for ``--model`` are available and the corpus is non-empty — otherwise the
    ``detection`` section is omitted and the reason is reported, never
    fabricated (see ``evals/README.md``).

    ``--model`` is resolved the same way ``diff-review`` resolves its own
    ``--model`` — never hardcoded to a specific vendor here (a prior
    hardcoded default silently broke the credential check entirely and
    presumed every operator wants the same provider). The provider is derived from the resolved model slug, not
    asked for separately, so the two can never disagree.

    One invocation's ``detection`` section covers exactly the one resolved
    model — it is **not** the full ≥2-provider comparison required for a
    published report. Run this once per provider (each writes its own
    timestamped result set and raw-findings directory) and combine
    the separate files at publication time; a single-provider result
    set is a valid, honestly-partial artifact, not a stand-in for the
    complete comparison.
    """
    resolved_model = resolve_model(slug=model)
    if resolved_model is None:
        # `resolve_model()` alone never reads `.mergecraft/config.yaml` — it
        # only checks an explicit slug and MERGECRAFT_MODEL. Fall through to
        # the same config resolution `mergecraft models show` uses (mergeCraft
        # self-review, PR #216: this command previously advertised config-only
        # resolution in its help text without ever actually reading config).
        settings = load_repo_settings(root=Path.cwd(), load_learnings_files=False)
        resolved_model = resolve_effective_model_slug(settings)
    if resolved_model is None:
        console.print(
            "[red]No model configured[/red] — pass --model, or set MERGECRAFT_MODEL / "
            "model: in .mergecraft/config.yaml."
        )
        raise typer.Exit(CLI_CONFIGURATION_EXIT_CODE)
    if model_pin is not None and model_pin != resolved_model:
        console.print(
            "[red]Model pin mismatch[/red] — --model-pin must be the exact requested model "
            "slug; alias-to-pin resolution is not recorded by this runner."
        )
        raise typer.Exit(CLI_CONFIGURATION_EXIT_CODE)
    try:
        detection_provider = get_model_provider(resolved_model)
    except ValueError:
        console.print(
            f'[red]Could not derive a provider[/red] from model slug "{resolved_model}" '
            '— expected "provider/model" (see `mergecraft models list`).'
        )
        raise typer.Exit(CLI_CONFIGURATION_EXIT_CODE) from None

    bank_dir = _bank_dir(bank)
    out_dir = results_dir if results_dir is not None else DEFAULT_RESULTS_DIR
    # `settings` above is loaded only on the config-resolution branch, so read
    # the calibration bar unconditionally here — a benchmark run must honour
    # `requireForCalibration` whether or not the model came from config.
    required = load_repo_settings(
        root=Path.cwd(), load_learnings_files=False
    ).adjudication.require_for_calibration
    result = run_full_benchmark(
        bank_dir,
        detection_corpus_dir=detection_corpus,
        results_dir=out_dir,
        providers=DEFAULT_BENCHMARK_PROVIDERS,
        detection_provider=detection_provider,
        detection_model=resolved_model,
        detection_model_pin=model_pin,
        required_provenance=required,
        budget=ReviewBudget(
            per_review_timeout_seconds=per_review_timeout,
            per_review_token_limit=per_review_token_limit,
            per_review_cost_budget_usd=per_review_cost_usd,
            campaign_cost_ceiling_usd=campaign_cost_ceiling_usd,
        ),
    )
    # update_latest=False: a single-provider detection result must not
    # silently become "latest.json" — see write_result_set's docstring (D12).
    path = write_result_set(result, results_dir=out_dir, update_latest=False)
    if wants_json_output(ctx, json_flag=json_output):
        emit_cli_json(result.model_dump(mode="json"))
        return

    console.print(f"[green]benchmark result set[/green] → {path}")
    console.print(f"  structural cases: {result.metrics.cases_total}")
    console.print(f"  pass rate       : {result.metrics.decision_replay_pass_rate:.2%}")
    if result.detection is not None:
        det = result.detection
        console.print(f"  detection cases : {det.cases_run}")
        console.print(f"  recall          : {det.aggregate.recall:.2%}")
        console.print(f"  precision       : {det.aggregate.corpus_confirmed_precision:.2%}")
        console.print(f"  f1              : {det.aggregate.f1:.2%}")
        console.print(f"  failed cases    : {det.cases_failed}")
        for failed_id, error in det.failed_case_errors.items():
            console.print(f"    {failed_id}: {error}")
        if det.latency is not None:
            console.print(
                f"  latency         : p50 {det.latency.p50_ms:.0f} ms, p95 {det.latency.p95_ms:.0f} ms"
            )
        cost = f"${det.total_cost_usd:.4f}" if det.total_cost_usd is not None else "unknown"
        console.print(f"  cost            : {cost}")
        blockers = [
            row.quality.blocker_precision
            for row in det.case_results
            if row.quality is not None and row.quality.blocker_precision is not None
        ]
        if blockers:
            console.print(
                f"  blocker precision (mean over cases): {sum(blockers) / len(blockers):.2%}"
            )
        # Printed beside the numbers so provenance eligibility cannot be
        # mistaken for a completed judge-calibration study.
        if det.calibration is not None:
            verdict = "eligible" if det.calibration.eligible else "ineligible"
            console.print(f"  label eligibility: {verdict} — {det.calibration.reason}")
        console.print(f"  raw findings @  : {det.raw_findings_dir}")
    else:
        console.print(f"[yellow]detection skipped[/yellow]: {result.skipped_reason}")


# ── ingest ─────────────────────────────────────────────────────────────


@app.command("ingest")
def ingest_cmd(
    dismissals: Path = typer.Option(
        ...,
        "--from-dismissals",
        exists=True,
        dir_okay=False,
        readable=True,
        help="JSONL of dismissal_eval_records rows (fingerprint, reason_code).",
    ),
    bank: Path | None = typer.Option(
        None,
        "--bank",
        help="Bank directory (default: evals/cases/).",
    ),
    run_id: str = typer.Option(..., "--run-id", help="Run id recorded on each ingested case."),
    author: str = typer.Option(
        ..., "--author", help="Author login recorded on each ingested case."
    ),
) -> None:
    """Ingest recorded dismissal signals into the structural eval bank.

    Each line is one signal from ``dismissal_eval_records``. The command
    converts those rows into flywheel candidates and writes the ones the
    provenance policy accepts. A dismissal is not a human adjudication, so
    the stored provenance stays ``agent-seeded``.
    """
    from mergecraft.evals.flywheel import candidates_from_dismissal_signals, ingest_flywheel

    rows: list[dict[str, str]] = []
    for number, line in enumerate(dismissals.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            cli_bail(f"{dismissals}:{number}: not valid JSON — {exc}")
        if not isinstance(payload, dict):
            cli_bail(f"{dismissals}:{number}: each line must be a JSON object")
        rows.append({str(key): str(value) for key, value in payload.items()})
    try:
        candidates = candidates_from_dismissal_signals(rows, run_id=run_id, author_login=author)
    except ValueError as exc:
        cli_bail(str(exc))
    report = ingest_flywheel(candidates, bank_dir=_bank_dir(bank))
    console.print(f"ingested {report.ingested_count}, rejected {report.rejected_count}")


# ── score ──────────────────────────────────────────────────────────────


def _every_line_is_json_object(lines: list[str]) -> bool:
    """True when each line parses alone *into an object* — the JSONL test.

    Three shapes have to come apart here, and requiring an object is what
    separates them. A pretty-printed document fails because its lines are
    fragments. A compact single-line array (``[{...}]``) parses but is a list,
    so it is JSON, not a JSONL row. A one-row JSONL file passes even though the
    whole file is also valid JSON, which is the case that made this necessary.
    """
    try:
        return all(isinstance(json.loads(line), dict) for line in lines)
    except json.JSONDecodeError:
        return False


@app.command("adjudicate")
def adjudicate_cmd(
    baseline: Path = typer.Argument(..., help="Baseline JSON/JSONL to update in place."),
    issue_id: str = typer.Option(..., "--id", help="Baseline issue id to adjudicate."),
    by: str = typer.Option("human", "--by", help="Adjudicator: human, jev, or llm."),
    model: str = typer.Option("", "--model", help="Pinned model id of the adjudicator."),
    produced_by: str = typer.Option(
        "", "--produced-by", help="Model that produced the label being adjudicated."
    ),
) -> None:
    """Record who adjudicated one baseline label, enforcing repo policy.

    Approval comes from ``adjudication.adjudicators.<kind>.enabled``; an
    unapproved adjudicator cannot write a label. Self-adjudication is refused
    regardless of configuration. The row's ``provenance`` is derived from the
    resulting record rather than supplied by the caller.
    """
    kinds: dict[str, AdjudicatorKind] = {"human": "human", "jev": "jev", "llm": "llm"}
    kind = kinds.get(by)
    if kind is None:
        cli_bail(
            f"unknown adjudicator {by!r} — expected human, jev, or llm", code=CLI_USAGE_EXIT_CODE
        )
    if not baseline.is_file():
        cli_bail(f"{baseline} is not a file")
    try:
        raw_text = baseline.read_text(encoding="utf-8")
        payload = read_json_or_jsonl(baseline)
    except (OSError, json.JSONDecodeError) as exc:
        cli_bail(f"could not read {baseline}: {exc}")

    # Four shapes reach here, and a one-row JSONL file is the subtle one: it is
    # also valid JSON, so `read_json_or_jsonl` returns a bare dict that is a
    # *row*, not an envelope. Detect the on-disk format from the raw text
    # rather than the decoded value, so the file is written back in the form it
    # arrived in.
    raw_lines = raw_text.splitlines()
    # Keep each data line's position, so comment and blank lines survive the
    # rewrite. `read_json_or_jsonl` accepts `//` comments, and serialising only
    # the parsed rows would silently delete every annotation in the file.
    data_line_indexes = [
        index
        for index, line in enumerate(raw_lines)
        if line.strip() and not line.lstrip().startswith("//")
    ]
    jsonl_lines = [raw_lines[index] for index in data_line_indexes]
    was_jsonl = bool(jsonl_lines) and _every_line_is_json_object(jsonl_lines)

    # Structure is decided before format, because a compact envelope is also a
    # single line that parses as an object and would otherwise be mistaken for
    # a JSONL row.
    is_corpus_object = (
        baseline.suffix.casefold() != ".jsonl"
        and isinstance(payload, dict)
        and not isinstance(payload.get("issues"), list)
        and (
            str(payload.get("id") or "").startswith("golden-")
            or "language" in payload
            or "framework" in payload
        )
    )
    if isinstance(payload, dict) and isinstance(payload.get("issues"), list):
        # The envelope every shipped corpus baseline uses. Bind to the list
        # inside the payload so the rewrite reaches it and the other keys live.
        was_jsonl = False
        rows = payload["issues"]
    elif is_corpus_object:
        # Golden cases are authored as one object per file. Keep the original
        # object bound to ``payload`` while exposing a mutable one-row view.
        was_jsonl = False
        rows = [payload]
    elif was_jsonl:
        rows = [json.loads(line) for line in jsonl_lines]
        payload = rows
    elif isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        rows = [payload]
    else:
        cli_bail(f"{baseline}: expected baseline rows, an 'issues' envelope, or JSONL")

    settings = load_repo_settings(root=Path.cwd(), load_learnings_files=False)
    try:
        record = adjudicate_label(
            kind,
            settings=settings.adjudication.adjudicators,
            model=model,
            produced_by=produced_by,
        )
    except (AdjudicatorNotApproved, SelfAdjudicationRefused) as exc:
        cli_bail(str(exc))

    matched = False
    for row in rows:
        if isinstance(row, dict) and str(row.get("id") or "") == issue_id:
            row["provenance"] = provenance_for(record)
            # Persist the identities the independence check ran against. Without
            # them `llm-adjudicated` is an unfalsifiable claim: a later reader
            # cannot tell whether the adjudicating and producing models actually
            # differed, which is the whole basis for trusting the label.
            row["adjudication"] = record.model_dump(mode="json")
            matched = True
    if not matched:
        cli_bail(f"no baseline row with id {issue_id!r} in {baseline}")

    if was_jsonl:
        # Rewrite only the data lines, in place, leaving everything else byte
        # for byte as it was found.
        rendered_lines = list(raw_lines)
        for index, row in zip(data_line_indexes, rows, strict=True):
            rendered_lines[index] = json.dumps(row)
        rendered = "\n".join(rendered_lines) + "\n"
    else:
        rendered = json.dumps(payload, indent=2) + "\n"
    try:
        _validate_adjudication_candidate(
            rendered,
            was_jsonl=was_jsonl,
            is_corpus_object=is_corpus_object,
        )
        _atomic_write_text(baseline, rendered)
    except (OSError, ValueError, ValidationError) as exc:
        cli_bail(f"could not safely update {baseline}: {exc}")
    console.print(
        f"adjudicated {issue_id} by {by} — provenance {provenance_for(record)} "
        f"(tier {record.independence})"
    )


@app.command("judge-calibration")
def judge_calibration_cmd(
    ctx: typer.Context,
    protocol: Path = typer.Option(
        ...,
        "--protocol",
        exists=True,
        dir_okay=False,
        readable=True,
        help="Frozen calibration protocol JSON.",
    ),
    cases: Path = typer.Option(
        ...,
        "--cases",
        exists=True,
        dir_okay=False,
        readable=True,
        help="Saved paired judge-human case JSON list.",
    ),
    seal: Path | None = typer.Option(
        None,
        "--seal",
        exists=True,
        dir_okay=False,
        readable=True,
        help="Candidate commitment created after calibration and before held-out scoring.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit the strict report as JSON."),
) -> None:
    """Evaluate saved judge verdicts offline against frozen human references."""
    try:
        report = load_and_evaluate(protocol, cases, seal_path=seal)
    except (OSError, json.JSONDecodeError, ValidationError, ValueError) as exc:
        cli_bail(f"invalid judge calibration input: {exc}")
    if wants_json_output(ctx, json_flag=json_output):
        emit_cli_json(report.model_dump(mode="json"))
    else:
        console.print(f"judge calibration: {report.state}")
        console.print(f"  candidate       : {report.candidate_id}")
        console.print(f"  calibration n   : {report.calibration.metrics.sample_count}")
        if report.held_out is None:
            console.print("  held-out        : not evaluated")
        else:
            console.print(f"  held-out n      : {report.held_out.metrics.sample_count}")
            macro_f1 = report.held_out.metrics.macro_f1
            rendered_f1 = f"{macro_f1:.2%}" if macro_f1 is not None else "undefined"
            console.print(f"  held-out macro f1: {rendered_f1}")
    if report.state != "validated":
        raise typer.Exit(CLI_FAILED_EXIT_CODE)


@app.command("trajectory-score")
def trajectory_score_cmd(
    ctx: typer.Context,
    labels: Path = typer.Option(
        ...,
        "--labels",
        exists=True,
        readable=True,
        help="Trajectory label-set JSON file or directory of JSON files.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit the strict trajectory score report as JSON.",
    ),
) -> None:
    """Score the deterministic trajectory auditor against frozen labels.

    Agent-seeded development labels exercise the scorer but remain advisory.
    Only calibration or held-out rows with independent human provenance are
    reported as independently labelled.
    """
    try:
        report = score_trajectory_labels(load_trajectory_label_sets(labels))
    except (OSError, json.JSONDecodeError, ValidationError, ValueError) as exc:
        cli_bail(f"invalid trajectory labels: {exc}")

    if wants_json_output(ctx, json_flag=json_output):
        emit_cli_json(report.model_dump(mode="json"))
        return

    console.print(
        f"trajectory score: {report.cases_total} cases / "
        f"{report.exact_match.eligible_cases} exact-match eligible"
    )
    exact_rate = report.exact_match.rate
    console.print(
        "  exact match     : " + (f"{exact_rate:.2%}" if exact_rate is not None else "undefined")
    )
    for metric_name, value in (
        ("micro precision", report.micro.precision),
        ("micro recall", report.micro.recall),
        ("macro precision", report.macro.precision),
        ("macro recall", report.macro.recall),
    ):
        rendered = f"{value:.2%}" if value is not None else "undefined"
        console.print(f"  {metric_name:<17}: {rendered}")
    console.print(f"  eligibility    : {report.eligibility.reason}")


def _emit_trajectory_gate_advisory(
    ctx: typer.Context,
    *,
    json_output: bool,
    reason: str,
) -> None:
    """Report the gate as advisory and exit 0 — nothing is enforced yet."""
    if wants_json_output(ctx, json_flag=json_output):
        emit_cli_json({"status": "advisory", "advisory": True, "reason": reason})
        return
    console.print(f"[yellow]trajectory gate: {reason}[/yellow]")


@app.command("trajectory-gate")
def trajectory_gate_cmd(
    ctx: typer.Context,
    protocol: Path = typer.Option(
        DEFAULT_TRAJECTORY_PROTOCOL_PATH,
        "--protocol",
        help="Approved trajectory protocol JSON; without it the gate is advisory.",
    ),
    baseline: Path | None = typer.Option(
        None,
        "--baseline",
        help="Frozen baseline TrajectoryScoreReport JSON.",
    ),
    candidate: Path | None = typer.Option(
        None,
        "--candidate",
        help="Candidate TrajectoryScoreReport JSON to compare against the baseline.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit the comparison result as JSON.",
    ),
) -> None:
    """Compare a candidate trajectory report against a frozen baseline.

    The gate reads the approved protocol (per-check sample minimums plus a
    tolerance) and fails when a candidate report drifts outside the tolerance,
    naming the check. Until an approved protocol is committed there is nothing
    to enforce, so the gate reports ``no approved protocol — advisory`` and
    exits 0. Once a protocol exists, a missing baseline or candidate fails, and
    so do mismatched label-set digests or an ineligible candidate; only
    true-positive drops and false-positive / false-negative rises regress.
    """
    protocol_path = protocol if protocol is not None else DEFAULT_TRAJECTORY_PROTOCOL_PATH
    if not protocol_path.is_file():
        _emit_trajectory_gate_advisory(
            ctx,
            json_output=json_output,
            reason="no approved protocol — advisory",
        )
        return
    if baseline is None or candidate is None or not baseline.is_file() or not candidate.is_file():
        # An approved protocol exists, so a missing input is a failure, not an
        # advisory: otherwise deleting the baseline silently disables the gate.
        cli_bail("trajectory gate: an approved protocol requires both --baseline and --candidate")
    try:
        loaded_protocol = load_trajectory_protocol(protocol_path)
        baseline_report = TrajectoryScoreReport.model_validate_json(
            baseline.read_text(encoding="utf-8")
        )
        candidate_report = TrajectoryScoreReport.model_validate_json(
            candidate.read_text(encoding="utf-8")
        )
    except (OSError, json.JSONDecodeError, ValidationError, ValueError) as exc:
        cli_bail(f"invalid trajectory gate input: {exc}")
    result = compare_trajectory_report(candidate_report, baseline_report, protocol=loaded_protocol)
    if wants_json_output(ctx, json_flag=json_output):
        emit_cli_json(result.model_dump(mode="json"))
    else:
        console.print("trajectory gate: comparing against an approved protocol")
        console.print(f"  tolerance: {result.tolerance:.2%}")
        if result.passed:
            console.print("  [green]candidate is within tolerance[/green]")
        else:
            console.print("  [red]candidate is outside tolerance[/red]")
            for rule_id in result.failures:
                console.print(f"  [red]failed check[/red]: {rule_id}")
    if not result.passed:
        raise typer.Exit(code=CLI_FAILED_EXIT_CODE)


@app.command("publish-benchmark")
def publish_benchmark_cmd(
    manifest: Path = typer.Option(
        ...,
        "--manifest",
        exists=True,
        dir_okay=False,
        readable=True,
        help="Approved frozen campaign manifest.",
    ),
    results: list[Path] = typer.Option(
        ...,
        "--result",
        exists=True,
        dir_okay=False,
        readable=True,
        help="Provider result set; pass exactly twice.",
    ),
    output: Path = typer.Option(..., "--output", file_okay=False, help="Report directory."),
) -> None:
    """Validate two saved provider runs and write an auditable report."""
    try:
        summary = build_publication(manifest, results)
        summary_path, report_path = write_publication(summary, output_dir=output)
    except (OSError, json.JSONDecodeError, ValidationError, ValueError) as exc:
        cli_bail(f"benchmark publication refused: {exc}")
    console.print(f"[green]benchmark publication[/green] → {report_path}")
    console.print(f"  machine summary: {summary_path}")


@app.command("score")
def score(
    ctx: typer.Context,
    actual: Path = typer.Argument(..., help="JSON findings a review run produced."),
    expected: Path = typer.Argument(..., help="JSON baseline issues to score against."),
    min_recall: float = typer.Option(
        0.0,
        "--min-recall",
        help="Exit non-zero when recall falls below this fraction (0.0-1.0).",
    ),
    slack: int = typer.Option(
        DEFAULT_LINE_SLACK,
        "--slack",
        help="Line distance still counted as locating a baseline issue.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit the score report as JSON.",
    ),
) -> None:
    """Score review findings against a frozen benchmark baseline.

    A baseline issue counts as located when a reported finding overlaps its line
    range in the same file — **not** when the two rows are equal. Equality
    scoring fails a run for paraphrasing a finding it genuinely found, and it
    cannot pass at all against a corpus whose rows carry their own ``rule_id``
    and ``fingerprint``.

    Severity and category agreement are reported alongside each match, never as
    conditions for it.
    """
    for path in (actual, expected):
        if not path.is_file():
            cli_bail(f"{path} is not a file")
    try:
        actual_payload = read_json_or_jsonl(actual)
        expected_payload = read_json_or_jsonl(expected)
    except (OSError, json.JSONDecodeError) as exc:
        cli_bail(f"could not read scoring inputs: {exc}")

    issues = load_baseline_issues(expected_payload)
    findings = load_reported_findings(actual_payload)
    # The calibration bar is repo configuration, so scoring must read it here
    # rather than fall back to the signature default — otherwise
    # `requireForCalibration` is inert and the block advertises a policy it
    # does not apply.
    required = load_repo_settings(
        root=Path.cwd(), load_learnings_files=False
    ).adjudication.require_for_calibration
    report = score_findings(issues, findings, slack=slack, required_provenance=required)

    if wants_json_output(ctx, json_flag=json_output):
        emit_cli_json(
            {
                "total_issues": report.total_issues,
                "total_reported": report.total_reported,
                "found": report.found,
                "recall": report.recall,
                "precision": report.precision,
                "severity_agreement": report.severity_agreement,
                "missed_issue_ids": report.missed_issue_ids,
                "matches": [m.model_dump() for m in report.matches],
                # Automation reading only JSON must still learn whether these
                # numbers rest on adjudicated labels; without it an
                # agent-seeded score can be published as if it were calibrated.
                "calibration": (
                    report.calibration.model_dump() if report.calibration is not None else None
                ),
            }
        )
    else:
        console.print(format_report(report, corpus=expected))

    if report.recall < min_recall:
        console.print(
            f"[red]recall {report.recall:.2%} is below the required {min_recall:.2%}[/red]"
        )
        raise typer.Exit(code=CLI_CONFIGURATION_EXIT_CODE)


@app.command("add-incident")
def add_incident_cmd(
    case_id: str = typer.Option(..., "--id", help="Stable case id for the bank file."),
    title: str = typer.Option(..., "--title"),
    incident_pr: int = typer.Option(..., "--incident-pr", help="PR that caused the incident."),
    followup_pr: int = typer.Option(..., "--followup-pr", help="Revert or fix-forward PR number."),
    bug_path: str = typer.Option(..., "--bug-path", help="Confirmed bug file path."),
    bug_start: int = typer.Option(..., "--bug-start-line", min=1),
    bug_end: int = typer.Option(..., "--bug-end-line", min=1),
    provenance: str = typer.Option(
        ...,
        "--provenance",
        help="Label provenance tier string (e.g. agent-seeded, human, jev-adjudicated).",
    ),
    run_id: str = typer.Option(..., "--run-id"),
    author: str = typer.Option(..., "--author", help="Author login for LearningProvenance."),
    bank: Path | None = typer.Option(None, "--bank", help="Bank directory (default evals/cases/)."),
    expected_decision: str = typer.Option("block", "--expected-decision"),
) -> None:
    """Add an incident-derived structural case (postmortem PR + revert/fix)."""
    from mergecraft.evals.incident import IncidentCaseInput, add_incident_case

    spec = IncidentCaseInput(
        case_id=case_id,
        title=title,
        incident_pr=incident_pr,
        followup_pr=followup_pr,
        confirmed_bug_path=bug_path,
        confirmed_bug_start_line=bug_start,
        confirmed_bug_end_line=bug_end,
        label_provenance=provenance,
        expected_decision=expected_decision,
        run_id=run_id,
        author_login=author,
    )
    outcome = add_incident_case(spec, bank_dir=_bank_dir(bank))
    if not outcome.accepted:
        cli_bail(outcome.reason or "incident case refused")
    console.print(f"incident case written: {outcome.path}")


@app.command("rescore-delta")
def rescore_delta_cmd(
    ctx: typer.Context,
    baseline: Path = typer.Option(..., "--baseline", exists=True, dir_okay=False),
    candidate: Path = typer.Option(..., "--candidate", exists=True, dir_okay=False),
    output: Path = typer.Option(
        Path("evals/results/rescore-delta.json"),
        "--output",
        help="Where to write the advisory delta report.",
    ),
    tolerance: float = typer.Option(0.02, "--tolerance"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    """Compare two structural replay result sets (base vs head); advisory."""
    from mergecraft.evals.gate import load_result_set
    from mergecraft.evals.rescore_delta import (
        compare_result_sets,
        format_rescore_summary,
        write_rescore_delta_report,
    )

    base_set = load_result_set(baseline)
    head_set = load_result_set(candidate)
    report = compare_result_sets(base_set, head_set, tolerance=tolerance)
    write_rescore_delta_report(report, output)
    if wants_json_output(ctx, json_flag=json_output):
        emit_cli_json(report.model_dump(mode="json"))
    else:
        typer.echo(format_rescore_summary(report))
        typer.echo(f"report: {output}")


__all__ = ["CATEGORY_REJECTED", "CATEGORY_REVERTED", "FAILURE_CATEGORIES", "app"]
