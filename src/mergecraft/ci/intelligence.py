"""Orchestrate CI intelligence from provider output to review payload (K3 MCP seam)."""

from __future__ import annotations

import re
import zipfile
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from loguru import logger

from mergecraft.ci.archive_bounds import extract_sarif_documents
from mergecraft.ci.base_runs import (
    BaseRunsCollection,
    base_branch_from_event,
    collect_base_branch_runs,
)
from mergecraft.ci.providers.github_actions import GitHubActionsProvider
from mergecraft.scm.github import github_client_from_scm
from mergecraft.utils import gha_log

if TYPE_CHECKING:
    from mergecraft.analyzers.finding import Finding
    from mergecraft.ci.review import CiClusterReport, CiReviewStats
    from mergecraft.mcp.context import ToolContext
    from mergecraft.utils.github import GitHubClient

_COMMAND_HINT = re.compile(r"(make\s+\S+|uv run\s+\S+|pytest[^\n]*)")
_GITHUB_PROVIDER = GitHubActionsProvider()


def warn_ci_evidence(message: str) -> None:
    """Log CI evidence warnings to loguru and GitHub Actions workflow commands."""
    logger.warning(message)
    gha_log.warning(message)


def provider_jobs_to_raw_failures(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert ``get_check_suite_logs`` job rows to normalize-ready raw failures."""
    failures: list[dict[str, Any]] = []
    for job in jobs:
        excerpt = job.get("excerpt") or {}
        log_excerpt = str(excerpt.get("content") or "")
        command = ""
        for entry in job.get("log_index") or []:
            text = str(entry.get("content", ""))
            match = _COMMAND_HINT.search(text)
            if match:
                command = match.group(1)
                break
        if not command:
            match = _COMMAND_HINT.search(log_excerpt)
            if match:
                command = match.group(1)
        failures.append(
            {
                "job_name": job.get("job_name"),
                "job_id": job.get("job_id"),
                "step_name": "workflow",
                "command": command,
                "exit_code": 1,
                "log_excerpt": log_excerpt,
                "artifacts": [],
                "retry_state": None,
            }
        )
    return failures


def build_ci_intelligence_payload(
    reports: list[CiClusterReport],
    stats: CiReviewStats,
    overflow: int,
    *,
    raw_failures: list[dict[str, Any]] | None = None,
    fix_suggestions: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Build the stable MCP/review payload from clustered CI intelligence."""
    from mergecraft.ci.review import (
        build_ci_pre_merge_summary,
        build_ci_review_comments,
        render_ci_failures_section,
    )

    clustered = [report.finding for report in reports]
    flaky_verdicts = {report.finding.fingerprint: report.flaky for report in reports}
    blame_verdicts = {report.finding.fingerprint: report.blame for report in reports}
    failure_excerpts = {report.finding.fingerprint: report.excerpt for report in reports}

    section = render_ci_failures_section(
        clustered,
        raw_failures=raw_failures,
        overflow=overflow,
        flaky_verdicts=flaky_verdicts,
        blame_verdicts=blame_verdicts,
        failure_excerpts=failure_excerpts,
    )
    comments = build_ci_review_comments(reports, fix_suggestions=fix_suggestions)
    return {
        "section": section,
        "preMergeSummary": build_ci_pre_merge_summary(stats),
        "comments": comments,
        "stats": {
            "failureCount": stats.failure_count,
            "clusterCount": stats.cluster_count,
            "flakyCount": stats.flaky_count,
            "prAttributedCount": stats.pr_attributed_count,
            "unattributedCount": stats.unattributed_count,
            "truncated": stats.truncated,
            "overflow": overflow,
        },
        "clusters": [
            {
                "fingerprint": report.finding.fingerprint,
                "message": report.finding.message,
                "flakyVerdict": report.flaky.classification,
                "flakySummary": report.flaky.summary,
                "blameVerdict": report.blame.attribution,
                "blameSummary": report.blame.summary,
                "affectedJobs": list(report.finding.evidence),
            }
            for report in reports
        ],
    }


def intelligence_from_failures(
    failures: list[dict[str, Any]],
    *,
    pr_diff_paths: list[str] | None = None,
    base_branch_runs: list[dict[str, Any]] | None = None,
    retry_attempts: dict[str, list[dict[str, Any]]] | None = None,
    base_branch_status: str | None = None,
    fix_suggestions: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Run the full CI intelligence pipeline on normalized/raw fixture failures."""
    from mergecraft.ci.review import analyze_ci_failures

    reports, stats, overflow = analyze_ci_failures(
        failures,
        pr_diff_paths=pr_diff_paths,
        base_branch_runs=base_branch_runs,
        retry_attempts=retry_attempts,
        base_branch_status=base_branch_status,
    )
    payload = build_ci_intelligence_payload(
        reports,
        stats,
        overflow,
        raw_failures=failures,
        fix_suggestions=fix_suggestions,
    )
    payload["available"] = bool(failures)
    return payload


def _sarif_documents(archive: bytes) -> list[str]:
    """Return every SARIF document inside an artifact zip."""
    try:
        return extract_sarif_documents(archive)
    except (zipfile.BadZipFile, OSError, KeyError) as err:
        logger.warning("ci evidence: unreadable SARIF artifact archive — {}", err)
        return []


def _unavailable_ci_intelligence(
    *,
    reason: str,
    sarif_finding_count: int = 0,
) -> dict[str, Any]:
    """Fail-closed CI intelligence when listing failed or no failed jobs exist."""
    return {
        "available": False,
        "reason": reason,
        "section": "",
        "preMergeSummary": "",
        "comments": [],
        "sarifFindingCount": sarif_finding_count,
        "stats": {
            "failureCount": 0,
            "clusterCount": 0,
            "flakyCount": 0,
            "prAttributedCount": 0,
            "unattributedCount": 0,
            "truncated": False,
            "overflow": 0,
        },
        "clusters": [],
    }


async def collect_ci_sarif_findings(
    ctx: ToolContext,
    *,
    client: GitHubClient,
    runs: list[dict[str, Any]],
) -> list[Finding]:
    """Ingest SARIF the consumer's CI already produced, for declared artifacts only.

    Opt-in by construction: with no ``ciEvidence.sarifArtifacts`` declared this
    makes no API call at all. Every failure is logged and swallowed — SARIF is a
    supplementary evidence source and must never take a review down with it.
    ``client`` and ``runs`` are required: ``run_ci_intelligence`` lists the
    check suite once and passes both in. This function does not re-bind a
    client or re-list runs.
    """
    wanted = {name.strip() for name in ctx.ci_sarif_artifacts if name.strip()}
    if not wanted:
        return []

    from mergecraft.ci.evidence import sarif_findings
    from mergecraft.mcp.tool_state import primary_repo_state

    repo_root = Path(primary_repo_state(ctx.tool_state).dir)
    findings: list[Finding] = []

    for run in runs:
        run_id = run.get("id")
        if not isinstance(run_id, int):
            continue
        try:
            listed = await ctx.scm.list_workflow_run_artifacts(
                ctx.repo.owner, ctx.repo.name, run_id
            )
        except Exception as listing_err:
            warn_ci_evidence(f"ci evidence: SARIF listing failed for run {run_id} — {listing_err}")
            continue
        if listed.incomplete:
            warn_ci_evidence(
                f"ci evidence: SARIF listing truncated for run {run_id} — not treating as complete"
            )
            continue
        for artifact in listed.items:
            name = str(artifact.get("name") or "")
            artifact_id = artifact.get("id")
            if name not in wanted or not isinstance(artifact_id, int):
                continue
            try:
                archive = await client.download_artifact_zip(
                    ctx.repo.owner, ctx.repo.name, artifact_id
                )
                for document in _sarif_documents(archive):
                    findings.extend(sarif_findings(document, artifact=name, repo_root=repo_root))
            except Exception as artifact_err:
                warn_ci_evidence(
                    f"ci evidence: SARIF artifact {name} ingest failed — {artifact_err}"
                )
                continue
    return findings


def _with_base_run_evidence(finding: Finding, rows: list[dict[str, Any]]) -> Finding:
    """Append the base runs that matched this cluster's fingerprint to its evidence."""
    lines = [
        f"base-branch run {row.get('run_id')} ({row.get('ref')}) concluded {row.get('conclusion')}"
        for row in rows
        if str(row.get("fingerprint") or "") == finding.fingerprint
    ]
    if not lines:
        return finding
    return finding.model_copy(update={"evidence": [*finding.evidence, *lines]})


_ACTIONS_APP_SLUG = "github-actions"
_ACTION_RUN_URL_RE = re.compile(r"/actions/runs/(\d+)")
_FAILED_RUN_CONCLUSIONS = frozenset(
    {"failure", "timed_out", "action_required", "startup_failure", "cancelled"}
)


def _is_own_workflow_run(run: Mapping[str, Any]) -> bool:
    """Whether ``run`` is one of the repository's own workflow runs."""
    event = str(run.get("event") or "").strip().casefold()
    if event == "dynamic":
        return False
    path = str(run.get("path") or "").strip()
    if not path:
        return False
    parts = PurePosixPath(path).parts
    return (
        len(parts) >= 3 and parts[0] == ".github" and parts[1] == "workflows" and ".." not in parts
    )


def _workflow_run_origin_kind(run: Mapping[str, Any]) -> str:
    """Classify a workflow run as ``own``, ``foreign``, or ``unknown``.

    A run missing ``path`` or ``event`` cannot prove a foreign origin, so it
    stays ``unknown`` and keeps today's conservative classification.
    """
    path = str(run.get("path") or "").strip()
    event = str(run.get("event") or "").strip().casefold()
    if not path or not event:
        return "unknown"
    if _is_own_workflow_run(run):
        return "own"
    return "foreign"


def _workflow_run_failed(run: Mapping[str, Any]) -> bool:
    return str(run.get("conclusion") or "").strip().lower() in _FAILED_RUN_CONCLUSIONS


def _check_run_failed(check_run: Mapping[str, Any]) -> bool:
    status = str(check_run.get("status") or "completed").strip().lower()
    return status == "completed" and _workflow_run_failed(check_run)


def _workflow_run_name(run: Mapping[str, Any]) -> str:
    return str(run.get("name") or "").strip()


def _workflow_run_origin(run: Mapping[str, Any]) -> str:
    event = str(run.get("event") or "").strip() or "unknown"
    path = str(run.get("path") or "").strip() or "unknown"
    return f"workflow run event `{event}`, path `{path}`"


def _check_run_suite_id(check_run: Mapping[str, Any]) -> int | None:
    suite = check_run.get("check_suite")
    if isinstance(suite, Mapping) and isinstance(suite.get("id"), int):
        return int(suite["id"])
    flat = check_run.get("check_suite_id")
    return int(flat) if isinstance(flat, int) else None


def _check_run_run_id(check_run: Mapping[str, Any]) -> int | None:
    for key in ("details_url", "html_url", "external_id"):
        match = _ACTION_RUN_URL_RE.search(str(check_run.get(key) or ""))
        if match:
            return int(match.group(1))
    external = str(check_run.get("external_id") or "")
    prefix = external.split(":", 1)[0]
    return int(prefix) if prefix.isdigit() else None


def _check_run_foreign_origin(
    check_run: Mapping[str, Any],
    *,
    own_run_ids: set[int],
    own_suite_ids: set[int],
    foreign_run_ids: set[int],
    foreign_suite_ids: set[int],
) -> str | None:
    """Return a foreign-origin description, or ``None`` when own or undecidable."""
    app = check_run.get("app")
    app_slug = str(app.get("slug") or "").strip().casefold() if isinstance(app, Mapping) else ""
    if app_slug != _ACTIONS_APP_SLUG:
        return f"app `{app_slug or 'unknown'}`"
    suite_id = _check_run_suite_id(check_run)
    run_id = _check_run_run_id(check_run)
    if (suite_id is not None and suite_id in own_suite_ids) or (
        run_id is not None and run_id in own_run_ids
    ):
        return None
    if suite_id is not None and suite_id in foreign_suite_ids:
        return f"GitHub Actions check run for a non-repository workflow (suite `{suite_id}`)"
    if run_id is not None and run_id in foreign_run_ids:
        return f"GitHub Actions check run for a non-repository run `{run_id}`"
    # No positive link to a foreign run: keep today's conservative classification.
    return None


def _check_run_foreign_candidate(
    check_run: Mapping[str, Any],
    *,
    foreign_run_ids: set[int],
    foreign_suite_ids: set[int],
) -> bool:
    """Whether a failed check run might be foreign and needs the rules listing."""
    if not _check_run_failed(check_run):
        return False
    app = check_run.get("app")
    app_slug = str(app.get("slug") or "").strip().casefold() if isinstance(app, Mapping) else ""
    if app_slug != _ACTIONS_APP_SLUG:
        return True
    suite_id = _check_run_suite_id(check_run)
    run_id = _check_run_run_id(check_run)
    return (suite_id is not None and suite_id in foreign_suite_ids) or (
        run_id is not None and run_id in foreign_run_ids
    )


async def _branch_required_contexts(ctx: ToolContext, client: GitHubClient) -> set[str] | None:
    """Return required status-check contexts of the base branch, or ``None`` on failure."""
    branch = base_branch_from_event(ctx.gh_event)
    if not branch:
        return None
    try:
        payload = await client.get(
            f"/repos/{ctx.repo.owner}/{ctx.repo.name}/rules/branches/{branch}"
        )
    except Exception as err:
        logger.info(
            "ci evidence: branch rules listing failed for {} — {}; keeping today's "
            "origin classification",
            branch,
            err,
        )
        return None
    if not isinstance(payload, list):
        return None
    contexts: set[str] = set()
    for rule in payload:
        if not isinstance(rule, Mapping):
            continue
        if str(rule.get("type") or "") != "required_status_checks":
            continue
        parameters = rule.get("parameters")
        if not isinstance(parameters, Mapping):
            continue
        required = parameters.get("required_status_checks")
        if not isinstance(required, list):
            continue
        for item in required:
            if isinstance(item, Mapping):
                context = str(item.get("context") or "").strip()
                if context:
                    contexts.add(context)
    return contexts


def _ci_head_sha(ctx: ToolContext, runs: list[dict[str, Any]]) -> str:
    for run in runs:
        sha = str(run.get("head_sha") or "").strip()
        if sha:
            return sha
    event = ctx.gh_event
    if isinstance(event, Mapping):
        pull_request = event.get("pull_request")
        if isinstance(pull_request, Mapping):
            head = pull_request.get("head")
            if isinstance(head, Mapping):
                sha = str(head.get("sha") or "").strip()
                if sha:
                    return sha
    from mergecraft.mcp.tool_state import primary_repo_state

    return str(primary_repo_state(ctx.tool_state).checkout_sha or "").strip()


def _foreign_workflow_run_finding(run: Mapping[str, Any], origin: str) -> Finding:
    from mergecraft.ci.evidence import foreign_ci_finding

    return foreign_ci_finding(
        name=_workflow_run_name(run) or "unnamed workflow run",
        conclusion=str(run.get("conclusion") or "failure").strip().lower(),
        origin=origin,
        url=str(run.get("html_url") or "") or None,
    )


def _foreign_check_run_finding(check_run: Mapping[str, Any], origin: str) -> Finding:
    from mergecraft.ci.evidence import check_run_to_finding

    finding = check_run_to_finding(check_run, foreign_origin=origin)
    if finding is None:  # pragma: no cover - callers pass a completed failed check
        msg = "foreign check run must be a completed failure"
        raise ValueError(msg)
    return finding


async def run_ci_intelligence(
    ctx: ToolContext,
    *,
    check_suite_id: int,
    pr_diff_paths: list[str] | None = None,
    base_branch_runs: list[dict[str, Any]] | None = None,
    retry_attempts: dict[str, list[dict[str, Any]]] | None = None,
    base_branch_status: str | None = None,
    fix_suggestions: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Fetch check-suite logs, analyze failures, and return review-ready CI intelligence.

    Also *records* what it derived (#36). Before this, the clustered findings
    existed only inside the rendered markdown the agent pasted into its review —
    nothing structural kept them, so the merge evidence packet could not see that
    CI had failed at all. They are recorded carrying their blame annotations: a
    flaky or pre-existing failure stays ``Minor`` / ``introduced_by_pr="false"``
    and cannot block, while an *unattributed* failure — no diff overlap and no
    same-fingerprint base failure — is ``Major`` / ``introduced_by_pr="unknown"``
    and blocks the packet verdict until evidence (a base-branch failure or a retry
    flip) clears it (D11).
    """
    from mergecraft.ci.evidence import (
        ci_evidence_findings,
        record_base_branch_runs,
        record_ci_findings,
        record_ci_ingest_metadata,
        record_sarif_findings,
    )
    from mergecraft.ci.providers.github_actions import unbound_check_suite_logs
    from mergecraft.ci.review import analyze_ci_failures

    client = github_client_from_scm(ctx.scm)
    runs: list[dict[str, Any]] = []
    if client is None:
        sarif: list[Finding] = []
        suite = unbound_check_suite_logs(check_suite_id)
    else:
        try:
            listed = await client.list_workflow_runs_for_check_suite(
                ctx.repo.owner, ctx.repo.name, check_suite_id
            )
        except Exception as err:
            return _unavailable_ci_intelligence(
                reason=str(err) or "check-suite run listing failed",
            )
        if listed.incomplete:
            return _unavailable_ci_intelligence(
                reason="check-suite run listing incomplete",
            )
        runs = listed.items
        head_sha = _ci_head_sha(ctx, runs)
        coverage_names = [name.strip() for name in ctx.ci_coverage_artifacts if name.strip()]
        mutation_names = [name.strip() for name in ctx.ci_mutation_artifacts if name.strip()]
        revert_proof_names = [
            name.strip() for name in ctx.ci_revert_proof_artifacts if name.strip()
        ]
        need_check_runs = bool(coverage_names or mutation_names or revert_proof_names)
        run_kinds = [(run, _workflow_run_origin_kind(run)) for run in runs]
        own_run_ids: set[int] = set()
        own_suite_ids: set[int] = set()
        foreign_run_ids: set[int] = set()
        foreign_suite_ids: set[int] = set()
        foreign_failed_runs: list[dict[str, Any]] = []
        for run, kind in run_kinds:
            run_id = run.get("id")
            suite_id = run.get("check_suite_id")
            if kind == "own":
                if isinstance(run_id, int):
                    own_run_ids.add(run_id)
                if isinstance(suite_id, int):
                    own_suite_ids.add(suite_id)
            elif kind == "foreign":
                if isinstance(run_id, int):
                    foreign_run_ids.add(run_id)
                if isinstance(suite_id, int):
                    foreign_suite_ids.add(suite_id)
                if _workflow_run_failed(run):
                    foreign_failed_runs.append(run)

        check_runs: list[dict[str, Any]] | None = None
        if head_sha and (need_check_runs or base_branch_from_event(ctx.gh_event)):
            try:
                listed_checks = await client.list_check_runs_for_ref(
                    ctx.repo.owner, ctx.repo.name, head_sha
                )
                if listed_checks.incomplete:
                    warn_ci_evidence(
                        f"ci evidence: coverage check-run listing truncated for {head_sha[:7]} — "
                        "not treating as complete"
                    )
                    check_runs = None
                else:
                    check_runs = list(listed_checks.items)
            except Exception as check_err:
                warn_ci_evidence(
                    f"ci evidence: coverage check-run listing failed for {head_sha[:7]} — {check_err}"
                )
                check_runs = None

        check_candidate = check_runs is not None and any(
            _check_run_foreign_candidate(
                check_run,
                foreign_run_ids=foreign_run_ids,
                foreign_suite_ids=foreign_suite_ids,
            )
            for check_run in check_runs
        )
        required_contexts = (
            await _branch_required_contexts(ctx, client)
            if foreign_failed_runs or check_candidate
            else None
        )
        foreign_findings: list[Finding] = []
        if required_contexts is not None:
            kept_runs: list[dict[str, Any]] = []
            for run, kind in run_kinds:
                required = _workflow_run_name(run) in required_contexts
                if kind != "foreign" or required:
                    kept_runs.append(run)
                    continue
                if _workflow_run_failed(run):
                    foreign_findings.append(
                        _foreign_workflow_run_finding(run, _workflow_run_origin(run))
                    )
            runs = kept_runs

        if required_contexts is not None and check_runs is not None:
            retained_checks: list[dict[str, Any]] = []
            for check_run in check_runs:
                if not _check_run_failed(check_run):
                    retained_checks.append(check_run)
                    continue
                name = str(check_run.get("name") or "").strip()
                if name in required_contexts:
                    retained_checks.append(check_run)
                    continue
                origin = _check_run_foreign_origin(
                    check_run,
                    own_run_ids=own_run_ids,
                    own_suite_ids=own_suite_ids,
                    foreign_run_ids=foreign_run_ids,
                    foreign_suite_ids=foreign_suite_ids,
                )
                if origin is None:
                    retained_checks.append(check_run)
                    continue
                foreign_findings.append(_foreign_check_run_finding(check_run, origin))
            check_runs = retained_checks

        if foreign_findings:
            record_ci_findings(ctx.tool_state, foreign_findings)

        # Action-side ingest may have already recorded SARIF for this head;
        # ``record_ci_findings`` dedupes on ``finding_dedupe_key``.
        sarif = await collect_ci_sarif_findings(ctx, client=client, runs=runs)
        if sarif:
            record_sarif_findings(ctx.tool_state, sarif)
        if coverage_names or mutation_names or revert_proof_names:
            from mergecraft.ci.coverage import coverage_inputs_from_context

            diff, source_tree = coverage_inputs_from_context(ctx)
            if coverage_names:
                from mergecraft.ci.coverage import collect_ci_coverage_findings

                coverage = await collect_ci_coverage_findings(
                    ctx,
                    client=client,
                    runs=runs,
                    artifacts=coverage_names,
                    diff=diff,
                    source_tree=source_tree,
                    check_runs=check_runs,
                )
                record_ci_ingest_metadata(
                    ctx.tool_state,
                    run_notes=coverage.run_notes,
                    skip_reason=coverage.skip_reason,
                )
                if coverage.findings:
                    record_ci_findings(ctx.tool_state, coverage.findings)
            if mutation_names:
                from mergecraft.ci.changed_functions import changed_functions_from_diff
                from mergecraft.ci.mutation import collect_ci_mutation_findings

                symbols = changed_functions_from_diff(diff, source_tree)
                mutation = await collect_ci_mutation_findings(
                    ctx,
                    client=client,
                    runs=runs,
                    artifacts=mutation_names,
                    changed_functions=symbols,
                    diff=diff,
                    source_tree=source_tree,
                    check_runs=check_runs,
                )
                record_ci_ingest_metadata(ctx.tool_state, skip_reason=mutation.skip_reason)
                if mutation.findings:
                    record_ci_findings(ctx.tool_state, mutation.findings)
            if revert_proof_names:
                from mergecraft.ci.revert_proof import collect_ci_revert_proof_findings

                revert_proof = await collect_ci_revert_proof_findings(
                    ctx,
                    client=client,
                    runs=runs,
                    artifacts=revert_proof_names,
                    diff=diff,
                    check_runs=check_runs,
                )
                record_ci_ingest_metadata(ctx.tool_state, skip_reason=revert_proof.skip_reason)
                if revert_proof.findings:
                    record_ci_findings(ctx.tool_state, revert_proof.findings)
        suite = await _GITHUB_PROVIDER.fetch_check_suite_logs(
            ctx, check_suite_id=check_suite_id, client=client, runs=runs
        )
    jobs = suite.get("jobs") or []
    provider_overflow = int(suite.get("overflow") or 0)
    total_failed_runs = int(suite.get("total_failed_runs") or len(jobs))
    if not jobs:
        reason = str(suite.get("message") or "no failed workflow runs found for this check suite")
        return _unavailable_ci_intelligence(reason=reason, sarif_finding_count=len(sarif))

    raw_failures = provider_jobs_to_raw_failures(jobs)
    # #891 — read the base branch's recent runs ourselves, so a same-fingerprint base
    # *failure* clears a failure without the agent fetching and passing it by hand.
    # Agent-supplied rows are still honoured; the producer's rows are added to them.
    base_collection = BaseRunsCollection()
    if client is not None:
        base_collection = await collect_base_branch_runs(
            ctx, client=client, current_runs=runs, jobs=jobs
        )
    effective_base_runs = [*(base_branch_runs or []), *base_collection.rows]
    reports, stats, overflow = analyze_ci_failures(
        raw_failures,
        pr_diff_paths=pr_diff_paths,
        base_branch_runs=effective_base_runs or None,
        retry_attempts=retry_attempts,
        base_branch_status=base_branch_status,
        total_failure_count=total_failed_runs,
        truncation_overflow=provider_overflow,
    )
    payload = build_ci_intelligence_payload(
        reports,
        stats,
        overflow,
        raw_failures=raw_failures,
        fix_suggestions=fix_suggestions,
    )
    record_ci_findings(
        ctx.tool_state,
        [_with_base_run_evidence(report.finding, base_collection.rows) for report in reports],
    )
    overflow_runs = [run for run in suite.get("overflow_runs") or [] if isinstance(run, dict)]
    if overflow_runs:
        from mergecraft.ci.cluster import unanalyzed_run_finding

        record_ci_findings(ctx.tool_state, [unanalyzed_run_finding(run) for run in overflow_runs])
    record_base_branch_runs(ctx.tool_state, base_collection.rows)
    payload["baseBranchRuns"] = list(base_collection.rows)
    if base_collection.note and not base_collection.rows:
        payload["baseBranchRunsNote"] = base_collection.note
    payload["available"] = True
    payload["checkSuiteId"] = check_suite_id
    payload["recordedFindingCount"] = len(ci_evidence_findings(ctx.tool_state))
    payload["sarifFindingCount"] = len(sarif)
    return payload


__all__ = [
    "build_ci_intelligence_payload",
    "collect_ci_sarif_findings",
    "intelligence_from_failures",
    "provider_jobs_to_raw_failures",
    "run_ci_intelligence",
    "warn_ci_evidence",
]
