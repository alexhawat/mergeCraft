"""Analyzer MCP tools — run catalog analyzers and retrieve scoped findings."""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger

from mergecraft.analyzers.dispositions import DispositionLedger
from mergecraft.analyzers.unfinished import analyzer_summary
from mergecraft.diff.sections import read_patch
from mergecraft.evidence.merge import merge_finding_records
from mergecraft.mcp.shared import ToolClass, execute, tool
from mergecraft.mcp.tool_state import (
    AnalyzerRunKey,
    AnalyzerRunState,
    AnalyzerStatusRow,
    analyzer_run_key,
    primary_repo_state,
)
from mergecraft.modes._api_only_scope import API_ONLY_SCOPE, API_ONLY_SCOPE_GUIDANCE
from mergecraft.utils.blocking import run_blocking

if TYPE_CHECKING:
    from mergecraft.mcp.context import ToolContext
    from mergecraft.mcp.shared import ToolSpec


def _authorized_repo_dirs(ctx: ToolContext) -> tuple[Path, ...]:
    """Resolved checkout directories this run may read (AN-D5).

    ``init_tool_state`` stores the raw ``dir`` string per repo, so both sides of
    every comparison below are resolved before they are compared.
    """
    return tuple(Path(repo.dir).resolve() for repo in ctx.tool_state.repos.values())


def _confine_repo_root(ctx: ToolContext, repo_root: Path) -> Path:
    """Resolve ``repo_root`` or raise ``ValueError`` if it is not a registered checkout.

    AN-D5 — this is an *equality* check against ``tool_state.repos[*].dir``, not
    a containment check: a directory merely *under* a registered checkout is not
    a registered checkout, and reading it would load settings from a tree the
    run never checked out.
    """
    resolved = repo_root.resolve()
    if resolved not in _authorized_repo_dirs(ctx):
        msg = (
            f"repo_root {str(repo_root)!r} is not a registered checkout directory; "
            "run_analyzers only reads a repo dir registered in tool_state.repos"
        )
        raise ValueError(msg)
    return resolved


def _load_diff_text(diff_path: Path | None, *, ctx: ToolContext) -> str:
    """Read a supplied diff, or raise a named ``ValueError`` (AN-D5 / AN-D6).

    ``None`` means no diff was supplied, so the pipeline runs unscoped. A
    *supplied* path is rejected — never silently ignored — unless, symlinks
    followed, it resolves under a registered checkout dir or ``ctx.tmpdir``, is
    a regular file, and decodes as strict UTF-8. Each failure names the check.
    """
    if diff_path is None:
        return ""
    resolved = diff_path.resolve()
    roots = list(_authorized_repo_dirs(ctx))
    if ctx.tmpdir:
        roots.append(Path(ctx.tmpdir).resolve())
    if not any(resolved.is_relative_to(root) for root in roots):
        msg = (
            f"diff_path {str(diff_path)!r} resolves outside the authorized roots "
            "(a registered checkout dir or the run tmpdir)"
        )
        raise ValueError(msg)
    if not resolved.is_file():
        msg = f"diff_path {str(diff_path)!r} is not a regular file"
        raise ValueError(msg)
    try:
        return read_patch(resolved)
    except UnicodeDecodeError as error:
        msg = f"diff_path {str(diff_path)!r} is not valid UTF-8"
        raise ValueError(msg) from error


def _state_diff_text(ctx: ToolContext) -> str:
    """The checkout's recorded full-PR diff, for analyzers that read the diff itself."""
    raw = primary_repo_state(ctx.tool_state).diff_path
    if not raw:
        return ""
    try:
        return read_patch(Path(raw))
    except (OSError, UnicodeDecodeError):
        return ""


def _resolve_tier(ctx: ToolContext, repo_root: Path | None = None) -> str:
    """The tier analyzers execute at.

    The Gemini reviewer's analyzers run as on the untrusted tier, with the
    checkout mounted read-only, so nothing they do can bring a file into the
    tree the CLI would load as its own instructions. Every other caller's run
    at the run's own tier, Gemini run or not.
    """
    del repo_root
    from mergecraft.mcp.gemini_tree_guard import gemini_reads_only

    if gemini_reads_only():
        return "untrusted"
    return ctx.trust_tier


def _merge_analyzer_segments(
    segments: dict[AnalyzerRunKey | None, AnalyzerRunState],
    *,
    latest: AnalyzerRunState,
) -> AnalyzerRunState:
    """Return one ``AnalyzerRunState`` carrying every retained segment's evidence.

    N2 / D9 — analyzer findings are additive across scopes. A rerun over a
    different covered-file selection must not erase a finding produced for a
    file it never looked at, so the merged view is the union of every retained
    segment. Compatible duplicate occurrences retain their strongest severity
    and evidence; contradictory attribution stays explicit. Descriptive fields
    take the most recent non-empty value, since they describe the latest run
    rather than the union; that includes each analyzer's status row, which
    is taken from the newest segment that reports it (first-seen position).
    """
    if len(segments) == 1:
        return next(iter(segments.values()))
    findings: list[dict[str, Any]] = []
    inline: list[dict[str, Any]] = []
    deferred: list[dict[str, Any]] = []
    analyzers: dict[str, AnalyzerStatusRow] = {}
    verified: set[str] = set()
    mechanical_section: str | None = None
    deferred_section: str | None = None
    pre_merge_summary: str | None = None
    lockfile_digest: str | None = None
    ledger: DispositionLedger | None = None
    for segment in segments.values():
        findings.extend(segment.findings)
        inline.extend(segment.inline)
        deferred.extend(segment.deferred_findings)
        for status_row in segment.analyzers:
            # Segments iterate oldest-first: a later row supersedes (#1321).
            analyzers[status_row.id] = status_row
        verified |= set(segment.verified_ids)
        mechanical_section = segment.mechanical_section or mechanical_section
        deferred_section = segment.deferred_section or deferred_section
        pre_merge_summary = segment.pre_merge_summary or pre_merge_summary
        lockfile_digest = segment.lockfile_digest or lockfile_digest
        if segment.dispositions is not None:
            if ledger is None:
                ledger = DispositionLedger()
            ledger.merge(segment.dispositions)
    scope = latest.covered_scope or latest.key
    return AnalyzerRunState(
        ran=any(segment.ran for segment in segments.values()),
        reason=latest.reason,
        analyzers=list(analyzers.values()),
        findings=merge_finding_records(findings),
        inline=merge_finding_records(inline, inline=True),
        mechanical_section=mechanical_section,
        deferred_section=deferred_section,
        deferred_findings=merge_finding_records(deferred),
        pre_merge_summary=pre_merge_summary,
        lockfile_digest=lockfile_digest,
        verified_ids=verified,
        key=scope,
        covered_scope=scope,
        dispositions=ledger,
        settings_resolved_from=latest.settings_resolved_from,
        settings_detail=latest.settings_detail,
    )


def _store_run_state(ctx: ToolContext, state: AnalyzerRunState) -> None:
    """Retain a run's evidence by covered scope (N2 / D9).

    ``verified_ids`` has always been additive across calls; findings are made
    equally additive here. A rerun supersedes only the segment(s) whose covered
    scope is equivalent to this run's, and an unavailable run supersedes
    nothing. ``analyzer_run`` is then rebuilt as the merged view so every
    downstream consumer (the gate, the packet, ``analyzer_findings``) reads the
    retained set rather than the last write.
    """
    from mergecraft.findings.ledger import record_deferred_from_analyzer_run

    tool_state = ctx.tool_state
    session_ids = set(tool_state.verified_ids)
    prior = tool_state.analyzer_run
    if prior is not None:
        session_ids |= set(prior.verified_ids)
    state.verified_ids = set(state.verified_ids) | session_ids
    tool_state.verified_ids = session_ids | set(state.verified_ids)

    scope = state.covered_scope or state.key
    segments = tool_state.analyzer_evidence
    if prior is not None and state is prior and scope in segments:
        # The reuse fast-path handed back the already-retained view; there is
        # nothing new to merge.
        record_deferred_from_analyzer_run(tool_state, state)
        return
    if state.ran:
        # Equivalent covered scope — supersede it. Any other scope's evidence
        # survives (D9).
        segments.pop(scope, None)
        segments[scope] = state
    else:
        # An unavailable run produced no evidence for its scope, so it may not
        # replace a segment that did. It is recorded only where no evidence
        # exists yet.
        segments.setdefault(scope, state)
    tool_state.analyzer_run = _merge_analyzer_segments(segments, latest=state)
    record_deferred_from_analyzer_run(tool_state, state)


def _pinned_learnings_text(ctx: ToolContext) -> str:
    """Read this run's seeded learnings copy leniently.

    The seed was written at run start from the pinned operator inputs; a run
    whose seed is gone reviews with no learnings rather than falling back to the
    checkout the pull request controls.
    """
    path = ctx.tool_state.learnings_file_path
    if not path:
        logger.warning("analyzers: no seeded learnings file for this run — reviewing none")
        return ""
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError as err:
        logger.warning("analyzers: seeded learnings file {} unreadable: {}", path, err)
        return ""


API_ONLY_SKIP_REASON = (
    "head not materialized: the PR head could not be fetched, so the local "
    "tree is not the reviewed revision (api-only scope)"
)


def run_analyzers_tool(ctx: ToolContext) -> ToolSpec:
    async def _run_in_scope(params: dict[str, Any]) -> dict[str, Any]:
        if ctx.tool_state.review_scope == API_ONLY_SCOPE:
            # The PR head was never materialized, so the local tree is the base or
            # an earlier head. Scanning it would attribute findings to code that
            # is not in the reviewed revision.
            logger.info("analyzers: skipped, {}", API_ONLY_SKIP_REASON)
            # Record the attempt: the verification gate counts a ran=False pass.
            _store_run_state(ctx, AnalyzerRunState(ran=False, reason=API_ONLY_SKIP_REASON))
            return {
                "ran": False,
                "reason": API_ONLY_SKIP_REASON,
                "analyzers": [],
                "findingCount": 0,
                "scopeNotice": API_ONLY_SCOPE_GUIDANCE,
            }
        state = primary_repo_state(ctx.tool_state)
        repo_root = _confine_repo_root(ctx, Path(params.get("repo_root") or state.dir))
        changed = [str(f) for f in (params.get("changed_files") or [])]
        diff_path = params.get("diff_path")
        diff_text = _load_diff_text(Path(diff_path) if diff_path else None, ctx=ctx)

        # #942 — analyzer settings come from the PR's base, never the head checkout.
        from mergecraft.analyzers.settings_pin import resolve_pinned_analyzer_settings_async

        pinned = await resolve_pinned_analyzer_settings_async(ctx, repo_root)
        settings = pinned.settings
        offline = ctx.payload.event.trigger == "unknown"
        from mergecraft.analyzers.pipeline import run_analyzer_pipeline

        base_ref = params.get("base_ref")
        if base_ref is not None:
            base_ref = str(base_ref).strip() or None

        # An offline `mergecraft review` already ran this pipeline as a pre-pass
        # and recorded the inputs it used. Reuse that result when every keyed
        # input matches, rather than provisioning and executing every analyzer a
        # second time over the same diff. No recorded key — the GitHub Action
        # path, which has no pre-pass — always runs the pipeline.
        request_key = analyzer_run_key(
            repo_root=repo_root,
            changed_files=changed,
            tier=_resolve_tier(ctx, Path(repo_root)),
            shell=str(ctx.payload.shell),
            mode=ctx.analyzers_mode,
            inline_budget=settings.inline_budget,
            offline=offline,
            base_ref=base_ref,
            diff_text=diff_text,
        )
        pinned_memory_root = ctx.tool_state.operator_inputs_root
        pinned_learnings = _pinned_learnings_text(ctx) if pinned_memory_root is not None else None
        prior = ctx.tool_state.analyzer_run
        prior_key = prior.key if prior is not None else None
        if prior is not None and prior_key is not None and prior_key.matches(request_key):
            logger.info("analyzers: reusing pre-computed run (inputs unchanged)")
            run_state = prior
        else:
            from mergecraft.analyzers.resolve import withhold_repo_tools
            from mergecraft.mcp.gemini_tree_guard import (
                GEMINI_READ_ONLY_REASON,
                gemini_reads_only,
                in_place_operation,
            )

            tier = _resolve_tier(ctx, Path(repo_root))
            if gemini_reads_only():
                scope: Any = withhold_repo_tools(GEMINI_READ_ONLY_REASON)
            elif tier != "untrusted":
                # Another reviewer's analyzers run in place (writable checkout)
                # exactly as they would without a Gemini run; a Gemini run on
                # this tree ends when they register.
                scope = in_place_operation(ctx, Path(repo_root), "run_analyzers")
            else:
                scope = contextlib.nullcontext()
            with scope:
                run_state = await run_blocking(
                    run_analyzer_pipeline,
                    repo_root=repo_root,
                    changed_files=changed,
                    full_changed_paths=primary_repo_state(ctx.tool_state).full_changed_paths,
                    tier=_resolve_tier(ctx, Path(repo_root)),  # type: ignore[arg-type]  # — _resolve_tier returns str; run_analyzer_pipeline expects AnalyzerTier literal
                    diff_text=diff_text,
                    inline_budget=settings.inline_budget,
                    offline=offline,
                    base_ref=base_ref,
                    # #35 — the surface now registers under `shell: disabled`, so the
                    # shell has to reach manifest selection or the withhold is lost.
                    shell=str(ctx.payload.shell),
                    # #38 — likewise the mode: `untrusted-only` (and the `auto` that
                    # resolves to it on untrusted runs) only narrows selection if it
                    # actually reaches the pipeline.
                    mode=ctx.analyzers_mode,
                    self_review_level=str(ctx.tool_state.trust_self_review_level or "off"),
                    analyzers_settings=settings,
                    settings_resolved_from=pinned.resolved_from,
                    settings_detail=pinned.detail,
                    adapter_diff_text=diff_text or _state_diff_text(ctx),
                    # The base-pinned review memory, when the run start resolved one:
                    # the seeded file (base plus this run's withdrawals) and the root
                    # the pinned inputs were written to.
                    learnings_text=pinned_learnings,
                    memory_root=pinned_memory_root,
                    local_review=ctx.local_review,
                )
            # N2 / D9 — record the covered selection this run is evidence for so
            # a later partial rerun supersedes only an equivalent scope.
            run_state.covered_scope = request_key
        run_state.settings_resolved_from = pinned.resolved_from
        run_state.settings_detail = pinned.detail
        _store_run_state(ctx, run_state)

        payload: dict[str, Any] = {
            "ran": run_state.ran,
            "analyzers": [
                {
                    "id": row.id,
                    "status": row.status,
                    "reason": row.reason,
                    "findingCount": row.finding_count,
                }
                for row in run_state.analyzers
            ],
            "findingCount": len(run_state.findings),
            "preMergeSummary": analyzer_summary(run_state),
            "lockfileDigest": run_state.lockfile_digest,
        }
        from mergecraft.analyzers.pipeline import catalog_scan_status

        scan_status = catalog_scan_status(run_state)
        payload["catalogScanStatus"] = str(scan_status)
        if run_state.dispositions is not None:
            summary = run_state.dispositions.summary()
            payload["dispositions"] = {
                "raw": summary.raw,
                "kept": summary.kept,
                "merged": summary.merged,
                "downgraded": summary.downgraded,
                "droppedByStage": summary.dropped_by_stage,
                "orphanedHitIds": summary.orphaned,
                "withheldFindings": list(run_state.dispositions.withheld.values()),
            }
        if not run_state.ran:
            payload["reason"] = run_state.reason or "analyzer catalog unavailable"
        if run_state.mechanical_section:
            payload["mechanicalSection"] = run_state.mechanical_section
        if run_state.deferred_section:
            payload["deferredSection"] = run_state.deferred_section
        logger.info(
            "analyzers: ran={} tools={} findings={} catalog={}",
            run_state.ran,
            len(run_state.analyzers),
            len(run_state.findings),
            scan_status,
        )
        return payload

    async def _run(params: dict[str, Any]) -> dict[str, Any]:
        from mergecraft.analyzers.sandbox import isolated_analyzer_run_root

        async with ctx.tool_state.checkout_operation_lock:
            with isolated_analyzer_run_root():
                return await _run_in_scope(params)

    return tool(
        name="run_analyzers",
        tool_class=ToolClass.ANALYSIS,
        timeout_ms=600_000,
        description=(
            "Run mergeCraft catalog analyzers over the changed files and return per-analyzer "
            "status plus normalized findings scoped to the diff. Returns ran:false when no "
            "analyzer matched the diff or every enabled analyzer was skipped in this "
            "environment — report the Analyzers pre-merge row as skipped, never as a finding. "
            "Only analyzer findings with status failed carry review signal; unavailable means "
            "the tool did not run here."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "changed_files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Repo-relative paths changed by the PR.",
                },
                "repo_root": {
                    "type": "string",
                    "description": (
                        "Optional repo root override. Must resolve to a directory this run "
                        "already registered as a checkout; any other path is rejected and no "
                        "analyzer runs."
                    ),
                },
                "diff_path": {
                    "type": "string",
                    "description": (
                        "Optional on-disk unified diff for scoping findings to hunks. Must "
                        "resolve under a registered checkout dir or the run tmpdir, be a "
                        "regular file, and be valid UTF-8; any other supplied path is "
                        "rejected rather than silently ignored."
                    ),
                },
                "base_ref": {
                    "type": "string",
                    "description": (
                        "Optional git base ref for differential contract analyzers "
                        "(oasdiff, squawk, buf). Defaults to fixture-base companions or "
                        "the repo merge base when available."
                    ),
                },
            },
            "additionalProperties": False,
        },
        execute=execute(_run, "run_analyzers"),
    )


def analyzer_findings_tool(ctx: ToolContext) -> ToolSpec:
    async def _run(params: dict[str, Any]) -> dict[str, Any]:
        run_state = ctx.tool_state.analyzer_run
        if run_state is None:
            return {
                "available": False,
                "reason": "call run_analyzers first",
                "findings": [],
                "inline": [],
            }
        omit_pending_major = bool(params.get("verified_only"))
        findings = list(run_state.findings)
        inline = list(run_state.inline)
        if omit_pending_major:
            from mergecraft.analyzers.finding import Finding
            from mergecraft.analyzers.review_gate import filter_for_review

            finding_objs = [Finding.model_validate(row) for row in findings]
            published = filter_for_review(
                finding_objs,
                verified_ids=set(run_state.verified_ids),
                require_verification=True,
            )
            published_fps = {item.fingerprint for item in published}
            findings = [row for row in findings if row.get("fingerprint") in published_fps]
            inline = [
                row for row in inline if row.get("finding", {}).get("fingerprint") in published_fps
            ]
        return {
            "available": True,
            "ran": run_state.ran,
            "findings": findings,
            "inline": inline,
            "mechanicalSection": run_state.mechanical_section,
            "deferredSection": run_state.deferred_section,
            "preMergeSummary": analyzer_summary(run_state),
            "lockfileDigest": run_state.lockfile_digest,
        }

    return tool(
        name="analyzer_findings",
        tool_class=ToolClass.ANALYSIS,
        description=(
            "Retrieve the scoped, clustered, budgeted analyzer finding set retained across "
            "every run_analyzers call this session — a later partial rerun does not drop "
            "findings for files it did not cover. Inline bodies include tool/rule citations "
            "and confidence tags. Use this for placement instead of re-deriving findings "
            "from raw tool output."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "verified_only": {
                    "type": "boolean",
                    "description": (
                        "When true, omit Critical/Major findings pending verification (D11)."
                    ),
                }
            },
            "additionalProperties": False,
        },
        execute=execute(_run, "analyzer_findings"),
    )


__all__ = [
    "analyzer_findings_tool",
    "run_analyzers_tool",
]
