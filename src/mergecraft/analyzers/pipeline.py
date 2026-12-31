"""Canonical analyzer pipeline — detect, run, scope, cluster, budget (W7)."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from typing import TYPE_CHECKING, Any, Literal

from loguru import logger

from mergecraft.analyzers.baseline_suppression import (
    log_suppression_audit,
    should_run_baseline_suppression,
    suppress_baseline_findings,
)
from mergecraft.analyzers.budget import (
    finding_to_deferred_row,
    place_findings,
    resolve_inline_budget,
    sync_deferred_section,
)
from mergecraft.analyzers.cluster import cluster_findings
from mergecraft.analyzers.dispositions import DispositionLedger
from mergecraft.analyzers.finding import Finding
from mergecraft.analyzers.lockfile import lock_digest
from mergecraft.analyzers.redact import redacted_diagnostic_text
from mergecraft.analyzers.registry import detect_enabled
from mergecraft.analyzers.review_gate import filter_for_review
from mergecraft.analyzers.scope import (
    DiffScope,
    annotate_introduced_by_pr,
    base_comparison_available,
    introduced_by_base_diff,
    parse_diff_scope,
    scope_findings,
    suppress_withdrawn_findings,
)
from mergecraft.analyzers.trust import (
    allow_repo_provided_binaries,
    evaluate_manifest_for_mode,
    evaluate_manifest_for_shell,
    evaluate_manifest_for_tier,
    resolve_effective_analyzers_mode,
    resolve_selection_tier,
)
from mergecraft.analyzers.unfinished import unfinished_analyzers
from mergecraft.config import load_repo_settings
from mergecraft.findings.dedup import dedupe_findings
from mergecraft.mcp.review_body import format_analyzer_inline_body
from mergecraft.mcp.tool_state import AnalyzerRunState, AnalyzerStatusRow
from mergecraft.utils.process_scope import (
    ProcessGroupScope,
    bind_process_group_scope,
    check_process_cancelled,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence
    from pathlib import Path

    from mergecraft.analyzers.adapters import AdapterRunResult
    from mergecraft.analyzers.manifest import AnalyzerManifest
    from mergecraft.config.settings import AnalyzersSettings, RepoSettings

TrustTier = Literal["trusted", "untrusted"]


class CatalogScanStatus(StrEnum):
    """Glanceable catalog-level scan label (D6 / #459)."""

    UNAVAILABLE = "unavailable"
    INCOMPLETE = "incomplete"
    CLEAN = "clean"
    FINDINGS = "findings"


AnalyzersMode = Literal["off", "auto", "full", "untrusted-only"]


@contextmanager
def _adapter_pool() -> Iterator[ThreadPoolExecutor]:
    """Join workers after cancelling only this pipeline's children on failure."""
    scope = ProcessGroupScope()
    with bind_process_group_scope(scope):
        pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="analyzer")
        try:
            yield pool
        except BaseException:
            scope.cancel()
            pool.shutdown(wait=True, cancel_futures=True)
            raise
        else:
            pool.shutdown(wait=True)


@dataclass(frozen=True, slots=True)
class _AdapterCrash:
    """An adapter raised an unexpected exception; the run reports a tool error."""

    type_name: str
    message: str


@dataclass(frozen=True, slots=True)
class _AdapterExecution:
    outcome: AdapterRunResult | KeyError | OSError | ValueError | _AdapterCrash
    started_ns: int
    ended_ns: int
    duration_ms: int


def _timed_adapter(
    run: Callable[[], AdapterRunResult],
) -> _AdapterExecution:
    """Measure the actual adapter work, including named unavailable outcomes.

    ``Exception`` is contained here so one analyzer whose parser raises cannot
    abort every other analyzer's rows and findings: it becomes an
    :class:`_AdapterCrash` the pipeline reports as a ``tool-error`` row.
    ``BaseException`` (cancellation, interpreter shutdown) still propagates.
    """
    check_process_cancelled()
    started = time.perf_counter()
    started_ns = time.time_ns()
    outcome: AdapterRunResult | KeyError | OSError | ValueError | _AdapterCrash
    try:
        outcome = run()
        check_process_cancelled()
    except (KeyError, OSError, ValueError) as exc:
        outcome = exc
    except Exception as exc:  # contained as a reported tool error, never swallowed
        outcome = _AdapterCrash(type(exc).__name__, str(exc))
    return _AdapterExecution(
        outcome=outcome,
        started_ns=started_ns,
        ended_ns=time.time_ns(),
        duration_ms=round((time.perf_counter() - started) * 1000),
    )


# Run evidence names the exception type and the first line of its message; the
# text is untrusted (it can echo a file the analyzer read) so it is redacted and
# bounded before it reaches a row, a summary or a trace.
_CRASH_REASON_LIMIT = 200


def _crash_reason(crash: _AdapterCrash) -> str:
    """Redacted, first-line, bounded reason for one crashed adapter."""
    detail = redacted_diagnostic_text(
        crash.message,
        limit=_CRASH_REASON_LIMIT,
        first_line_only=True,
    )
    return f"analyzer crashed: {crash.type_name}: {detail}"


def _serialize_finding(finding: Finding) -> dict[str, Any]:
    return finding.model_dump()


def _snapshot_attrs(
    source: dict[str, Any],
) -> Callable[[], dict[str, Any]]:
    """Return a no-arg callable that snapshots ``source`` for ``attrs_source``."""

    def _snap() -> dict[str, Any]:
        return dict(source)

    return _snap


_LEARNINGS_REL = ".mergecraft/learnings.md"
_LEARNINGS_GIT_TIMEOUT_S = 30


def _load_learnings(
    repo_root: Path,
    *,
    tier: TrustTier = "trusted",
    event: dict[str, Any] | None = None,
    base_ref: str | None = None,
) -> str:
    """Learnings text for a run that was handed no pinned copy.

    The trusted tier (the CLI, offline review of the operator's own tree) reads the
    workspace file, leniently and capped. The untrusted tier reads the file from the
    base revision instead (``event``'s PR base, then ``base_ref``), and applies none
    when no base revision can be read.
    """
    from mergecraft.utils.learnings import load_learnings_text

    if tier == "untrusted":
        return _base_revision_learnings(repo_root, event=event, base_ref=base_ref)
    return load_learnings_text(repo_root / ".mergecraft" / "learnings.md") or ""


def _base_revision_learnings(
    repo_root: Path, *, event: dict[str, Any] | None, base_ref: str | None
) -> str:
    """``.mergecraft/learnings.md`` at the run's base revision, capped; ``""`` without one.

    A symlink at that path, a missing file and any git failure all read as empty.
    """
    import subprocess

    from mergecraft.analyzers.contracts import _git_ref_available
    from mergecraft.analyzers.pattern import _event_base_revision
    from mergecraft.utils.git_hardening import git_argv
    from mergecraft.utils.learnings import cap_learnings_text

    root = repo_root.resolve()
    try:
        base = _event_base_revision(root, event)
        if base is None and base_ref and _git_ref_available(root, base_ref):
            base = base_ref
        if base is None:
            return ""
        listed = subprocess.run(
            git_argv(["-C", str(root), "ls-tree", base, "--", _LEARNINGS_REL]),
            capture_output=True,
            check=False,
            timeout=_LEARNINGS_GIT_TIMEOUT_S,
        )
        entry = listed.stdout.decode("utf-8", errors="replace").strip()
        # Only a regular file is read: mode 100644 / 100755, never a symlink entry.
        if listed.returncode != 0 or not entry.startswith("100"):
            return ""
        shown = subprocess.run(
            git_argv(["-C", str(root), "show", f"{base}:{_LEARNINGS_REL}"]),
            capture_output=True,
            check=False,
            timeout=_LEARNINGS_GIT_TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if shown.returncode != 0:
        return ""
    text = shown.stdout.decode("utf-8", errors="replace")
    return cap_learnings_text(text, path=root / _LEARNINGS_REL)


@dataclass(frozen=True, slots=True)
class _RunSettings:
    """The settings one pipeline run applies, and where they came from."""

    full: RepoSettings
    analyzers: AnalyzersSettings
    resolved_from: str | None = None
    detail: str | None = None


def _pipeline_settings(
    repo_root: Path,
    analyzers_settings: AnalyzersSettings | None,
    *,
    tier: TrustTier = "trusted",
    event: dict[str, Any] | None = None,
    base_ref: str | None = None,
) -> _RunSettings:
    """Return the run's settings without trusting the PR head (#942).

    Callers on a PR run pass the pinned ``analyzers_settings``; the checkout is then
    never read. Without them the untrusted tier resolves settings from an
    operator-owned snapshot, the base revision (``event``'s PR base, then
    ``base_ref``) or built-in defaults, and records which; it never reads the
    checkout. On the trusted tier (the CLI, tests) the run-start snapshot wins and
    only a run with no snapshot at all falls back to the checkout.
    """
    from mergecraft.config.settings import RepoSettings
    from mergecraft.config.settings_snapshot import run_scope_settings_snapshot

    snapshot = run_scope_settings_snapshot()
    snapshot_applies = snapshot is not None and snapshot.repo_root == repo_root.resolve()
    if analyzers_settings is not None:
        full = snapshot.settings if snapshot is not None else RepoSettings()
        return _RunSettings(full, analyzers_settings)
    if tier == "untrusted":
        from mergecraft.analyzers.settings_pin import resolve_untrusted_analyzer_settings

        pinned = resolve_untrusted_analyzer_settings(repo_root, event=event, base_ref=base_ref)
        full = snapshot.settings if snapshot is not None else RepoSettings()
        return _RunSettings(full, pinned.settings, pinned.resolved_from, pinned.detail)
    if snapshot is not None and snapshot_applies:
        return _RunSettings(snapshot.settings, snapshot.settings.analyzers)
    live = load_repo_settings(root=repo_root, load_learnings_files=False)
    return _RunSettings(live, live.analyzers)


def _settings_overrides(settings: AnalyzersSettings) -> dict[str, Any]:
    """The resolved settings in the shape manifest detection reads.

    ``pattern`` is always present, so detection takes the backend from these
    settings (the default when none is named) and never from the checkout.
    """
    return {
        "analyzers": {
            "enabled": settings.enabled,
            "inlineBudget": settings.inline_budget,
            "baseComparison": settings.base_comparison,
            "pattern": {"backend": settings.pattern.backend},
            "overrides": {
                analyzer_id: {"enabled": override.enabled}
                for analyzer_id, override in settings.overrides.items()
                if override.enabled is not None
            },
        }
    }


def _build_pre_merge_summary(
    rows: list[AnalyzerStatusRow],
    *,
    lockfile_digest_value: str,
    ledger: DispositionLedger | None = None,
    base_comparison_notes: Sequence[str] = (),
) -> str:
    ran = [row for row in rows if row.status in {"passed", "failed"}]
    skipped = [row for row in rows if row.status == "unavailable"]
    errored = [row for row in rows if row.status == "tool-error"]
    idle = [
        row
        for row in ran
        if row.status == "passed" and (row.reason or "").startswith("nothing to scan")
    ]
    parts = [f"{len(ran)} ran"]
    partial = [row for row in ran if row.could_not_run]
    if partial:
        reasons = ", ".join(f"{row.id}: {row.reason or 'did not finish'}" for row in partial)
        parts.append(f"{len(partial)} ran in part ({reasons})")
    if idle:
        # A "nothing to scan" pass judged no input; never let it read as a clean scan.
        reasons = ", ".join(f"{row.id}: {row.reason}" for row in idle)
        parts.append(f"{len(idle)} passed with nothing to scan ({reasons})")
    if errored:
        reasons = ", ".join(f"{row.id}: {row.reason or 'tool error'}" for row in errored)
        parts.append(f"{len(errored)} tool errors ({reasons})")
    if skipped:
        reasons = ", ".join(f"{row.id}: {row.reason or 'skipped'}" for row in skipped)
        parts.append(f"{len(skipped)} skipped ({reasons})")
    if ledger is not None:
        dispositions = ledger.row_summary()
        if dispositions:
            parts.append(dispositions)
    parts.extend(base_comparison_notes)
    parts.append(f"lock {lockfile_digest_value}")
    return "; ".join(parts)


def incomplete_analyzers(rows: Sequence[AnalyzerStatusRow]) -> list[str]:
    """List selected analyzers that supplied no verdict, including timeouts."""
    return [item.id for item in unfinished_analyzers(rows)]


def catalog_scan_status(state: AnalyzerRunState) -> CatalogScanStatus:
    """Return the glanceable catalog-level scan label (D6 / #459).

    ``ran=False`` is always ``unavailable`` — including disabled catalogs,
    no-match diffs, and empty tool rows — even when ``findings`` is empty.
    Findings always win: a catalog that ran and produced findings is
    ``findings``. A catalog that ran, produced no findings and has a
    ``tool-error`` row is ``incomplete`` — an analyzer that crashed is a
    coverage gap, never a clean scan. Only a run with no findings and no tool
    error is ``clean``. Mixed passed + skipped rows with ``ran=True`` are not
    catalog-unavailable.
    """
    if not state.ran:
        return CatalogScanStatus.UNAVAILABLE
    if state.findings:
        return CatalogScanStatus.FINDINGS
    if incomplete_analyzers(state.analyzers):
        return CatalogScanStatus.INCOMPLETE
    return CatalogScanStatus.CLEAN


def _apply_baseline_suppression(
    scoped: list[Finding],
    *,
    repo_root: Path,
    manifests: list[AnalyzerManifest],
    changed_files: list[str],
    diff_text: str,
    base_comparison: str,
    tier: TrustTier,
    base_ref: str | None,
    offline: bool,
    allow_repo_binaries: bool,
    base_run_performed: bool,
    diff_scope: DiffScope | None = None,
    head_succeeded_manifest_ids: frozenset[str] | None = None,
    ledger: DispositionLedger | None = None,
    analyzers_settings: AnalyzersSettings | None = None,
    base_comparison_notes: list[str] | None = None,
    local_review: bool = False,
) -> list[Finding]:
    """Annotate ``introduced_by_pr`` and run base-vs-head suppression when eligible.

    Suppression is decided per analyzer. An analyzer whose base run did not
    succeed (it raised, was skipped or errored) gets none: its head findings
    are all reported with ``introduced_by_pr`` unknown, while analyzers whose
    base run succeeded keep theirs. A base run that raised is appended to
    ``base_comparison_notes`` as ``base comparison incomplete: <id> (<type>)``.
    """
    if not should_run_baseline_suppression(
        diff_text=diff_text,
        base_comparison=base_comparison,
    ):
        return annotate_introduced_by_pr(scoped, base_run_performed=base_run_performed)

    from mergecraft.analyzers.baseline_suppression import (
        DIFF_ONLY_ANALYZER_IDS,
        collect_base_analyzer_findings,
    )

    collection = collect_base_analyzer_findings(
        repo_root=repo_root,
        manifests=manifests,
        changed_files=changed_files,
        head_findings=scoped,
        tier=tier,
        base_ref=base_ref,
        offline=offline,
        allow_repo_binaries=allow_repo_binaries,
        analyzers_settings=analyzers_settings,
        local_review=local_review,
    )
    for analyzer_id, exception_type in collection.failures:
        note = f"base comparison incomplete: {analyzer_id} ({exception_type})"
        logger.warning("baseline suppression: {}", note)
        if base_comparison_notes is not None:
            base_comparison_notes.append(note)
    # A diff-only analyzer never runs at base, so its head success is not owed there.
    expected = (
        head_succeeded_manifest_ids - DIFF_ONLY_ANALYZER_IDS
        if head_succeeded_manifest_ids is not None
        else collection.succeeded_manifest_ids
    )
    if not collection.collected:
        logger.info(
            "baseline suppression: base collection unavailable — leaving introduced_by_pr unknown"
        )
        return annotate_introduced_by_pr(scoped, base_run_performed=base_run_performed)

    candidates: list[tuple[int, Finding]] = list(enumerate(scoped))
    held_back: list[tuple[int, Finding]] = []
    base_findings = collection.findings
    if collection.succeeded_manifest_ids != expected:
        compared = (collection.succeeded_manifest_ids & expected) | DIFF_ONLY_ANALYZER_IDS
        logger.info(
            "baseline suppression: base collection incomplete "
            "(head={} base={}) — no suppression for {}",
            sorted(expected),
            sorted(collection.succeeded_manifest_ids),
            sorted(expected - collection.succeeded_manifest_ids),
        )
        held_back = [(index, item) for index, item in candidates if item.tool not in compared]
        candidates = [(index, item) for index, item in candidates if item.tool in compared]
        base_findings = [item for item in base_findings if item.tool in compared]

    marked = introduced_by_base_diff([item for _index, item in candidates], base_findings)
    suppression = suppress_baseline_findings(
        head_findings=marked,
        base_findings=base_findings,
        diff_text=diff_text,
        base_comparison=base_comparison,
        scope=diff_scope,
        ledger=ledger,
    )
    log_suppression_audit(suppression.audit_trail)
    logger.info(
        "baseline suppression: reported={} suppressed={}",
        len(suppression.reported),
        len(suppression.suppressed),
    )
    if not held_back:
        return suppression.reported
    unsuppressed = annotate_introduced_by_pr(
        [item for _index, item in held_back], base_run_performed=base_run_performed
    )
    position = {id(item): index for (index, _old), item in zip(candidates, marked, strict=True)}
    position.update(
        {id(item): index for (index, _old), item in zip(held_back, unsuppressed, strict=True)}
    )
    return sorted([*suppression.reported, *unsuppressed], key=lambda item: position[id(item)])


def run_analyzer_pipeline(
    *,
    repo_root: Path,
    changed_files: list[str],
    tier: TrustTier,
    diff_text: str = "",
    inline_budget: int | None = None,
    offline: bool = False,
    base_ref: str | None = None,
    shell: str = "restricted",
    mode: AnalyzersMode = "auto",
    event_name: str | None = None,
    event: dict[str, Any] | None = None,
    self_review_level: str = "off",
    analyzers_settings: AnalyzersSettings | None = None,
    settings_resolved_from: str | None = None,
    settings_detail: str | None = None,
    adapter_diff_text: str = "",
    full_changed_paths: list[str] | None = None,
    learnings_text: str | None = None,
    memory_root: Path | None = None,
    local_review: bool = False,
) -> AnalyzerRunState:
    """Run enabled analyzers end-to-end and return scoped, budgeted findings.

    ``shell`` is the run's shell policy (``ctx.payload.shell``). Under
    ``"disabled"`` only manifests whose argv mergeCraft ships are selected, and
    repo-provided binaries may not stand in for the pinned ones (#35, D5).

    ``mode`` is the ``analyzers:`` input (``ctx.analyzers_mode``). It narrows
    *selection* only: ``untrusted-only`` — which ``auto`` resolves to on an
    untrusted run (D8) — evaluates manifests at the untrusted tier and
    withholds those needing repo-provided tooling. Execution still uses the
    derived ``tier``, so a mode can never widen what a run may see (#38).

    ``analyzers_settings`` are the *pinned* analyzer settings (resolved from the PR's
    base by :mod:`mergecraft.analyzers.settings_pin`); ``settings_resolved_from`` /
    ``settings_detail`` record their provenance on the returned state. A PR's own
    ``analyzers.*`` config is never applied to its own review (#942). An untrusted
    run handed no pinned settings resolves them from the base revision or built-in
    defaults (never the checkout) and records that provenance itself.
    ``adapter_diff_text`` is the diff the in-process ``self-silencing`` analyzer reads
    when the caller scoped findings without supplying one.

    ``learnings_text`` and ``memory_root`` are the run's base-pinned review memory: an
    Action run passes the text seeded at run start (base plus this run's verifier
    withdrawals) and the directory the pinned inputs were written to, so a pull
    request's own copies suppress nothing. With ``learnings_text=None`` the trusted
    tier reads the workspace file, which is what the CLI and the offline path use;
    the untrusted tier reads the base revision's copy instead (none when there is
    no base revision to read).
    """
    import os

    from mergecraft.analyzers.sandbox import require_sandbox_for_enabled_shell
    from mergecraft.tracing.tracer import Span, get_tracer_from_settings
    from mergecraft.utils.payload import read_github_event

    require_sandbox_for_enabled_shell(shell=shell)
    resolved_event_name = (
        event_name if event_name is not None else os.environ.get("GITHUB_EVENT_NAME", "")
    )
    resolved_event = event if event is not None else read_github_event()
    run_settings = _pipeline_settings(
        repo_root, analyzers_settings, tier=tier, event=resolved_event, base_ref=base_ref
    )
    settings = run_settings.analyzers
    if settings_resolved_from is None and run_settings.resolved_from is not None:
        settings_resolved_from = run_settings.resolved_from
        settings_detail = run_settings.detail
    tracer = get_tracer_from_settings(run_settings.full)
    if not settings.enabled:
        return AnalyzerRunState(
            ran=False,
            reason=(
                "analyzers disabled in .mergecraft/config.yaml — report the Analyzers "
                "pre-merge row as skipped"
            ),
            settings_resolved_from=settings_resolved_from,
            settings_detail=settings_detail,
        )

    manifests = detect_enabled(
        repo_root=repo_root,
        changed_files=changed_files,
        settings_overrides=_settings_overrides(settings),
        tier=tier,
        event=resolved_event,
    )
    if not manifests:
        return AnalyzerRunState(
            ran=False,
            reason=(
                "no catalog analyzers matched this diff — report the Analyzers pre-merge "
                "row as skipped"
            ),
            settings_resolved_from=settings_resolved_from,
            settings_detail=settings_detail,
        )

    repo_binaries_allowed = allow_repo_provided_binaries(shell=shell, tier=tier)
    effective_mode = resolve_effective_analyzers_mode(mode=mode, tier=tier)
    selection_tier = resolve_selection_tier(mode=effective_mode, tier=tier)
    tier_skip_cause = (
        "analyzers: untrusted-only"
        if selection_tier == "untrusted" and tier == "trusted"
        else "fork PR / pull_request_target"
    )

    with tracer.start_span(
        "mergecraft.analyzers.pipeline",
        attrs_source=lambda: {
            "tier": tier,
            "shell": shell,
            "analyzers.mode": mode,
            "analyzers.effective_mode": effective_mode,
            "analyzers.selection_tier": selection_tier,
            "changed_file_count": len(changed_files),
        },
    ):
        rows: list[AnalyzerStatusRow] = []
        raw_findings: list[Finding] = []
        head_succeeded_manifest_ids: set[str] = set()

        from mergecraft.analyzers.adapters import run_adapter

        decisions = []
        for manifest in manifests:
            decision = evaluate_manifest_for_tier(
                manifest=manifest, tier=selection_tier, cause=tier_skip_cause
            )
            if not decision.skipped:
                decision = evaluate_manifest_for_shell(manifest=manifest, shell=shell)
            if not decision.skipped:
                decision = evaluate_manifest_for_mode(manifest=manifest, mode=effective_mode)
            decisions.append((manifest, decision))

        from mergecraft.analyzers.sandbox import analyzer_run_root

        # Establish the per-process root before worker threads allocate scratch.
        analyzer_run_root()
        if tier == "untrusted":
            from mergecraft.analyzers.execution import neutral_config_dir

            # Prepare shared read-only defaults before any worker sees them.
            neutral_config_dir()

        # Adapters run concurrently; trace status, rows and the disposition ledger
        # are collected on this thread in catalog order. No trust check is deferred.
        with _adapter_pool() as pool:
            pending = {
                manifest.id: pool.submit(
                    copy_context().run,
                    _timed_adapter,
                    partial(
                        run_adapter,
                        tool_id=manifest.id,
                        repo_root=repo_root,
                        changed_files=changed_files,
                        tier=tier,
                        base_ref=base_ref,
                        offline=offline,
                        allow_repo_binaries=repo_binaries_allowed,
                        event_name=resolved_event_name,
                        event=resolved_event,
                        self_review_level=self_review_level,
                        diff_text=diff_text or adapter_diff_text,
                        analyzers_settings=settings,
                    ),
                )
                for manifest, decision in decisions
                if not decision.skipped
            }
            # Detect fatal failures in completion order before collecting rows;
            # an earlier slow tool must not hide a failed later worker.
            for completed in as_completed(pending.values()):
                completed.result()
            for manifest, decision in decisions:
                if decision.skipped:
                    rows.append(
                        AnalyzerStatusRow(
                            id=manifest.id,
                            status="unavailable",
                            reason=decision.reason,
                        )
                    )
                    continue
                execution = pending[manifest.id].result()
                result = execution.outcome
                run_attrs: dict[str, Any] = {
                    "analyzer.id": manifest.id,
                    "analyzer.duration_ms": execution.duration_ms,
                }
                span = tracer.start_span("analyzer.run", attrs_source=_snapshot_attrs(run_attrs))
                if isinstance(result, _AdapterCrash):
                    reason = _crash_reason(result)
                    logger.warning("analyzer {} crashed: {}", manifest.id, reason)
                    rows.append(
                        AnalyzerStatusRow(id=manifest.id, status="tool-error", reason=reason)
                    )
                    run_attrs["analyzer.exit_code"] = 1
                    run_attrs["analyzer.findings_count"] = 0
                    run_attrs["error"] = reason
                    span.set_status("error", reason)
                elif isinstance(result, (KeyError, OSError, ValueError)):
                    logger.info("analyzer {} unavailable: {}", manifest.id, result)
                    rows.append(
                        AnalyzerStatusRow(
                            id=manifest.id,
                            status="unavailable",
                            reason=str(result),
                            could_not_run=True,
                        )
                    )
                    run_attrs["analyzer.exit_code"] = 1
                    run_attrs["analyzer.findings_count"] = 0
                    run_attrs["error"] = str(result)
                    span.set_status("error", str(result))
                else:
                    raw_findings.extend(result.findings)
                    run_attrs["analyzer.exit_code"] = 0
                    run_attrs["analyzer.findings_count"] = 0
                    if result.skipped:
                        rows.append(
                            AnalyzerStatusRow(
                                id=manifest.id,
                                status="tool-error" if result.tool_error else "unavailable",
                                reason=result.skip_reason,
                                could_not_run=result.could_not_run,
                            )
                        )
                        run_attrs["analyzer.skipped"] = True
                    else:
                        findings_count = len(result.findings)
                        head_succeeded_manifest_ids.add(manifest.id)
                        rows.append(
                            AnalyzerStatusRow(
                                id=manifest.id,
                                status="failed" if result.findings else "passed",
                                reason=result.incomplete_reason or result.pass_reason,
                                could_not_run=result.could_not_run,
                                finding_count=findings_count,
                            )
                        )
                        run_attrs["analyzer.findings_count"] = findings_count
                if isinstance(span, Span):
                    span.ts_start_ns = execution.started_ns
                    span.close(ended_ns=execution.ended_ns)
        if tier == "untrusted":
            from mergecraft.analyzers.execution import scanner_config_change_findings

            raw_findings.extend(
                scanner_config_change_findings(
                    changed_files=changed_files, diff_text=diff_text or adapter_diff_text
                )
            )

        # #941 — every raw hit gets a stable id before any stage can remove it; each
        # stage records what it removes, and ``ledger.close`` below marks survivors.
        ledger = DispositionLedger()
        ledger.register_raw(raw_findings)

        pinned_learnings = (
            learnings_text
            if learnings_text is not None
            else _load_learnings(repo_root, tier=tier, event=resolved_event, base_ref=base_ref)
        )
        diff_scope: DiffScope | None = None
        if diff_text.strip():
            diff_scope = parse_diff_scope(diff_text)
            scoped = scope_findings(
                raw_findings,
                diff_text=diff_text,
                repo_root=repo_root,
                learnings_text=pinned_learnings,
                scope=diff_scope,
                ledger=ledger,
                changed_paths=full_changed_paths
                if full_changed_paths is not None
                else changed_files,
            )
        else:
            scoped = suppress_withdrawn_findings(raw_findings, pinned_learnings, ledger=ledger)

        from mergecraft.utils.learnings import apply_repo_memory_to_findings

        scoped = apply_repo_memory_to_findings(
            scoped,
            repo_root=repo_root,
            trust_tier=tier,
            ledger=ledger,
            memory_root=memory_root,
        )

        base_run = base_comparison_available(
            base_comparison=settings.base_comparison,
            offline=offline,
        )
        base_comparison_notes: list[str] = []
        scoped = _apply_baseline_suppression(
            scoped,
            repo_root=repo_root,
            manifests=manifests,
            changed_files=changed_files,
            diff_text=diff_text,
            base_comparison=settings.base_comparison,
            tier=tier,
            base_ref=base_ref,
            offline=offline,
            allow_repo_binaries=repo_binaries_allowed,
            base_run_performed=base_run,
            diff_scope=diff_scope,
            head_succeeded_manifest_ids=frozenset(head_succeeded_manifest_ids),
            ledger=ledger,
            analyzers_settings=settings,
            base_comparison_notes=base_comparison_notes,
            local_review=local_review,
        )

        # Analyzer path: dedupe only — rubric/causality stay on agent findings.
        clustered = dedupe_findings(cluster_findings(scoped, ledger=ledger), ledger=ledger)
        ledger.close(clustered)
        if ledger.orphans():
            logger.warning(
                "analyzers: {} raw hit(s) ended without a recorded disposition: {}",
                len(ledger.orphans()),
                ", ".join(ledger.orphans()),
            )
        budget = inline_budget if inline_budget is not None else resolve_inline_budget(settings)
        placement = place_findings(clustered, inline_budget=budget)

        serialized = [_serialize_finding(f) for f in clustered]
        inline_short_ids = placement.short_ids
        inline_payload: list[dict[str, Any]] = []
        for item in placement.inline:
            if isinstance(item, Finding):
                payload: dict[str, Any] = {
                    "finding": _serialize_finding(item),
                    "inlineBody": format_analyzer_inline_body(
                        item,
                        short_id=inline_short_ids.get(item.fingerprint),
                    ),
                    "path": item.path,
                }
                if item.start_line is not None:
                    payload["line"] = item.start_line
                inline_payload.append(payload)

        lock_path = repo_root / ".mergecraft" / "analyzers.lock"
        digest = lock_digest(lock_path)
        summary = _build_pre_merge_summary(
            rows,
            lockfile_digest_value=digest,
            ledger=ledger,
            base_comparison_notes=base_comparison_notes,
        )
        deferred_findings = [finding_to_deferred_row(finding) for finding in placement.deferred]

        executed = [row for row in rows if row.status in {"passed", "failed"}]
        if not executed:
            run_state = AnalyzerRunState(
                ran=False,
                reason=(
                    (
                        "no enabled analyzer produced a verdict (some exited with a "
                        "tool-error, the rest were skipped) — report the Analyzers "
                        "pre-merge row as not run, not passed"
                    )
                    if any(row.status == "tool-error" for row in rows)
                    else (
                        "every enabled analyzer was skipped in this environment — report the "
                        "Analyzers pre-merge row as skipped, not failed"
                    )
                ),
                analyzers=rows,
                findings=serialized,
                inline=inline_payload,
                mechanical_section=placement.mechanical_section,
                deferred_findings=deferred_findings,
                pre_merge_summary=summary,
                lockfile_digest=digest,
                dispositions=ledger,
                settings_resolved_from=settings_resolved_from,
                settings_detail=settings_detail,
            )
            sync_deferred_section(run_state)
            return run_state

        run_state = AnalyzerRunState(
            ran=True,
            analyzers=rows,
            findings=serialized,
            inline=inline_payload,
            mechanical_section=placement.mechanical_section,
            deferred_findings=deferred_findings,
            pre_merge_summary=summary,
            lockfile_digest=digest,
            dispositions=ledger,
            settings_resolved_from=settings_resolved_from,
            settings_detail=settings_detail,
        )
        sync_deferred_section(run_state)
        return run_state


def analyzer_run_metadata(*, tool_id: str, result: object) -> dict[str, str]:
    """Return review metadata naming the tool version and config that ran (D5/C1.5)."""
    from mergecraft.analyzers.adapters import AdapterRunResult

    if not isinstance(result, AdapterRunResult):
        return {}
    version_note = result.version_note or ""
    config_note = result.config_note or ""
    payload: dict[str, str] = {}
    if version_note:
        payload["version_note"] = version_note
        payload["version"] = version_note
    if config_note:
        payload["config"] = config_note
    if tool_id:
        payload["tool"] = tool_id
    return payload


__all__ = [
    "CatalogScanStatus",
    "analyzer_run_metadata",
    "catalog_scan_status",
    "filter_for_review",
    "run_analyzer_pipeline",
]
