"""Baseline-vs-head analyzer suppression (DG1, D3)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from loguru import logger

from mergecraft.analyzers.scope import DiffScope, changed_paths_from_scope, parse_diff_scope
from mergecraft.diff import diff_lines
from mergecraft.errors import ConfigurationError
from mergecraft.review_policy.paths import normalize_repo_path
from mergecraft.utils.git_hardening import git_argv, run_offline_git

if TYPE_CHECKING:
    from mergecraft.analyzers.dispositions import DispositionLedger
    from mergecraft.analyzers.finding import Finding
    from mergecraft.analyzers.manifest import AnalyzerManifest
    from mergecraft.config.settings import AnalyzersSettings

TrustTier = Literal["trusted", "untrusted"]

#: Analyzers that read the PR's diff rather than the tree. They have no base-side run —
#: at base there is no diff, so they would only ever skip — and their findings are
#: introduced by the PR by construction. Base collection leaves them out, and the
#: head-vs-base completeness check must not expect them, or a default-enabled diff
#: analyzer would switch baseline suppression off for every PR.
DIFF_ONLY_ANALYZER_IDS: frozenset[str] = frozenset({"self-silencing"})

_MIN_CHANGED_LINES_FOR_BASELINE = 12
# Bound on the base-worktree ``git worktree add``/``remove`` calls, so a stuck git
# cannot hang the review run. Matches the order of the other git helpers' bounds.
_GIT_WORKTREE_TIMEOUT_S = 120


@dataclass(frozen=True, slots=True)
class SuppressionAuditEntry:
    """One auditable suppression decision (convention 7)."""

    fingerprint: str
    decision: Literal["suppressed", "reported"]
    reason: str


@dataclass(slots=True)
class SuppressionResult:
    """Findings after baseline suppression with an audit trail."""

    reported: list[Finding] = field(default_factory=list)
    suppressed: list[Finding] = field(default_factory=list)
    audit_trail: list[SuppressionAuditEntry] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class BaseCollectionResult:
    """Outcome of running analyzers at the base ref.

    ``failures`` names each analyzer whose base run raised, with the exception
    type, so the run can record its base comparison as incomplete.
    """

    findings: list[Finding]
    collected: bool
    succeeded_manifest_ids: frozenset[str] = frozenset()
    failures: tuple[tuple[str, str], ...] = ()


def _touched_paths(diff_text: str, *, scope: DiffScope | None = None) -> set[str]:
    parsed = scope if scope is not None else parse_diff_scope(diff_text)
    return {normalize_repo_path(path) for path in changed_paths_from_scope(parsed)}


def _changed_line_count(diff_text: str) -> int:
    return sum(
        1
        for line in diff_lines(diff_text)
        if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
    )


def _baseline_identity(finding: Finding) -> tuple[str, int | None, str]:
    return (normalize_repo_path(finding.path), finding.start_line, finding.rule_id)


def should_run_baseline_suppression(*, diff_text: str, base_comparison: str) -> bool:
    """Return whether an expensive base run is worth it (D3)."""
    return (
        base_comparison == "full"
        and _changed_line_count(diff_text) >= _MIN_CHANGED_LINES_FOR_BASELINE
    )


def _checkout_base_worktree(
    repo_root: Path, base_ref: str, *, local_review: bool = False
) -> Path | None:
    worktree = Path(tempfile.mkdtemp(prefix="mergecraft-base-"))
    try:
        if local_review:
            result = run_offline_git(
                ["worktree", "add", "--detach", str(worktree), base_ref],
                cwd=repo_root,
                timeout_s=_GIT_WORKTREE_TIMEOUT_S,
            )
        else:
            result = subprocess.run(
                git_argv(
                    [
                        "-C",
                        str(repo_root),
                        "worktree",
                        "add",
                        "--detach",
                        str(worktree),
                        base_ref,
                    ]
                ),
                capture_output=True,
                text=True,
                check=False,
                timeout=_GIT_WORKTREE_TIMEOUT_S,
            )
    except subprocess.TimeoutExpired:
        logger.info(
            "baseline suppression: timed out materializing base worktree at {} after {}s",
            base_ref,
            _GIT_WORKTREE_TIMEOUT_S,
        )
        shutil.rmtree(worktree, ignore_errors=True)
        return None
    except ConfigurationError as exc:
        logger.info(
            "baseline suppression: could not materialize base worktree at {}: {}",
            base_ref,
            exc,
        )
        shutil.rmtree(worktree, ignore_errors=True)
        return None
    if result.returncode != 0:
        logger.info(
            "baseline suppression: could not materialize base worktree at {}: {}",
            base_ref,
            (result.stderr or result.stdout or "").strip(),
        )
        shutil.rmtree(worktree, ignore_errors=True)
        return None
    return worktree


def _hand_worktree_to_drop_target(worktree: Path) -> None:
    """Re-own the base worktree to the analyzer drop target on the root backend (#878).

    The worktree is a fresh ``mkdtemp`` tree owned by the root orchestrator, so an
    analyzer dropped to the agent UID could not even traverse it and the base run
    would read as unavailable — silently turning baseline suppression off. Nothing
    here is PR-controlled: it is a detached checkout of the base ref. Best effort
    and total: a failure leaves the base run to degrade exactly as before.
    """
    if sys.platform == "win32" or os.geteuid() != 0:
        return
    from mergecraft.analyzers import sandbox as sandbox_mod

    try:
        if not sandbox_mod.build_privilege_drop_argv():
            return
        uid = sandbox_mod.resolve_drop_target_uid()
        gid = sandbox_mod.resolve_drop_target_gid()
        if uid is None or gid is None:
            return
        sandbox_mod.hand_tree_to_drop_target(worktree, boundary=worktree, uid=uid, gid=gid)
    except (ConfigurationError, OSError) as exc:
        logger.info("baseline suppression: could not hand {} to the drop target: {}", worktree, exc)


def _remove_base_worktree(repo_root: Path, worktree: Path) -> None:
    try:
        subprocess.run(
            git_argv(["-C", str(repo_root), "worktree", "remove", "--force", str(worktree)]),
            capture_output=True,
            text=True,
            check=False,
            timeout=_GIT_WORKTREE_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        logger.info("baseline suppression: timed out removing base worktree {}", worktree)
        shutil.rmtree(worktree, ignore_errors=True)


def collect_base_analyzer_findings(
    *,
    repo_root: Path,
    manifests: list[AnalyzerManifest],
    changed_files: list[str],
    head_findings: list[Finding],
    tier: TrustTier = "trusted",
    base_ref: str | None = None,
    offline: bool = False,
    allow_repo_binaries: bool = True,
    analyzers_settings: AnalyzersSettings | None = None,
    local_review: bool = False,
) -> BaseCollectionResult:
    """Run the same enabled analyzers at ``base_ref`` and return their findings.

    Each analyzer's base run is contained on its own: any ``Exception`` it
    raises (its parser included) costs that analyzer its base findings and is
    recorded in ``failures``; the others still run. ``BaseException``
    (cancellation, interrupt) propagates.
    """
    from mergecraft.analyzers.adapters import run_adapter
    from mergecraft.analyzers.contracts import resolve_analyzer_base_ref

    resolved = resolve_analyzer_base_ref(
        repo_root,
        base_ref=base_ref,
        changed_files=changed_files,
        tier=tier,
    )
    if not resolved:
        logger.info("baseline suppression: base ref unavailable — skipping base collection")
        return BaseCollectionResult(findings=[], collected=False)

    scan_files = list(
        dict.fromkeys(
            [*changed_files, *(normalize_repo_path(finding.path) for finding in head_findings)]
        )
    )
    if local_review:
        worktree = _checkout_base_worktree(repo_root, resolved, local_review=True)
    else:
        worktree = _checkout_base_worktree(repo_root, resolved)
    if worktree is None:
        return BaseCollectionResult(findings=[], collected=False)
    _hand_worktree_to_drop_target(worktree)

    base_findings: list[Finding] = []
    succeeded: set[str] = set()
    failures: list[tuple[str, str]] = []
    try:
        for manifest in manifests:
            if manifest.id in DIFF_ONLY_ANALYZER_IDS:
                continue
            try:
                result = run_adapter(
                    tool_id=manifest.id,
                    repo_root=worktree,
                    changed_files=scan_files,
                    tier=tier,
                    base_ref=resolved,
                    offline=offline,
                    allow_repo_binaries=allow_repo_binaries,
                    analyzers_settings=analyzers_settings,
                )
            except Exception as exc:  # one analyzer's base run never aborts the others
                logger.info(
                    "baseline suppression: analyzer {} failed at base: {}",
                    manifest.id,
                    type(exc).__name__,
                )
                failures.append((manifest.id, type(exc).__name__))
                continue
            if result.skipped:
                continue
            succeeded.add(manifest.id)
            base_findings.extend(result.findings)
    finally:
        _remove_base_worktree(repo_root, worktree)
    succeeded_ids = frozenset(succeeded)
    return BaseCollectionResult(
        findings=base_findings,
        collected=bool(succeeded_ids),
        succeeded_manifest_ids=succeeded_ids,
        failures=tuple(failures),
    )


def log_suppression_audit(audit_trail: list[SuppressionAuditEntry]) -> None:
    """Emit one auditable log line per suppression decision (convention 7)."""
    for entry in audit_trail:
        logger.info(
            "baseline suppression: decision={} fingerprint={} reason={}",
            entry.decision,
            entry.fingerprint,
            entry.reason,
        )


def suppress_baseline_findings(
    *,
    head_findings: list[Finding],
    base_findings: list[Finding],
    diff_text: str,
    base_comparison: str,
    scope: DiffScope | None = None,
    ledger: DispositionLedger | None = None,
) -> SuppressionResult:
    """Suppress analyzer hits that already existed on base (D3).

    With a ``ledger``, each suppressed hit is recorded ``dropped:baseline`` naming the
    base finding it matched, and every audit decision is persisted on the ledger
    instead of only being logged.
    """
    if base_comparison != "full":
        return SuppressionResult(reported=list(head_findings))

    touched = _touched_paths(diff_text, scope=scope)
    base_by_fingerprint = {finding.fingerprint: finding for finding in base_findings}
    base_by_identity = {_baseline_identity(finding): finding for finding in base_findings}
    base_identities = set(base_by_identity)

    reported: list[Finding] = []
    suppressed: list[Finding] = []
    audit_trail: list[SuppressionAuditEntry] = []

    for finding in head_findings:
        path = normalize_repo_path(finding.path)
        preexisting = (
            finding.fingerprint in base_by_fingerprint
            or _baseline_identity(finding) in base_identities
        )
        if preexisting and path not in touched:
            suppressed.append(finding)
            audit_reason = "pre-existing analyzer hit on untouched line"
            audit_trail.append(
                SuppressionAuditEntry(
                    fingerprint=finding.fingerprint,
                    decision="suppressed",
                    reason=audit_reason,
                )
            )
            if ledger is not None:
                match = base_by_fingerprint.get(finding.fingerprint) or base_by_identity.get(
                    _baseline_identity(finding)
                )
                ledger.record_dropped(
                    finding,
                    "dropped:baseline",
                    stage="baseline",
                    reason=f"{audit_reason} (matched base hit {match.fingerprint if match else '?'})",
                    ref=match.fingerprint if match is not None else None,
                )
            continue
        reported.append(finding)
        audit_trail.append(
            SuppressionAuditEntry(
                fingerprint=finding.fingerprint,
                decision="reported",
                reason="new hit or touched file",
            )
        )

    if ledger is not None:
        for entry in audit_trail:
            ledger.add_suppression_audit(
                fingerprint=entry.fingerprint, decision=entry.decision, reason=entry.reason
            )
    return SuppressionResult(reported=reported, suppressed=suppressed, audit_trail=audit_trail)


__all__ = [
    "BaseCollectionResult",
    "SuppressionAuditEntry",
    "SuppressionResult",
    "collect_base_analyzer_findings",
    "log_suppression_audit",
    "should_run_baseline_suppression",
    "suppress_baseline_findings",
]
