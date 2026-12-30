"""End-to-end catalog adapter runner (manifest → findings)."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from loguru import logger

from mergecraft.analyzers.execution import (
    finalize_plan,
    provision_managed_argv,
    provisioning_failure_reason,
)
from mergecraft.analyzers.parse import parse_output_file
from mergecraft.analyzers.parsers._common import resolve_repo_relative_path
from mergecraft.analyzers.provision import ProvisionError
from mergecraft.analyzers.registry import filter_changed_files_for_manifest, get_manifest
from mergecraft.analyzers.resolve import AnalyzerPlan, expand_analyzer_argv, resolve_analyzer
from mergecraft.analyzers.run import run_plan
from mergecraft.analyzers.sandbox import fresh_analyzer_scratch_dir, plan_sandbox
from mergecraft.analyzers.trust import (
    IN_PROCESS_ANALYZER_IDS,
    IN_PROCESS_CONFIG_NOTE,
    IN_PROCESS_VERSION_NOTES,
)
from mergecraft.review_taxonomy import finding_fingerprint

if TYPE_CHECKING:
    from collections.abc import Callable

    from mergecraft.analyzers.finding import Finding
    from mergecraft.analyzers.manifest import AnalyzerManifest
    from mergecraft.analyzers.sandbox import SandboxContext
    from mergecraft.config.settings import AnalyzersSettings

TrustTier = Literal["trusted", "untrusted"]


@dataclass(frozen=True, slots=True)
class AdapterRunResult:
    """What one adapter run produced.

    ``tool_error`` marks a run that executed but exited non-zero without a
    single parsed diagnostic (a crash, a config error, an unreadable file), or
    that exited cleanly with output whose parser raised any exception, or that
    was stopped at its time limit. It
    is always ``skipped`` too, so every caller that only knows "skipped" keeps
    treating it as "no evidence"; the pipeline reports it as ``tool-error``.

    ``could_not_run`` without ``skipped`` marks a run that produced a result for
    only a part of its input; ``incomplete_reason`` then says what is missing.
    """

    findings: list[Finding]
    skipped: bool = False
    skip_reason: str | None = None
    version_note: str | None = None
    config_note: str | None = None
    tool_error: bool = False
    could_not_run: bool = False
    pass_reason: str | None = None
    incomplete_reason: str | None = None


def mark_incomplete(result: AdapterRunResult, reason: str) -> AdapterRunResult:
    """Return ``result`` marked as covering only a part of its input."""
    if result.skipped:
        return result
    logger.info("{}", reason)
    return replace(result, could_not_run=True, incomplete_reason=reason)


def failed_after_findings_reason(manifest: AnalyzerManifest, exit_code: int | None) -> str | None:
    """Say that a run which reported findings also failed, or ``None`` when it did not.

    An exit code the manifest does not list in ``findings_exits`` means the tool
    stopped on an error, so the findings it printed may not be all of them.
    """
    if manifest.is_findings_exit(exit_code):
        return None
    return f"{manifest.id}: analyzer exited {exit_code} after reporting findings; more may exist"


def nonzero_exit_result(
    manifest: AnalyzerManifest,
    exit_code: int,
    output: str,
    *,
    findings: list[Finding] | None = None,
    version_note: str | None = None,
    config_note: str | None = None,
) -> AdapterRunResult:
    """Classify a non-zero exit that reported no diagnostics.

    A declared ``benign_exits`` entry ("nothing to scan") is a pass carrying its
    reason; anything else is a :func:`tool_error_result`.
    """
    benign = manifest.benign_exit_reason(exit_code, output)
    if benign is not None:
        logger.info("{}: exit {} — {}", manifest.id, exit_code, benign)
        return AdapterRunResult(
            findings=list(findings or []),
            version_note=version_note,
            config_note=config_note,
            pass_reason=benign,
        )
    return tool_error_result(
        manifest.id,
        exit_code,
        findings=findings,
        version_note=version_note,
        config_note=config_note,
    )


class AnalyzerTimedOutError(Exception):
    """A run was stopped at its time limit, after reporting *findings*."""

    def __init__(self, detail: str, findings: list[Finding] | None = None) -> None:
        super().__init__(detail)
        self.findings: list[Finding] = findings or []


def timed_out_reason(tool_id: str, detail: str) -> str:
    """The reason of a run that was stopped before it could report."""
    return (
        f"tool-error {tool_id}: analyzer {detail or 'timed out'}; "
        "the run is not evidence of a clean result"
    )


def timed_out_result(
    tool_id: str,
    detail: str,
    *,
    version_note: str | None = None,
    config_note: str | None = None,
) -> AdapterRunResult:
    """Return the typed result for a run stopped at its time limit.

    It started and gave no verdict, so it is a tool error, never a clean scan.
    """
    reason = timed_out_reason(tool_id, detail)
    logger.warning("{}", reason)
    return AdapterRunResult(
        findings=[],
        skipped=True,
        skip_reason=reason,
        version_note=version_note,
        config_note=config_note,
        tool_error=True,
    )


def tool_error_result(
    tool_id: str,
    exit_code: int,
    *,
    findings: list[Finding] | None = None,
    version_note: str | None = None,
    config_note: str | None = None,
) -> AdapterRunResult:
    """Return the typed result for a run that exited non-zero with no diagnostics.

    ``findings`` carries rows an earlier sub-run of the same adapter already
    produced (a multi-file contract diff), so one failing file does not discard
    them. The reason is generic on purpose: it never embeds the tool's output.
    """
    reason = (
        f"tool-error {tool_id}: analyzer exited {exit_code} without reporting any "
        "diagnostics; the run is not evidence of a clean result"
    )
    logger.warning("{}", reason)
    return AdapterRunResult(
        findings=list(findings or []),
        skipped=True,
        skip_reason=reason,
        version_note=version_note,
        config_note=config_note,
        tool_error=True,
    )


def _normalize_paths(findings: list[Finding], *, repo_root: Path) -> list[Finding]:
    normalized: list[Finding] = []
    for finding in findings:
        path = resolve_repo_relative_path(finding.path, repo_root=repo_root)
        update: dict[str, str] = {"path": path}
        # A fingerprint derived from the old path would change with the
        # checkout root; re-derive it. A parser-pinned fingerprint is kept.
        if path != finding.path and finding.fingerprint == finding_fingerprint(
            path=finding.path, body=finding.message
        ):
            update["fingerprint"] = finding_fingerprint(path=path, body=finding.message)
        normalized.append(finding.model_copy(update=update))
    return normalized


@dataclass(frozen=True, slots=True)
class _NativeScanOutcome:
    findings: list[Finding]
    skipped: bool = False
    skip_reason: str | None = None


def _scan_agentsec_in_process(
    *,
    repo_root: Path,
    scoped: list[str],
    **_context: Any,
) -> _NativeScanOutcome:
    from mergecraft.analyzers.agentsec import scan_manifests

    agentsec_result = scan_manifests(
        repo_root=repo_root,
        changed_files=scoped,
    )
    return _NativeScanOutcome(
        findings=agentsec_result.findings,
        skipped=agentsec_result.skipped,
        skip_reason=agentsec_result.skip_reason,
    )


def _scan_antislop_in_process(
    *,
    repo_root: Path,
    scoped: list[str],
    analyzers_settings: AnalyzersSettings | None = None,
    tier: TrustTier = "trusted",
    **_context: Any,
) -> _NativeScanOutcome:
    from mergecraft.analyzers.antislop import scan_changed_files

    if analyzers_settings is None and tier == "untrusted":
        # No resolved settings reached this call: use built-in defaults rather than
        # letting the scanner fall back to the reviewed tree's own config.
        from mergecraft.config.settings import AnalyzersSettings as _AnalyzersSettings

        analyzers_settings = _AnalyzersSettings()
    antislop_result = scan_changed_files(
        repo_root=repo_root, changed_files=scoped, analyzers_settings=analyzers_settings
    )
    return _NativeScanOutcome(
        findings=antislop_result.findings,
        skipped=antislop_result.skipped,
        skip_reason=antislop_result.skip_reason,
    )


def _scan_self_silencing_in_process(
    *,
    repo_root: Path,
    diff_text: str = "",
    tier: TrustTier = "trusted",
    **_context: Any,
) -> _NativeScanOutcome:
    from mergecraft.analyzers.self_silencing import scan_diff

    result = scan_diff(repo_root=repo_root, diff_text=diff_text, tier=tier)
    return _NativeScanOutcome(
        findings=result.findings, skipped=result.skipped, skip_reason=result.skip_reason
    )


_IN_PROCESS_SCANNERS: dict[str, Callable[..., _NativeScanOutcome]] = {
    "agentsec": _scan_agentsec_in_process,
    "antislop": _scan_antislop_in_process,
    "self-silencing": _scan_self_silencing_in_process,
}


def _run_in_process_scan(
    tool_id: str,
    *,
    repo_root: Path,
    scoped: list[str],
    diff_text: str = "",
    tier: TrustTier = "trusted",
    analyzers_settings: AnalyzersSettings | None = None,
) -> _NativeScanOutcome:
    scanner = _IN_PROCESS_SCANNERS.get(tool_id)
    if scanner is None:
        msg = f"unsupported in-process analyzer {tool_id!r}"
        raise ValueError(msg)
    return scanner(
        repo_root=repo_root,
        scoped=scoped,
        diff_text=diff_text,
        tier=tier,
        analyzers_settings=analyzers_settings,
    )


def _run_in_process_native_adapter(
    *,
    tool_id: str,
    manifest: AnalyzerManifest,
    repo_root: Path,
    changed_files: list[str],
    tier: TrustTier,
    diff_text: str = "",
    analyzers_settings: AnalyzersSettings | None = None,
) -> AdapterRunResult:
    scoped_files = filter_changed_files_for_manifest(manifest, changed_files)
    if not scoped_files:
        reason = f"skipped {tool_id}: no changed files match detect globs"
        logger.info("{}", reason)
        return AdapterRunResult(findings=[], skipped=True, skip_reason=reason)

    outcome = _run_in_process_scan(
        tool_id,
        repo_root=repo_root,
        scoped=scoped_files,
        diff_text=diff_text,
        tier=tier,
        analyzers_settings=analyzers_settings,
    )
    version_note = IN_PROCESS_VERSION_NOTES[tool_id]
    if outcome.skipped:
        return AdapterRunResult(
            findings=[],
            skipped=True,
            skip_reason=outcome.skip_reason,
            version_note=version_note,
            config_note=IN_PROCESS_CONFIG_NOTE,
        )
    return AdapterRunResult(
        findings=_normalize_paths(outcome.findings, repo_root=repo_root),
        version_note=version_note,
        config_note=IN_PROCESS_CONFIG_NOTE,
    )


def _finalize_trufflehog_findings(findings: list[Finding], *, repo_root: Path) -> list[Finding]:
    from mergecraft.analyzers.config import is_trufflehog_path_suppressed
    from mergecraft.analyzers.parsers.trufflehog_jsonl import _ROTATION_FIRST_REMEDIATION

    normalized: list[Finding] = []
    for finding in findings:
        if is_trufflehog_path_suppressed(
            finding.path, detector=finding.rule_id, repo_root=repo_root
        ):
            continue
        remediation = finding.remediation or _ROTATION_FIRST_REMEDIATION
        if "rotate" not in remediation.casefold():
            remediation = _ROTATION_FIRST_REMEDIATION
        normalized.append(finding.model_copy(update={"remediation": remediation}))
    return normalized


def _format_finding(
    *,
    manifest: AnalyzerManifest,
    path: str,
    line: int,
    message: str,
) -> Finding:
    from mergecraft.analyzers.finding import make_finding
    from mergecraft.analyzers.parsers._common import map_confidence, taxonomy_category

    return make_finding(
        tool=manifest.id,
        rule_id="format",
        category=taxonomy_category(manifest),
        severity=manifest.severity_map.get("warning", "Minor"),
        confidence=map_confidence(None),
        message=message,
        path=path,
        start_line=line,
        end_line=line,
        source="analyzer",
    )


_ANSI_SGR = re.compile(r"\x1b\[[0-9;]*m")

# ruff <= 0.15 lists one `Would reformat: <path>` line per file. ruff >= 0.16
# routes `format --check` through the shared diagnostic renderer instead:
# an `unformatted:` header followed by ` --> <path>:<line>:<col>`. The manifest
# pins 0.15.12 but declares `runtime: repo-native`, so the reviewed repo's own
# ruff decides which spelling arrives and both have to parse.
_LEGACY_REFORMAT_PREFIX = "Would reformat:"
_UNFORMATTED_PREFIX = "unformatted:"
_LOCATION_PREFIX = "-->"


def _location_path(location: str) -> str:
    """Strip the trailing ``:<line>:<col>`` from a diagnostic location.

    Returns ``""`` when the suffix does not parse: a location ruff did not
    render in this shape is not a path, and returning the whole string produced
    a plausible-looking one that then normalised into a finding against a file
    that does not exist.
    """
    head, _, column = location.rpartition(":")
    path, _, line = head.rpartition(":")
    if path and line.isdigit() and column.isdigit():
        return path
    return ""


def _parse_reformat_paths(output: str, *, repo_root: Path) -> list[str]:
    """Collect the files ruff says would be reformatted, in either output format.

    Only paths introduced by an ``unformatted:`` header are taken from the
    diagnostic renderer: ``format --check`` renders ``invalid-syntax:``
    diagnostics with the same ``-->`` arrow, and those are tool failures rather
    than unformatted files. Paths arrive absolute or repo-relative depending on
    how the argv was expanded; ``resolve_repo_relative_path`` normalises both.

    ruff renders each diagnostic as header-then-arrow, so the header only claims
    the arrow on the line immediately after it. Any other line clears the claim:
    letting it persist meant an ``unformatted:`` header with no arrow of its own
    adopted a *later* diagnostic's location — attributing a reformat to the file
    that could not be parsed. The tradeoff is that a non-adjacent arrow is
    dropped rather than mis-attributed: real ruff (measured on 0.16.2) always
    emits them adjacently, so nothing is lost today, but a renderer change would
    show up as missing reformat paths rather than wrong ones.
    """
    paths: list[str] = []
    awaiting_location = False
    for raw_line in output.splitlines():
        stripped = _ANSI_SGR.sub("", raw_line).strip()
        if stripped.startswith(_LEGACY_REFORMAT_PREFIX):
            awaiting_location = False
            raw_path = stripped[len(_LEGACY_REFORMAT_PREFIX) :].strip()
            if raw_path:
                paths.append(resolve_repo_relative_path(raw_path, repo_root=repo_root))
            continue
        if stripped.startswith(_UNFORMATTED_PREFIX):
            awaiting_location = True
            continue
        if awaiting_location and stripped.startswith(_LOCATION_PREFIX):
            raw_path = _location_path(stripped[len(_LOCATION_PREFIX) :].strip())
            if raw_path:
                paths.append(resolve_repo_relative_path(raw_path, repo_root=repo_root))
        awaiting_location = False
    return paths


def _run_ruff_format_check(
    plan: AnalyzerPlan,
    *,
    manifest: AnalyzerManifest,
    repo_root: Path,
    scoped_files: list[str],
    tier: TrustTier,
    sandbox_context: SandboxContext | None,
) -> list[Finding]:
    if not plan.argv:
        return []
    binary = plan.argv[0]
    format_argv = expand_analyzer_argv(
        (binary, "format", "--check", "{files}"),
        repo_root=repo_root,
        changed_files=scoped_files,
    )
    format_plan = replace(
        plan,
        manifest_id=f"{manifest.id}-format",
        argv=format_argv,
    )
    format_plan = finalize_plan(
        format_plan,
        manifest=manifest,
        repo_root=repo_root,
        changed_files=scoped_files,
        tier=tier,
    )
    outcome = run_plan(format_plan, sandbox_context=sandbox_context)
    if outcome.status == "timed_out":
        raise AnalyzerTimedOutError(outcome.output)
    # "Did not run here" is a skip, never a finding (see run_analyzers' contract
    # in mcp/analyzers.py): a sandbox refusal or a repo ruff too old for
    # `format --check` must not be reported as an unformatted file.
    if not outcome.ran:
        logger.info("skipped ruff format check: {}", outcome.output or "analyzer did not run")
        return []
    if outcome.exit_code == 0:
        return []
    if not scoped_files:
        return []
    reformat_paths = _parse_reformat_paths(outcome.output or "", repo_root=repo_root)
    if reformat_paths:
        return [
            _format_finding(
                manifest=manifest,
                path=rel,
                line=1,
                message="File would be reformatted by ruff format",
            )
            for rel in reformat_paths
        ]
    # Non-zero exit with no unformatted file named at all — a genuine ruff
    # failure (bad config, unparseable source). Emit at scoped_files[0] rather
    # than silently returning nothing: a broken tool should not pass as clean.
    return [
        _format_finding(
            manifest=manifest,
            path=scoped_files[0],
            line=1,
            message="ruff format check failed: analyzer produced no parseable output",
        )
    ]


def run_adapter(
    *,
    tool_id: str,
    repo_root: Path,
    changed_files: list[str],
    tier: TrustTier = "trusted",
    base_ref: str | None = None,
    offline: bool = False,
    allow_repo_binaries: bool = True,
    event_name: str | None = None,
    event: dict[str, Any] | None = None,
    self_review_level: str = "off",
    diff_text: str = "",
    analyzers_settings: AnalyzersSettings | None = None,
) -> AdapterRunResult:
    """Run one catalog analyzer and return normalized findings.

    ``diff_text`` feeds the in-process ``self-silencing`` analyzer, which reads the diff
    rather than files; ``analyzers_settings`` is the pinned (base-side) analyzer config
    the in-process ``antislop`` analyzer takes its rules and ignores from (#942).

    ``allow_repo_binaries=False`` (set by the pipeline under ``shell:
    disabled``) forbids ``resolve_analyzer()`` from preferring a binary the
    repo provides, so only mergeCraft's pinned managed binary can run (#35).
    """
    repo_root = repo_root.resolve()
    manifest = get_manifest(tool_id)
    # The untrusted tier never prefers (or probes) a binary from the reviewed tree.
    allow_repo_binaries = allow_repo_binaries and tier == "trusted"

    import os

    from mergecraft.analyzers.sandbox import analyzer_egress_skip_reason
    from mergecraft.utils.payload import read_github_event

    resolved_event_name = (
        event_name if event_name is not None else os.environ.get("GITHUB_EVENT_NAME", "")
    )
    resolved_event = event if event is not None else read_github_event()
    egress_reason = analyzer_egress_skip_reason(
        analyzer_id=tool_id,
        network_allowlist=list(manifest.network_allowlist or []),
        event_name=resolved_event_name,
        event=resolved_event,
        self_review_level=self_review_level,
        execution_tier=tier,
    )
    if egress_reason:
        logger.info("{}", egress_reason)
        return AdapterRunResult(
            findings=[], skipped=True, skip_reason=egress_reason, could_not_run=True
        )

    from mergecraft.analyzers.contracts import (
        DIFFERENTIAL_CONTRACT_TOOLS,
        resolve_analyzer_base_ref,
        run_differential_adapter,
    )

    if tool_id in DIFFERENTIAL_CONTRACT_TOOLS:
        resolved_base = resolve_analyzer_base_ref(
            repo_root,
            base_ref=base_ref,
            changed_files=changed_files,
            tier=tier,
            event=resolved_event,
        )
        return run_differential_adapter(
            tool_id=tool_id,
            repo_root=repo_root,
            changed_files=changed_files,
            base_ref=resolved_base,
            tier=tier,
            allow_repo_binaries=allow_repo_binaries,
        )

    from mergecraft.analyzers.supply_chain import (
        SUPPLY_CHAIN_DIFF_TOOLS,
        run_supply_chain_adapter,
    )

    if tool_id in SUPPLY_CHAIN_DIFF_TOOLS:
        resolved_base = resolve_analyzer_base_ref(
            repo_root,
            base_ref=base_ref,
            changed_files=changed_files,
            tier=tier,
            event=resolved_event,
        )
        return run_supply_chain_adapter(
            tool_id=tool_id,
            repo_root=repo_root,
            changed_files=changed_files,
            base_ref=resolved_base,
            tier=tier,
            allow_repo_binaries=allow_repo_binaries,
        )

    if tool_id in IN_PROCESS_ANALYZER_IDS:
        return _run_in_process_native_adapter(
            tool_id=tool_id,
            manifest=manifest,
            repo_root=repo_root,
            changed_files=changed_files,
            tier=tier,
            diff_text=diff_text,
            analyzers_settings=analyzers_settings,
        )

    scoped_files = filter_changed_files_for_manifest(manifest, changed_files)
    if not scoped_files:
        reason = f"skipped {tool_id}: no changed files match detect globs"
        logger.info("{}", reason)
        return AdapterRunResult(findings=[], skipped=True, skip_reason=reason)

    plan = resolve_analyzer(
        manifest=manifest,
        repo_root=repo_root,
        managed_available=True,
        allow_repo_binaries=allow_repo_binaries,
        tier=tier,
    )
    if plan.mode == "skip":
        logger.info("{}", plan.reason)
        return AdapterRunResult(findings=[], skipped=True, skip_reason=plan.reason)

    if plan.mode == "managed":
        try:
            provisioned = provision_managed_argv(plan, manifest=manifest, repo_root=repo_root)
        except ProvisionError as exc:
            reason = provisioning_failure_reason(tool_id, exc)
            return AdapterRunResult(
                findings=[], skipped=True, skip_reason=reason, could_not_run=True
            )
        if provisioned is None:
            reason = f"skipped {tool_id}: managed binary provisioning failed"
            return AdapterRunResult(
                findings=[], skipped=True, skip_reason=reason, could_not_run=True
            )
        plan = provisioned

    if plan.mode in {"ci-result", "container"} or not plan.argv:
        reason = f"skipped {tool_id}: mode {plan.mode} unavailable in this environment"
        logger.info("{}", reason)
        return AdapterRunResult(findings=[], skipped=True, skip_reason=reason, could_not_run=True)

    scratch_dir = fresh_analyzer_scratch_dir(tool_id)
    if tool_id == "oxlint":
        from mergecraft.analyzers.oxlint_landmines import apply_oxlint_landmines

        plan = apply_oxlint_landmines(
            plan,
            repo_root=repo_root,
            scratch_dir=scratch_dir,
            analyzers_settings=analyzers_settings,
        )
    sandbox_decision = plan_sandbox(
        manifest=manifest,
        tier=tier,
        repo_root=repo_root,
        scratch_dir=scratch_dir,
    )
    if not sandbox_decision.can_run:
        from mergecraft.analyzers.sandbox import sandbox_skip_findings

        return AdapterRunResult(
            findings=sandbox_skip_findings(sandbox_decision),
            skipped=True,
            skip_reason=sandbox_decision.skip_reason,
            could_not_run=True,
        )

    sandbox_context: SandboxContext | None = sandbox_decision.context
    plan = finalize_plan(
        plan,
        manifest=manifest,
        repo_root=repo_root,
        changed_files=scoped_files,
        tier=tier,
    )
    if plan.mode == "skip":
        logger.info("{}", plan.reason)
        return AdapterRunResult(
            findings=[],
            skipped=True,
            skip_reason=plan.reason,
            version_note=plan.version_note,
            config_note=plan.config_note,
        )

    absolute_files = [
        str((repo_root / rel).resolve()) if not Path(rel).is_absolute() else rel
        for rel in scoped_files
    ]
    config_note = plan.config_note
    if tool_id in {"semgrep", "opengrep", "ast-grep"}:
        from mergecraft.analyzers.pattern import (
            augment_pattern_env,
            prepare_pattern_plan,
            scope_pattern_findings,
        )

        plan, ruleset = prepare_pattern_plan(
            plan,
            manifest=manifest,
            repo_root=repo_root,
            file_paths=absolute_files,
            tier=tier,
            event=resolved_event,
        )
        config_note = plan.config_note or f"ruleset: {ruleset.name} ({ruleset.source})"
        plan = replace(plan, env=augment_pattern_env(dict(plan.env), scratch_dir=scratch_dir))

    if tool_id == "jscpd" and plan.argv:
        # JsonReporter writes ``<output>/jscpd-report.json`` rather than stdout.
        plan = replace(
            plan,
            argv=(plan.argv[0], "--output", str(scratch_dir), *plan.argv[1:]),
        )

    outcome = run_plan(
        plan,
        sandbox_context=sandbox_context,
        event_name=resolved_event_name,
        event=resolved_event,
        self_review_level=self_review_level,
        analyzer_id=tool_id,
    )
    if not outcome.ran:
        reason = outcome.output or f"skipped {tool_id}: analyzer did not run"
        return AdapterRunResult(findings=[], skipped=True, skip_reason=reason, could_not_run=True)

    if outcome.status == "timed_out":
        return timed_out_result(
            tool_id, outcome.output, version_note=plan.version_note, config_note=config_note
        )

    if tool_id == "jscpd":
        report = scratch_dir / "jscpd-report.json"
        if report.is_file():
            outcome = replace(outcome, output_path=str(report))

    if outcome.output_path is None:
        # Only line reporters and tools documented to emit nothing on
        # success can pass without an output file.
        from mergecraft.analyzers.parsers import parse_output

        if outcome.exit_code == 0 or outcome.status == "passed":
            try:
                parse_output("", manifest=manifest, repo_root=repo_root)
            except ValueError:
                return AdapterRunResult(
                    findings=[],
                    skipped=True,
                    could_not_run=True,
                    skip_reason=f"skipped {tool_id}: no report",
                )
            return AdapterRunResult(
                findings=[],
                version_note=plan.version_note,
                config_note=config_note,
            )
        if outcome.exit_code is not None:
            return nonzero_exit_result(
                manifest,
                outcome.exit_code,
                "",
                version_note=plan.version_note,
                config_note=config_note,
            )
        reason = outcome.output or f"skipped {tool_id}: analyzer did not run"
        return AdapterRunResult(findings=[], skipped=True, skip_reason=reason, could_not_run=True)

    output_file = Path(outcome.output_path)
    try:
        raw = output_file.read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        # ``UnicodeDecodeError`` is a ``ValueError``: output we cannot even read
        # is unreadable, not unparsable — and reading it must happen outside the
        # parse ``try`` so the handler below never sees an unbound ``raw``.
        reason = f"skipped {tool_id}: could not read analyzer output"
        logger.info("{}: {}", reason, exc)
        return AdapterRunResult(findings=[], skipped=True, skip_reason=reason, could_not_run=True)

    try:
        # Parse only the persisted raw output. ``outcome.output`` is the
        # human-readable rendering — for every managed analyzer it carries
        # ``plan.version_note`` prose ahead of the payload, which no parser can
        # read (a clean trufflehog scan was reported as "failed to parse").
        findings = parse_output_file(
            output_file,
            manifest=manifest,
            repo_root=repo_root,
        )
    except Exception as exc:
        if outcome.exit_code:
            # A non-zero exit whose output is not the tool's report is the tool
            # failing (crash traceback, config error), not unparsable findings.
            logger.info("{}: output did not parse: {}", tool_id, exc)
            return nonzero_exit_result(
                manifest,
                outcome.exit_code,
                raw,
                version_note=plan.version_note,
                config_note=config_note,
            )
        # D3: unparsable stdout stays a skip (not ``failed``). skip_reason is
        # generic — do not embed raw analyzer bytes. Exception text is logged.
        # Empty output means the analyzer never produced anything (sandbox
        # unavailable outside CI), not that it emitted garbage. Bandit empty
        # stdout never reaches this branch: ``parse_bandit_json`` returns ``[]``
        # (#467) instead of raising. Output that is there but does not parse is
        # a tool error: the analyzer ran and its verdict is unknown, which must
        # never read as a clean scan.
        if not raw.strip():
            reason = (
                f"skipped {tool_id}: no output (analyzer did not run — "
                "likely sandbox unavailable outside CI)"
            )
            logger.info("{}: {}", reason, exc)
            return AdapterRunResult(
                findings=[], skipped=True, skip_reason=reason, could_not_run=True
            )
        reason = (
            f"skipped {tool_id}: failed to parse analyzer output; "
            "unparsable analyzer output omitted"
        )
        logger.info("{}: {}", reason, exc)
        return AdapterRunResult(findings=[], skipped=True, skip_reason=reason, tool_error=True)

    # Mypy reserves exit 2 for tool failure, even after emitting diagnostics.
    if outcome.exit_code and (not findings or (tool_id == "mypy" and outcome.exit_code == 2)):
        # The exit code is only trusted as "findings present" when there are
        # findings: lenient parsers read crash text on stderr as "no rows".
        return nonzero_exit_result(
            manifest,
            outcome.exit_code,
            raw,
            version_note=plan.version_note,
            config_note=config_note,
        )

    if tool_id == "ruff":
        try:
            findings = [
                *findings,
                *_run_ruff_format_check(
                    plan,
                    manifest=manifest,
                    repo_root=repo_root,
                    scoped_files=scoped_files,
                    tier=tier,
                    sandbox_context=sandbox_context,
                ),
            ]
        except AnalyzerTimedOutError as exc:
            return replace(
                timed_out_result(
                    tool_id, str(exc), version_note=plan.version_note, config_note=config_note
                ),
                findings=_normalize_paths(findings, repo_root=repo_root),
            )

    if tool_id == "trufflehog":
        findings = _finalize_trufflehog_findings(findings, repo_root=repo_root)

    if tool_id in {"semgrep", "opengrep", "ast-grep"}:
        from mergecraft.analyzers.pattern import scope_pattern_findings

        findings = scope_pattern_findings(findings, changed_files=scoped_files)

    result = AdapterRunResult(
        findings=_normalize_paths(findings, repo_root=repo_root),
        version_note=plan.version_note,
        config_note=config_note,
    )
    failure = failed_after_findings_reason(manifest, outcome.exit_code)
    return mark_incomplete(result, failure) if failure else result


__all__ = [
    "AdapterRunResult",
    "AnalyzerTimedOutError",
    "failed_after_findings_reason",
    "mark_incomplete",
    "nonzero_exit_result",
    "run_adapter",
    "timed_out_reason",
    "timed_out_result",
    "tool_error_result",
]
