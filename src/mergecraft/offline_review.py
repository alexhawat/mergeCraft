"""Offline local diff review orchestration (no GitHub PR posting)."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from contextlib import suppress
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger

from mergecraft.agents.resolution.runtime import resolve_model
from mergecraft.analyzers.finding import (
    STRUCTURED_OUTPUT_REQUIRED_MSG,
    Finding,
    FindingsPayload,
    FindingValidationError,
    findings_output_schema,
    parse_findings_payload,
    write_findings_json,
)
from mergecraft.analyzers.trust import (
    build_review_source,
    derive_source_trust_tier,
)
from mergecraft.config import load_repo_settings
from mergecraft.diff import changed_paths_in_diff, diff_lines
from mergecraft.evidence.merge import merge_findings
from mergecraft.jev.client import AsyncJevClient, TypeSafeAPIError
from mergecraft.review.offline_agent import run_offline_agent_review
from mergecraft.review.offline_result import (
    OfflineReviewResult as OfflineReviewResult,
)
from mergecraft.review.offline_result import (
    _offline_error_outcome,
    _offline_failure,
)
from mergecraft.review.pipeline.dispatch import resolve_review_provider_budget
from mergecraft.run_outcome import RunOutcome
from mergecraft.utils.fence import Fence, render_untrusted
from mergecraft.utils.offline_diff import DiffMaterialization, summarize_diff
from mergecraft.utils.run_bounds import (
    BudgetExhausted,
    RunBounds,
    ScopeReduction,
    apply_diff_line_budget,
    budget_exhaustion_outcome,
    outcome_with_scope_reduction,
    resolve_run_bounds,
)
from mergecraft.utils.source_resolve import (
    SourceResolverSpec,
    filter_confined_paths,
    materialize_resolved_diff,
    resolve_workspace,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from mergecraft.config.settings import CliTrustOverride, RepoSettings
    from mergecraft.jev.cost import TokenBudget
    from mergecraft.jev.types import JevCallResult
    from mergecraft.mcp.tool_state import AnalyzerRunState
    from mergecraft.review.engine import ReviewEngine
    from mergecraft.tracing.review_context import ReviewContext
    from mergecraft.types import ShellPermission
    from mergecraft.utils.source_resolve import ResolvedWorkspace
    from mergecraft.verify.models import VerificationReport


def parse_offline_review_findings(result: OfflineReviewResult) -> list[Finding]:
    """Parse validated findings from an offline review's structured output."""
    if not result.structured_output:
        return []
    try:
        return [
            Finding.model_validate(row) for row in parse_findings_payload(result.structured_output)
        ]
    except ValueError:
        return []


def findings_from_analyzer_run(state: AnalyzerRunState | None) -> list[Finding]:
    """Coerce stored analyzer rows into typed findings; skip invalid rows."""
    if state is None:
        return []
    findings: list[Finding] = []
    for row in state.findings:
        try:
            findings.append(row if isinstance(row, Finding) else Finding.model_validate(row))
        except (FindingValidationError, ValueError):
            continue
    return findings


def merge_analyzer_findings_into_result(
    result: OfflineReviewResult,
    extra: list[Finding],
) -> OfflineReviewResult:
    """Fold analyzer findings into structured output used for CLI exit codes."""
    if result.structured_output:
        try:
            parse_findings_payload(result.structured_output)
        except ValueError as exc:
            if not result.success:
                # The run already failed and resolved its own outcome
                # (``offline_outcome_inputs`` reads this payload); keep it.
                return result
            return _structured_output_failure(result, str(exc))
    if not extra:
        return result
    if result.structured_output:
        try:
            existing = [
                Finding.model_validate(row)
                for row in parse_findings_payload(result.structured_output)
            ]
        except ValueError:
            # Invalid agent output must fail in finalize — do not mask it with
            # analyzer rows (tests/cli/test_diff_review_json.py invalid_finding).
            return result
    else:
        existing = []
    # Location-aware identity (same key as the Action path): repeated
    # diagnostics at other lines survive, and a colliding occurrence keeps
    # its most severe copy (#1316).
    merged = merge_findings(existing, extra)
    if merged == existing and result.structured_output:
        return result
    result.structured_output = FindingsPayload(findings=merged).model_dump_json()
    return result


def build_offline_review_prompt(
    *,
    diff_path: Path,
    base_ref: str | None,
    extra: str | None = None,
    json_mode: bool = False,
    verification_report: VerificationReport | None = None,
) -> str:
    """Build the user prompt for an offline Review-mode run."""
    summary = summarize_diff(diff_path.read_text(encoding="utf-8"))
    base_line = f"Base ref: `{base_ref}`\n" if base_ref else "Base ref: (provided diff file)\n"
    extra_block = (
        "\n## Additional instructions\n\n" + _render_offline_extra_block(extra) + "\n"
        if extra and extra.strip()
        else ""
    )
    if verification_report is None:
        behavior_block = ""
    else:
        from mergecraft.verify.review import prepare_verification_report_for_prompt

        behavior_block = (
            "\n## Behavior verification\n\n"
            + prepare_verification_report_for_prompt(verification_report)
            + "\n"
        )
    if json_mode:
        step_four = (
            "4. Call `set_output` with structured findings — **required**. Each item must "
            "conform to the schema exposed by the set_output tool. You may also put a "
            "complete markdown review in your final response (preamble + cross-cutting "
            "sections + optional nitpicks).\n"
        )
    else:
        step_four = (
            "4. Produce a complete review body using the Review mode format "
            "(preamble + cross-cutting sections + optional nitpicks). "
            "Put the full markdown review in your final response and, if available, "
            "`set_output` with key `review`.\n"
        )
    return (
        "You are running an **offline** local diff review (mergecraft diff-review).\n"
        "There is no GitHub pull request. Do **not** call `checkout_pr`, "
        "`create_pull_request_review`, `create_pull_request`, `push_branch`, "
        "`commit_changes`, or any other GitHub-mutating / push tool.\n\n"
        "1. Call `select_mode` with mode **Review**.\n"
        "2. Your first substantive action: **read** the authoritative unified diff at "
        f"`{diff_path}` end-to-end (start with any TOC / file headers). "
        "Do not re-derive the diff via `git diff` unless that file is empty/unreadable.\n"
        "3. Investigate the working tree with read-only tools only as needed.\n"
        "   When `run_analyzers` is available, call it with the diff's changed paths and "
        f"`diff_path: {diff_path}` before drafting findings; use `analyzer_findings` for "
        "placement and dispatch `mergecraft-verifier` for Critical/Major analyzer hits.\n"
        f"{step_four}"
        "5. Do not modify files, commit, or push.\n\n"
        f"{base_line}"
        f"Diff path: `{diff_path}`\n\n"
        f"## Diff summary\n\n{summary}\n"
        f"{extra_block}"
        f"{behavior_block}"
    )


def _iter_diff_file_blocks(diff_text: str) -> list[str]:
    """Split a unified diff into per-file hunks (each starts with ``diff --git``)."""
    blocks: list[str] = []
    current: list[str] = []
    for line in diff_lines(diff_text, keepends=True):
        if line.startswith("diff --git ") and current:
            blocks.append("".join(current))
            current = [line]
            continue
        if current or line.startswith("diff --git "):
            current.append(line)
    if current:
        blocks.append("".join(current))
    return blocks


def _filter_diff_to_paths(diff_text: str, kept_paths: list[str]) -> str:
    """Keep only diff hunks for paths in ``kept_paths`` (D7 containment)."""
    if not kept_paths:
        return ""
    keep = set(kept_paths)
    blocks: list[str] = []
    for block in _iter_diff_file_blocks(diff_text):
        paths = changed_paths_in_diff(block)
        if paths and paths[0] in keep:
            blocks.append(block)
    return "".join(blocks)


def _render_offline_extra_block(extra: str) -> str:
    """Wrap the offline ``extra`` block in the per-run fence.

    The block is operator-supplied via the CLI ``--prompt-extra`` flag, but
    a fork PR can route a malicious comment string into it. Treat it as
    untrusted (D8) and fence it; the W4.4 trust tier derivation is the
    upstream caller's responsibility (CLI/Action sets ``author_association``
    to ``NONE`` here so the fence is applied unconditionally).
    """
    fence = Fence()
    return render_untrusted(
        extra.strip(),
        author="operator",
        tier="untrusted",
        label="offline_extra",
        nonce=fence.nonce,
    )


def _structured_output_failure(result: OfflineReviewResult, reason: str) -> OfflineReviewResult:
    """Fail ``result`` whose required ``set_output`` payload is missing or invalid.

    The outcome comes from the shared resolver, so this offline fallback reads
    the gap exactly as ``run_offline_agent_review`` and the Action do
    (``inconclusive``: the run did not produce the findings it was asked for).
    """
    from mergecraft.agents.shared import AgentResult
    from mergecraft.review.outcome_resolution import OutcomeInputs, resolve_run_outcome

    outcome, resolved_reason = resolve_run_outcome(
        OutcomeInputs(result=AgentResult(success=True), structured_output_error=reason)
    )
    return replace(
        result,
        success=False,
        error=resolved_reason or reason,
        outcome=outcome,
        structured_output=None,
        output=None,
    )


def _write_incomplete_report(result: OfflineReviewResult, json_path: Path) -> OfflineReviewResult:
    from mergecraft.analyzers.redact import redact_secrets
    from mergecraft.evidence.packet import MergeEvidencePacket
    from mergecraft.utils.atomic_write import write_text_atomically

    findings = []
    if result.evidence_packet_path:
        try:
            packet = MergeEvidencePacket.model_validate_json(
                Path(result.evidence_packet_path).read_bytes()
            )
            findings = [item.model_dump(mode="json") for item in packet.findings]
        except (ValueError, OSError) as exc:
            logger.warning(
                "Incomplete report could not load the evidence packet: {}", type(exc).__name__
            )
    if not findings and result.structured_output:
        with suppress(ValueError):
            findings = parse_findings_payload(result.structured_output)
    report = {
        "completion_status": "incomplete",
        "outcome": result.outcome or RunOutcome.inconclusive,
        "error": redact_secrets(result.error or "review did not complete"),
        "evidence_packet_path": result.evidence_packet_path,
        "findings": findings,
    }
    try:
        json_path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomically(json_path, json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    except OSError as exc:
        logger.warning("Could not write the incomplete review report: {}", exc)
    return result


def _finalize_structured_findings(
    result: OfflineReviewResult,
    json_path: Path,
) -> OfflineReviewResult:
    """Validate agent structured output and write findings JSON."""
    if not result.success:
        return _write_incomplete_report(result, json_path)

    from mergecraft.review.outcome_resolution import structured_output_error

    structured_raw = result.structured_output
    unusable = structured_output_error(structured_raw, findings=True)
    if unusable is not None or not structured_raw:
        return _write_incomplete_report(
            _structured_output_failure(result, unusable or STRUCTURED_OUTPUT_REQUIRED_MSG),
            json_path,
        )
    findings = parse_findings_payload(structured_raw)

    try:
        write_findings_json(json_path, findings)
    except OSError as exc:
        # The review already ran and spent tokens; a failed write is a runner
        # fault, so keep the recorded cost and paths and report infrastructure,
        # the same way ``_structured_output_failure`` keeps them.
        return replace(
            result,
            success=False,
            error=f"failed to write findings JSON: {exc}",
            outcome=RunOutcome.infra_error,
            structured_output=None,
            output=None,
        )

    return result


def _finish_offline_result(
    result: OfflineReviewResult,
    *,
    json_path: Path | None,
    scope_reduction: ScopeReduction | None,
    cache_key: str | None,
) -> OfflineReviewResult:
    """Apply structured-output finalize, then optionally store the post-finalize payload."""
    finished = result
    if json_path is not None:
        finished = _finalize_structured_findings(result, json_path)
    if finished.outcome is not None:
        finished.outcome = outcome_with_scope_reduction(finished.outcome, scope_reduction)
    elif finished.success:
        finished.outcome = outcome_with_scope_reduction(RunOutcome.passed, scope_reduction)
    finished.scope_reduction = scope_reduction
    if cache_key is not None and finished.success:
        from mergecraft.utils.review_result_cache import store_review_result

        store_review_result(cache_key, finished)
    return finished


def _apply_tracing_cli_overrides(
    tracing_cli: list[str] | None,
) -> dict[str, str | None]:
    """Translate ``diff-review`` tracing flags into ``MERGECRAFT_*`` env overrides.

    The agent stream tracers resolve their sink from ``os.environ`` via
    :func:`mergecraft.tracing.resolve.resolve_active_tracing`, so forwarding the
    CLI flags as env overrides makes them win over any ``.env`` value already
    set (CLI > env precedence). A flag that was not supplied is left untouched,
    preserving the operator's ``.env`` setting. Returns the previous values so
    the caller can restore them after the run.

    Args:
        tracing_cli (list[str] | None): CLI-style tokens from the ``diff-review``
            command (``--tracing``, ``--no-tracing``, ``--tracing-to X``, …).

    Returns:
        dict[str, str | None]: The prior ``os.environ`` values for the keys we
        touched (``None`` when the key was absent), for restoration.
    """
    if not tracing_cli:
        return {}

    overrides: dict[str, str] = {}
    iterator = iter(tracing_cli)
    for token in iterator:
        if token in {"--tracing", "--no-tracing"}:
            overrides["MERGECRAFT_TRACING"] = "true" if token == "--tracing" else "false"
        elif token == "--tracing-to":
            overrides["MERGECRAFT_TRACING_TO"] = next(iterator, "")
        elif token == "--trace-dir":
            overrides["MERGECRAFT_TRACE_DIR"] = str(next(iterator, ""))
        elif token == "--logfire-token":
            overrides["MERGECRAFT_LOGFIRE_TOKEN"] = next(iterator, "")
        elif token == "--otel-endpoint":
            overrides["MERGECRAFT_OTEL_ENDPOINT"] = next(iterator, "")
        elif token == "--tracing-content":
            overrides["MERGECRAFT_TRACING_CONTENT"] = next(iterator, "")
        elif token == "--tracing-export-untrusted-content":
            overrides["MERGECRAFT_TRACING_EXPORT_UNTRUSTED_CONTENT"] = "true"
        elif token == "--no-tracing-export-untrusted-content":
            overrides["MERGECRAFT_TRACING_EXPORT_UNTRUSTED_CONTENT"] = "false"
        elif token.startswith("--tracing-to="):
            overrides["MERGECRAFT_TRACING_TO"] = token.split("=", 1)[1]
        elif token.startswith("--trace-dir="):
            overrides["MERGECRAFT_TRACE_DIR"] = token.split("=", 1)[1]
        elif token.startswith("--logfire-token="):
            overrides["MERGECRAFT_LOGFIRE_TOKEN"] = token.split("=", 1)[1]
        elif token.startswith("--otel-endpoint="):
            overrides["MERGECRAFT_OTEL_ENDPOINT"] = token.split("=", 1)[1]
        elif token.startswith("--tracing-content="):
            overrides["MERGECRAFT_TRACING_CONTENT"] = token.split("=", 1)[1]

    previous: dict[str, str | None] = {}
    for key, value in overrides.items():
        previous[key] = os.environ.get(key)
        os.environ[key] = value
    return previous


def resolve_offline_review_trust_tier(
    *,
    cwd: Path,
    invocation_root: Path,
    trust_override: CliTrustOverride | None = None,
    cloned: bool = False,
) -> str:
    """Resolve the trust tier for an offline CLI review from source provenance."""
    source = build_review_source(
        cwd=cwd,
        invocation_root=invocation_root,
        cloned=cloned,
    )
    return derive_source_trust_tier(source, trust_override=trust_override)


def apply_cli_trust_tier_env(tier: str) -> dict[str, str | None]:
    """Set ``MERGECRAFT_TRUST_TIER`` for the duration of a CLI review run."""
    previous = {"MERGECRAFT_TRUST_TIER": os.environ.get("MERGECRAFT_TRUST_TIER")}
    os.environ["MERGECRAFT_TRUST_TIER"] = tier
    return previous


async def run_offline_diff_review(
    *,
    cwd: Path,
    base: str | None = None,
    diff_file: Path | None = None,
    model: str | None = None,
    prompt_extra: str | None = None,
    dry_run: bool = False,
    json_path: Path | None = None,
    evidence_packet_path: Path | None = None,
    tracing_cli: list[str] | None = None,
    shell: ShellPermission = "disabled",
    invocation_root: Path | None = None,
    trust_override: CliTrustOverride | None = None,
    cloned: bool = False,
    source_spec: SourceResolverSpec | None = None,
    on_finding: Callable[[dict[str, Any]], None] | None = None,
    use_cache: bool = False,
    engine: ReviewEngine[OfflineReviewResult] | None = None,
    verification_report_path: Path | None = None,
    with_coverage: bool = False,
    with_mutation: bool = False,
) -> OfflineReviewResult:
    """Materialize a local diff and optionally run the Review agent against it."""
    spec = source_spec or SourceResolverSpec(cwd=cwd, invocation_root=invocation_root or cwd)
    try:
        workspace = resolve_workspace(spec)
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        return _offline_failure(error=str(exc), outcome=_offline_error_outcome(exc))

    cwd = workspace.cwd
    if engine is not None:
        engine.snapshot = engine.snapshot.model_copy(
            update={"source": workspace.source_identity or str(cwd)}
        )
    cloned = workspace.cloned or cloned
    try:
        from mergecraft.cli.config_surface_cmd import validate_repo_config_or_raise

        validate_repo_config_or_raise(cwd=cwd)
    except ValueError as exc:
        return _offline_failure(error=str(exc), outcome=RunOutcome.configuration_error)

    from mergecraft.tracing.review_context import bind_review_context

    review_root = (invocation_root or cwd).resolve()
    with bind_review_context(
        _offline_review_context(
            cwd=cwd, review_root=review_root, trust_override=trust_override, cloned=cloned
        )
    ):
        result = await _run_offline_diff_review(
            cwd=cwd,
            base=base,
            diff_file=diff_file,
            model=model,
            prompt_extra=prompt_extra,
            dry_run=dry_run,
            json_path=json_path,
            evidence_packet_path=evidence_packet_path,
            tracing_cli=tracing_cli,
            shell=shell,
            workspace=workspace,
            spec=spec,
            review_root=review_root,
            trust_override=trust_override,
            cloned=cloned,
            on_finding=on_finding,
            use_cache=use_cache,
            engine=engine,
            verification_report_path=verification_report_path,
            with_coverage=with_coverage,
            with_mutation=with_mutation,
        )
        result.source_root = cwd
        result.persistence_root = spec.cwd.resolve() if workspace.cloned else cwd
        return result


def _offline_review_context(
    *,
    cwd: Path,
    review_root: Path,
    trust_override: CliTrustOverride | None = None,
    cloned: bool = False,
) -> ReviewContext:
    """Build the run's ``ReviewContext`` for a local diff review (OB1/O1).

    A local patch review has no repo/pr/head identity, so the correlation
    key stays empty (D3 — no misleading constant) and the review id resolves
    from ``MERGECRAFT_REVIEW_ID`` (inherited) or a fresh uuid4. The trust
    tier comes from ``resolve_offline_review_trust_tier`` — an explicit
    derivation from source provenance, never an env fallback (the OB2
    security gate: env-controlled tiers would silently neutralize the D7
    content cap).
    """
    from mergecraft.tracing.review_context import ReviewContext, resolve_review_id

    return ReviewContext(
        review_id=resolve_review_id(),
        source="cli",
        mode="review",
        trigger="cli",
        trust_tier=resolve_offline_review_trust_tier(
            cwd=cwd,
            invocation_root=review_root,
            trust_override=trust_override,
            cloned=cloned,
        ),
    )


def _construct_review_jev(
    settings: RepoSettings,
) -> tuple[AsyncJevClient | None, str | None]:
    """Construct ``AsyncJevClient`` when ``jev.enabled``; record skip, never fail (D4)."""
    if not settings.jev.enabled:
        return None, None
    client = AsyncJevClient(settings=settings.jev)
    skipped = client.availability_skip()
    if skipped is None:
        return client, None
    return client, skipped.reason


def _stamp_jev_skip(result: OfflineReviewResult, reason: str | None) -> OfflineReviewResult:
    if reason:
        result.jev_skip_reason = reason
    return result


def _append_jev_review_section(
    result: OfflineReviewResult, *, settings: RepoSettings
) -> OfflineReviewResult:
    """Append the Jev summary section onto ``result.output`` (#786).

    A no-op when there is no rendered body to attach it to (a failed or empty
    review), and — via ``render_jev_review_section`` — a no-op when Jev is
    disabled for this run. Disabled must stay byte-identical to a run with no
    Jev at all, so this never appends an empty section or a "disabled" line.
    """
    if not result.output:
        return result
    from mergecraft.jev.summary import render_jev_review_section

    section = render_jev_review_section(
        enabled=settings.jev.enabled,
        skip_reason=result.jev_skip_reason,
        predictions=result.jev_predictions,
        dispatch_skips=result.jev_dispatch_skips,
        model=settings.jev.model,
    )
    if section:
        result.output = f"{result.output.rstrip()}\n\n{section}\n"
    return result


def _record_shadow_jev_skip(result: OfflineReviewResult, reason: str) -> None:
    """Record a shadow skip without changing the review result (D4, D6)."""
    logger.info("jev shadow skip code={}", reason)
    if not result.jev_skip_reason:
        result.jev_skip_reason = reason


def _shadow_provider_skip_code(exc: BaseException) -> str:
    """Skip code for a shadow-path provider or transport failure (D6)."""
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code:
        return code
    return "transport_error"


#: Top-level entries of the offline review's temp dir that outlive it: the
#: evidence directory (``resolve_evidence_dir`` falls back to ``<tmpdir>/evidence``
#: for the packet, its Jev shadow sibling and ``--capture-verdicts`` output) and
#: the packet-less Jev shadow log (:func:`_jev_shadow_artifact_path`).
DURABLE_REVIEW_ARTIFACTS: tuple[str, ...] = ("evidence", "jev-shadow.jsonl")


def _jev_shadow_artifact_path(
    review_out: OfflineReviewResult,
    driver: _OfflineDiffReviewRun,
) -> Path:
    """Prefer the packet sibling ``emit_run_packet`` already writes (D6)."""
    packet = review_out.evidence_packet_path
    if packet:
        return Path(packet).with_name("merge-evidence-shadow.jsonl")
    return driver.out_dir / "jev-shadow.jsonl"


def _persist_shadow_jev_artifacts(
    review_out: OfflineReviewResult,
    *,
    packet: Any,
    shadow_path: Path,
    judge: Any,
    change_id: str,
) -> None:
    """Write judge + unit rows to the durable shadow log and stamp the result."""
    from mergecraft.jev.judge import record_parallel_judge

    try:
        if judge is not None:
            record_parallel_judge(
                packet,
                judge,
                output_path=shadow_path,
                run_id="offline-review",
                change_id=change_id,
            )
            review_out.jev_judge = judge.model_dump(mode="json")
        if shadow_path.is_file():
            review_out.jev_shadow_path = str(shadow_path)
    except Exception as exc:  # an audit artifact never fails the review (D6)
        logger.warning("jev shadow persist failed — {}", exc)


def _findings_for_shadow_judge(
    driver: _OfflineDiffReviewRun,
    review_out: OfflineReviewResult,
) -> list[Finding]:
    """Merge review findings with analyzer rows on location-aware identity."""
    return merge_findings(
        parse_offline_review_findings(review_out),
        findings_from_analyzer_run(driver.analyzer_run),
    )


async def _run_shadow_jev_review(
    *,
    client: AsyncJevClient,
    driver: _OfflineDiffReviewRun,
    review_out: OfflineReviewResult,
    settings: RepoSettings,
) -> None:
    """Run residual dispatch, parallel judge, and lens fallback as shadow (D6)."""
    from mergecraft.evidence.packet import PACKET_SCHEMA_VERSION, AgentMetadata, MergeEvidencePacket
    from mergecraft.jev.judge import run_parallel_judge
    from mergecraft.jev.policy import dispatch_residual_units
    from mergecraft.jev.questions import select_lenses, select_lenses_or_fallback
    from mergecraft.jev.segment import segment_hunks
    from mergecraft.jev.types import PINNED_MODEL, JevError

    materialization = driver.materialization
    if materialization is None or materialization.empty:
        return
    diff_text = materialization.path.read_text(encoding="utf-8")
    findings = _findings_for_shadow_judge(driver, review_out)
    change_id = f"local/{driver.cwd.name}"
    packet = MergeEvidencePacket(
        schema_version=PACKET_SCHEMA_VERSION,
        change_id=change_id,
        agent=AgentMetadata(id="jev", version="0.0.0", model=PINNED_MODEL),
        files_changed=[],
        findings=[],
        deterministic_checks=[],
    )
    shadow_path = _jev_shadow_artifact_path(review_out, driver)
    try:
        units = segment_hunks(diff_text)
        dispatch_skips: list[JevCallResult] = []
        predictions = await dispatch_residual_units(
            units,
            findings,
            client=client,
            trust_tier=driver.trust_tier,
            packet=packet,
            output_path=shadow_path,
            run_id="offline-review",
            change_id=change_id,
            settings=settings,
            skipped_out=dispatch_skips,
        )
        review_out.jev_dispatch_skips = [
            str(skip.reason or "unknown") for skip in dispatch_skips
        ] or None
        # Predictions were computed, logged to the shadow JSONL, and then
        # discarded — nothing rendered them into the review a human reads
        # (#786). Stash the dumps so the caller can build the summary section.
        review_out.jev_predictions = [
            prediction.model_dump(mode="json") for prediction in predictions
        ]
        body = review_out.output or ""
        judge = None
        if body:
            judge = await run_parallel_judge(
                findings=findings,
                review_body=body,
                client=client,
                trust_tier=driver.trust_tier,
                settings=settings,
            )
        _persist_shadow_jev_artifacts(
            review_out,
            packet=packet,
            shadow_path=shadow_path,
            judge=judge,
            change_id=change_id,
        )
        selected = await select_lenses(
            state={"diff": diff_text}, client=client, trust_tier=driver.trust_tier
        )
        select_lenses_or_fallback(
            enabled=True,
            trigger_ids=(),
            confidence=selected.confidence,
            selected_ids=selected.lens_ids,
            settings=settings,
        )
    except (JevError, TypeSafeAPIError) as exc:
        _record_shadow_jev_skip(review_out, exc.code)
    except Exception as exc:
        # Status-less SDK/network failures (DNS/connect/timeout) must not
        # fail an otherwise completed review (D6).
        logger.warning("jev shadow provider failure type={} — {}", type(exc).__name__, exc)
        _record_shadow_jev_skip(review_out, _shadow_provider_skip_code(exc))


@dataclass(slots=True)
class _OfflineDiffReviewRun:
    """Typed stage driver for one offline CLI review (no closed-over locals)."""

    cwd: Path
    workspace: ResolvedWorkspace
    spec: SourceResolverSpec
    out_dir: Path
    diff_file: Path | None
    trust_tier: str
    run_bounds: RunBounds
    analyzers_enabled: bool
    json_path: Path | None
    prompt_extra: str | None
    dry_run: bool
    model: str | None
    evidence_packet_path: Path | None
    on_finding: Callable[[dict[str, Any]], None] | None
    read_cache: bool
    settings: RepoSettings | None = None
    verification_report_path: Path | None = None
    # Operator opt-in (#1). Defaults to the historical hardcoded value so any
    # caller that omits it keeps the pre-flag behaviour: repo-native analyzers
    # stay withheld unless `mergecraft review --shell` explicitly raises this.
    shell: ShellPermission = "disabled"
    with_coverage: bool = False
    with_mutation: bool = False
    local_findings: list[Finding] = field(default_factory=list)
    materialization: DiffMaterialization | None = None
    scope_reduction: ScopeReduction | None = None
    cache_key: str | None = None
    from_cache: bool = False
    analyzer_run: AnalyzerRunState | None = None

    async def materialize(self) -> DiffMaterialization:
        built = materialize_resolved_diff(
            self.workspace,
            spec=self.spec,
            out_dir=self.out_dir,
            diff_file=self.diff_file,
        )
        if self.trust_tier == "untrusted":
            diff_text = built.path.read_text(encoding="utf-8")
            paths = changed_paths_in_diff(diff_text)
            kept = filter_confined_paths(self.cwd, paths)
            if kept != paths:
                filtered = _filter_diff_to_paths(diff_text, kept)
                built.path.write_text(filtered, encoding="utf-8")
                built = DiffMaterialization(
                    path=built.path,
                    base_ref=built.base_ref,
                    line_count=0 if not filtered.strip() else filtered.count("\n"),
                    empty=not filtered.strip(),
                    coverage_limitations=built.coverage_limitations,
                )
        diff_text = built.path.read_text(encoding="utf-8")
        reduced_text, self.scope_reduction = apply_diff_line_budget(
            diff_text,
            max_lines=self.run_bounds.max_diff_lines,
        )
        if self.scope_reduction is not None:
            built.path.write_text(reduced_text, encoding="utf-8")
            built = DiffMaterialization(
                path=built.path,
                base_ref=built.base_ref,
                line_count=self.scope_reduction.kept_lines,
                empty=not reduced_text.strip(),
                coverage_limitations=built.coverage_limitations,
            )
        self.materialization = built
        return built

    async def analyze(self) -> None:
        assert self.materialization is not None
        if self.dry_run:
            return
        self._collect_local_evidence()
        from mergecraft.review.offline_stages import run_offline_analyze

        self.analyzer_run = await run_offline_analyze(
            cwd=self.cwd,
            materialization=self.materialization,
            trust_tier=self.trust_tier,
            shell=self.shell,
            analyzers_enabled=self.analyzers_enabled,
        )

    def _collect_local_evidence(self) -> None:
        """Run opt-in local coverage/mutation when the trusted-sandbox gate passes."""
        if not (self.with_coverage or self.with_mutation):
            return
        if self.shell != "enabled":
            logger.info("local evidence skipped: shell {}", self.shell)
            return
        if self.materialization is None:
            return
        from mergecraft.ci.local_evidence import run_local_coverage, run_local_mutation
        from mergecraft.mcp.shell import detect_sandbox_method

        settings = load_repo_settings(root=self.cwd, load_learnings_files=False)
        backend = detect_sandbox_method()
        try:
            diff = self.materialization.path.read_text(encoding="utf-8")
        except OSError as exc:
            logger.warning("local evidence: failed to read diff: {}", exc)
            return
        if self.with_coverage:
            from mergecraft.ci.crap import DEFAULT_CRAP_BANDS

            bands = settings.coverage.bands
            band_arg = None
            if (
                bands.watch != DEFAULT_CRAP_BANDS.watch
                or bands.elevated != DEFAULT_CRAP_BANDS.elevated
                or bands.crap != DEFAULT_CRAP_BANDS.crap
                or bands.severe != DEFAULT_CRAP_BANDS.severe
            ):
                band_arg = {
                    "watch": bands.watch,
                    "elevated": bands.elevated,
                    "crap": bands.crap,
                    "severe": bands.severe,
                }
            coverage = run_local_coverage(
                repo_root=self.cwd,
                diff=diff,
                trust_tier=self.trust_tier,
                sandbox_backend=backend,
                timeout_seconds=settings.coverage.timeout_seconds,
                mode=settings.coverage.mode,
                bands=band_arg,
            )
            if coverage.skip_reason:
                logger.info("local coverage skip reason={}", coverage.skip_reason)
            self.local_findings.extend(coverage.findings)
        if self.with_mutation:
            mutation = run_local_mutation(
                repo_root=self.cwd,
                diff=diff,
                trust_tier=self.trust_tier,
                sandbox_backend=backend,
                timeout_seconds=settings.mutation.timeout_seconds,
                max_mutants=settings.mutation.max_mutants,
                path_allowlist=settings.mutation.path_allowlist,
                mode=settings.mutation.mode,
                survivor_threshold=settings.mutation.survivor_threshold,
            )
            if mutation.skip_reason:
                logger.info("local mutation skip reason={}", mutation.skip_reason)
            self.local_findings.extend(mutation.findings)

    async def review(self) -> OfflineReviewResult:
        assert self.materialization is not None
        limitations = self.materialization.coverage_limitations
        if self.materialization.empty:
            if limitations:
                # "empty because we did not look" must not masquerade as
                # "empty because there is nothing" (D12). Name every excluded
                # path and refuse to report a pass.
                detail = "; ".join(limitations)
                message = (
                    "no changes to review: every change was excluded from coverage "
                    f"({detail}); this is not a clean pass."
                )
                return OfflineReviewResult(
                    success=False,
                    error=message,
                    output=message,
                    diff_path=str(self.materialization.path),
                    empty_diff=True,
                    outcome=RunOutcome.inconclusive,
                    scope_reduction=self.scope_reduction,
                )
            if self.json_path is not None:
                try:
                    write_findings_json(self.json_path, [])
                except OSError as exc:
                    # No agent ran, so there is no spend to keep; the fault is
                    # still the runner's, not the operator's.
                    return _offline_failure(
                        error=f"failed to write findings JSON: {exc}",
                        outcome=RunOutcome.infra_error,
                    )
            return OfflineReviewResult(
                success=True,
                output="no changes to review (empty diff).",
                diff_path=str(self.materialization.path),
                empty_diff=True,
                outcome=outcome_with_scope_reduction(RunOutcome.passed, self.scope_reduction),
                scope_reduction=self.scope_reduction,
            )

        if limitations:
            logger.warning(
                "review coverage limited: {} path(s) excluded — {}",
                len(limitations),
                "; ".join(limitations),
            )

        # Always the findings schema: the result is parsed as findings whether or
        # not a JSON file is written. Without it, ``set_output`` took a plain
        # string and the prompt asked for a markdown ``review``, which the
        # findings parse then rejected, so a library caller with no
        # ``json_path`` failed on any model that followed the prompt.
        output_schema = findings_output_schema()
        from pydantic import ValidationError

        from mergecraft.verify.review import consume_verification_report

        try:
            verification_report = consume_verification_report(
                self.verification_report_path,
                trust_tier=self.trust_tier,
            )
        except (OSError, ValidationError, ValueError) as exc:
            return _offline_failure(
                error=f"failed to load verification report: {exc}",
                outcome=RunOutcome.configuration_error,
                diff_path=str(self.materialization.path),
            )
        prompt = build_offline_review_prompt(
            diff_path=self.materialization.path,
            base_ref=self.materialization.base_ref,
            extra=self.prompt_extra,
            json_mode=output_schema is not None,
            verification_report=verification_report,
        )

        if self.dry_run:
            return OfflineReviewResult(
                success=True,
                output=prompt,
                diff_path=str(self.materialization.path),
                empty_diff=False,
                outcome=outcome_with_scope_reduction(RunOutcome.passed, self.scope_reduction),
                scope_reduction=self.scope_reduction,
            )

        resolved_model = resolve_model(slug=self.model)
        if self.read_cache:
            from mergecraft.utils.review_result_cache import (
                cache_key_for_diff_path,
                load_review_result,
                verification_report_cache_digest,
            )
            from mergecraft.utils.review_source_context import review_source_context_digest

            source_digest = review_source_context_digest(
                cwd=self.cwd, base_ref=self.materialization.base_ref
            )
            self.cache_key = (
                cache_key_for_diff_path(
                    self.materialization.path,
                    model=resolved_model,
                    trust_tier=self.trust_tier,
                    prompt_extra=self.prompt_extra,
                    json_mode=output_schema is not None,
                    base_ref=self.materialization.base_ref,
                    cwd=self.cwd,
                    verification_report_digest=verification_report_cache_digest(
                        verification_report
                    ),
                    source_context_digest=source_digest,
                )
                if source_digest is not None
                else None
            )
            cached = load_review_result(self.cache_key) if self.cache_key is not None else None
            if cached is not None:
                # A cached result's diff lived in an earlier run's temp dir, which
                # is removed at that run's exit; point at this run's copy.
                cached.diff_path = str(self.materialization.path)
                self.from_cache = True
                return merge_analyzer_findings_into_result(
                    cached,
                    findings_from_analyzer_run(self.analyzer_run) + self.local_findings,
                )

        reviewed = await run_offline_agent_review(
            cwd=self.cwd,
            materialization=self.materialization,
            prompt=prompt,
            model=resolved_model,
            tmpdir=self.out_dir,
            output_schema=output_schema,
            evidence_packet_path=self.evidence_packet_path,
            trust_tier=self.trust_tier,
            shell=self.shell,
            run_bounds=self.run_bounds,
            on_finding=self.on_finding,
            analyzer_run=self.analyzer_run,
        )
        return merge_analyzer_findings_into_result(
            reviewed,
            findings_from_analyzer_run(self.analyzer_run) + self.local_findings,
        )

    async def publish(self, review_out: OfflineReviewResult) -> OfflineReviewResult:
        from mergecraft.tracing.tracer import get_tracer_from_settings

        settings = self.settings or load_repo_settings(root=self.cwd, load_learnings_files=False)
        tracer = get_tracer_from_settings(settings)
        with tracer.start_span(
            "mergecraft.publish",
            attrs_source=lambda: {
                "outcome": str(review_out.outcome) if review_out.outcome is not None else "unknown"
            },
        ):
            if review_out.empty_diff or self.dry_run:
                return review_out
            store_key = None if self.from_cache else self.cache_key
            return _finish_offline_result(
                review_out,
                json_path=self.json_path,
                scope_reduction=self.scope_reduction,
                cache_key=store_key,
            )


async def _execute_offline_lifecycle(
    runner: ReviewEngine[OfflineReviewResult],
    driver: _OfflineDiffReviewRun,
    *,
    settings: RepoSettings,
    provider_budget: TokenBudget,
) -> OfflineReviewResult:
    """Run the timed stages and append any local Jev shadow evidence."""
    from mergecraft.agents.token_budget import bind_run_budget

    if driver.with_coverage or driver.with_mutation:
        from mergecraft.ci.local_evidence import checkout_is_fork_pr

        if driver.shell != "enabled":
            return _offline_failure(
                error="--with-coverage/--with-mutation require --shell enabled",
                outcome=RunOutcome.configuration_error,
            )
        if driver.trust_tier == "untrusted" or checkout_is_fork_pr(driver.cwd):
            return _offline_failure(
                error="--with-coverage/--with-mutation require a trusted review source",
                outcome=RunOutcome.configuration_error,
            )
    with bind_run_budget(provider_budget):
        jev_client, jev_skip_reason = _construct_review_jev(settings)
        from mergecraft.agents.resolution.credentials import bound_credential_env_names
        from mergecraft.utils.secrets import bound_credential_env_scope

        try:
            with bound_credential_env_scope(bound_credential_env_names(settings)):
                staged = await runner.run(driver)
            published = staged.published_or(
                _offline_failure(
                    error="review engine returned no result",
                    outcome=RunOutcome.infra_error,
                )
            )
            if (
                jev_client is not None
                and jev_skip_reason is None
                and not driver.dry_run
                and driver.materialization is not None
            ):
                await _run_shadow_jev_review(
                    client=jev_client,
                    driver=driver,
                    review_out=published,
                    settings=settings,
                )
            return _append_jev_review_section(
                _stamp_jev_skip(published, jev_skip_reason), settings=settings
            )
        except TimeoutError:
            return _stamp_jev_skip(
                _offline_failure(
                    error="review timed out",
                    outcome=RunOutcome.timed_out,
                ),
                jev_skip_reason,
            )
        except BudgetExhausted as exc:
            return _stamp_jev_skip(
                _offline_failure(
                    error=str(exc),
                    outcome=budget_exhaustion_outcome(exc),
                ),
                jev_skip_reason,
            )
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
            return _stamp_jev_skip(
                _offline_failure(error=str(exc), outcome=_offline_error_outcome(exc)),
                jev_skip_reason,
            )


async def _run_offline_diff_review(
    *,
    cwd: Path,
    base: str | None = None,
    diff_file: Path | None = None,
    model: str | None = None,
    prompt_extra: str | None = None,
    dry_run: bool = False,
    json_path: Path | None = None,
    evidence_packet_path: Path | None = None,
    tracing_cli: list[str] | None = None,
    shell: ShellPermission = "disabled",
    workspace: ResolvedWorkspace,
    spec: SourceResolverSpec,
    review_root: Path,
    trust_override: CliTrustOverride | None = None,
    cloned: bool = False,
    on_finding: Callable[[dict[str, Any]], None] | None = None,
    use_cache: bool = False,
    engine: ReviewEngine[OfflineReviewResult] | None = None,
    verification_report_path: Path | None = None,
    with_coverage: bool = False,
    with_mutation: bool = False,
) -> OfflineReviewResult:
    """Body of :func:`run_offline_diff_review`, run under the bound review context."""
    cwd = cwd.resolve()
    if not (cwd / ".git").exists() and diff_file is None:
        return _offline_failure(
            error=f"not a git repository: {cwd} (pass --diff for a standalone patch file)",
            outcome=RunOutcome.configuration_error,
        )

    # Forward the ``diff-review`` tracing flags as ``MERGECRAFT_*`` env
    # overrides so the agent stream tracers (which resolve from
    # ``os.environ``) honor CLI > env precedence. Restored in the ``finally``
    # block so the override never leaks into the caller's environment.
    # Env overrides are applied inside this ``try`` so the ``finally`` below
    # restores them on every exit path, including a raising settings load.
    telemetry_env_previous: dict[str, str | None] = {}
    tracing_env_previous: dict[str, str | None] = {}
    trust_env_previous: dict[str, str | None] = {}
    try:
        from mergecraft.evidence.run_manifest import apply_local_telemetry_defaults

        telemetry_env_previous = apply_local_telemetry_defaults(private_repo=True, cwd=cwd)
        tracing_env_previous = _apply_tracing_cli_overrides(tracing_cli)
        trust_tier = resolve_offline_review_trust_tier(
            cwd=cwd,
            invocation_root=review_root,
            trust_override=trust_override,
            cloned=cloned,
        )
        trust_env_previous = apply_cli_trust_tier_env(trust_tier)
        settings = load_repo_settings(root=cwd, load_learnings_files=False)
        run_bounds = resolve_run_bounds(settings=settings)
        provider_budget = resolve_review_provider_budget(
            model=settings.jev.model,
            max_tokens=run_bounds.token_ceiling,
        )

        out_dir = Path(tempfile.mkdtemp(prefix="mergecraft-diff-review-"))
        from mergecraft.utils.git_setup import (
            register_run_owned_directory,
            schedule_directory_cleanup,
        )

        # The diff and the agent's scratch live here; only a run-owned directory is
        # opened to the reviewing agent. Its scratch is removed at exit (after the
        # CLI has printed and persisted the result) unless ``MERGECRAFT_KEEP_TMP``
        # is set; the durable artifacts a result points to are kept.
        register_run_owned_directory(str(out_dir))
        schedule_directory_cleanup(str(out_dir), keep=DURABLE_REVIEW_ARTIFACTS)
        from mergecraft.review.engine import ReviewEngine
        from mergecraft.review.snapshot import canonical_review_snapshot
        from mergecraft.utils.process_group import kill_all_active_process_groups

        runner: ReviewEngine[OfflineReviewResult] = engine or ReviewEngine(
            snapshot=canonical_review_snapshot(entry="cli", source=str(cwd))
        )
        runner.set_on_timeout(lambda _name: kill_all_active_process_groups())
        driver = _OfflineDiffReviewRun(
            cwd=cwd,
            workspace=workspace,
            spec=spec,
            out_dir=out_dir,
            diff_file=diff_file,
            trust_tier=trust_tier,
            shell=shell,
            run_bounds=run_bounds,
            settings=settings,
            analyzers_enabled=settings.analyzers.enabled,
            json_path=json_path,
            prompt_extra=prompt_extra,
            dry_run=dry_run,
            model=model,
            evidence_packet_path=evidence_packet_path,
            on_finding=on_finding,
            read_cache=use_cache,
            verification_report_path=verification_report_path,
            with_coverage=with_coverage,
            with_mutation=with_mutation,
        )

        from mergecraft.tracing.tracer import (
            get_tracer_from_settings,
            resolve_correlation_from_env,
            run_root_span,
        )

        tracer = get_tracer_from_settings(settings, new_run=True)
        with run_root_span(
            tracer,
            attrs_source=lambda: dict(resolve_correlation_from_env()),
        ) as root_span:
            result = await _execute_offline_lifecycle(
                runner, driver, settings=settings, provider_budget=provider_budget
            )
            if not result.success:
                root_span.set_status("error", result.error or "review failed")
            return result
    finally:
        # Restore the operator's ``.env`` tracing vars so the ``diff-review``
        # overrides never leak into the caller's environment.
        for key, value in tracing_env_previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        for key, value in telemetry_env_previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        for key, value in trust_env_previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
