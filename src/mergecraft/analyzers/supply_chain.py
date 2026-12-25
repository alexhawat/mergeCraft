"""Differential supply-chain scanning — base vs head CVE delta (C2, D6)."""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal

from loguru import logger

from mergecraft.analyzers.adapters import (
    AdapterRunResult,
    AnalyzerTimedOutError,
    timed_out_result,
)
from mergecraft.analyzers.execution import (
    finalize_plan,
    provision_resolved_plan,
    provisioning_failure_reason,
)
from mergecraft.analyzers.parsers import parse_output
from mergecraft.analyzers.parsers.osv_json import _severity_rank
from mergecraft.analyzers.paths import safe_repo_relative_path
from mergecraft.analyzers.provision import ProvisionError
from mergecraft.analyzers.registry import get_manifest
from mergecraft.analyzers.resolve import AnalyzerPlan, expand_analyzer_argv
from mergecraft.analyzers.run import run_plan
from mergecraft.analyzers.sandbox import fresh_analyzer_scratch_dir, plan_sandbox

if TYPE_CHECKING:
    from mergecraft.analyzers.finding import Finding
    from mergecraft.analyzers.manifest import AnalyzerManifest
    from mergecraft.analyzers.sandbox import SandboxContext

TrustTier = Literal["trusted", "untrusted"]

SUPPLY_CHAIN_DIFF_TOOLS: frozenset[str] = frozenset({"osv-scanner", "trivy"})

_PKG_LINE_RE = re.compile(r"^\s*(?:[a-zA-Z0-9_.-]+\s*=\s*)?([a-zA-Z0-9_.-]+)")


def _snapshot_dir(repo_root: Path, files: list[str]) -> Path:
    root = Path(tempfile.mkdtemp(prefix="mergecraft-supply-"))
    for rel in files:
        src = safe_repo_relative_path(repo_root, rel)
        if src is None or not src.is_file():
            continue
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
    return root


def _provision_plan(
    plan: AnalyzerPlan,
    *,
    manifest: AnalyzerManifest,
    repo_root: Path,
) -> tuple[AnalyzerPlan | None, str | None]:
    try:
        return provision_resolved_plan(plan, manifest=manifest, repo_root=repo_root), None
    except ProvisionError as exc:
        return None, provisioning_failure_reason(manifest.id, exc)


def _baseline_for(
    repo_root: Path, head_rel: str, base_ref: str | None, *, tier: TrustTier
) -> str | None:
    """Repo-relative path of the baseline copy of ``head_rel``, or ``None`` without one.

    A companion ``*.base.*`` file beside the manifest is the baseline on the
    trusted tier only: it lives in the reviewed tree. The untrusted tier reads
    the manifest from the base revision ``base_ref`` names.
    """
    from mergecraft.analyzers.contracts import (
        _FIXTURE_BASE_REF,
        _fixture_base_rel,
        _resolve_base_file,
    )

    if tier == "trusted":
        companion = _fixture_base_rel(head_rel)
        if (repo_root / companion).is_file():
            return companion
    if base_ref and base_ref != _FIXTURE_BASE_REF:
        resolved = _resolve_base_file(repo_root, head_rel, base_ref)
        if resolved is not None and resolved.is_file():
            return str(resolved.relative_to(repo_root.resolve()))
    return None


def _is_direct_dependency(manifest_path: Path, package_name: str) -> bool:
    try:
        text = manifest_path.read_text(encoding="utf-8")
    except OSError:
        return True
    target = package_name.casefold()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _PKG_LINE_RE.match(stripped)
        if match and match.group(1).casefold() == target:
            return True
    return False


def _dependency_relationship(manifest_path: Path | None, package_name: str) -> str:
    if manifest_path is None or not package_name or not manifest_path.is_file():
        return "direct"
    return "direct" if _is_direct_dependency(manifest_path, package_name) else "transitive"


def _vuln_key(finding: Finding) -> str:
    return f"{finding.path}:{finding.rule_id.upper()}"


def _severity_increased(base: Finding, head: Finding) -> bool:
    return _severity_rank(head.severity) > _severity_rank(base.severity)


def _enrich_vuln_finding(
    finding: Finding,
    *,
    fixed_version: str | None,
    relationship: str,
) -> Finding:
    if fixed_version:
        remediation = f"Upgrade to {fixed_version} or later"
    elif finding.remediation:
        remediation = finding.remediation
    else:
        # No fixed version is published (an unmaintained or yanked package, or a
        # vulnerability without a release), so "upgrade" would name nothing.
        remediation = _NO_FIXED_VERSION_REMEDIATION
    evidence = list(finding.evidence)
    if not any("direct" in item.casefold() or "transitive" in item.casefold() for item in evidence):
        evidence.append(f"dependency: {relationship}")
    return finding.model_copy(update={"remediation": remediation, "evidence": evidence})


_NO_FIXED_VERSION_REMEDIATION: Final[str] = (
    "No fixed version is published for this advisory; replace or remove the "
    "dependency, or record why the risk is accepted"
)


def _delta_findings(
    base: list[Finding],
    head: list[Finding],
    *,
    head_path_of: dict[str, str] | None = None,
) -> list[Finding]:
    """Return the head findings the base side does not already carry.

    ``head_path_of`` maps each base file to the head file it is the earlier
    version of. The base copy of a manifest is scanned from a scratch path, so
    without the mapping no base advisory ever shares a key with its head twin
    and every advisory already present at base reads as introduced by the change.
    """
    paths = head_path_of or {}
    base_by_key = {
        _vuln_key(item.model_copy(update={"path": paths.get(item.path, item.path)})): item
        for item in base
    }
    delta: list[Finding] = []
    for item in head:
        key = _vuln_key(item)
        previous = base_by_key.get(key)
        if previous is None or _severity_increased(previous, item):
            delta.append(item.model_copy(update={"introduced_by_pr": "true"}))
    return delta


def _manifest_paths(repo_root: Path, files: list[str]) -> dict[str, Path]:
    return {rel: repo_root / rel for rel in files if (repo_root / rel).is_file()}


def _package_names_from_trivy(raw: str) -> dict[str, str]:
    mapping: dict[str, str] = {}
    try:
        from mergecraft.analyzers.parsers._common import require_json_object

        payload = require_json_object(raw, what="trivy JSON output")
    except (json.JSONDecodeError, ValueError):  # fmt: skip
        return mapping
    for result in payload.get("Results") or []:
        if not isinstance(result, dict):
            continue
        target = str(result.get("Target") or "")
        rel_path = Path(target).name
        for vulnerability in result.get("Vulnerabilities") or []:
            if not isinstance(vulnerability, dict):
                continue
            pkg = str(vulnerability.get("PkgName") or "")
            if pkg:
                mapping[rel_path] = pkg
                mapping[target] = pkg
    return mapping


def _enrich_trivy_findings(
    findings: list[Finding],
    *,
    repo_root: Path,
    manifest_paths: dict[str, Path],
    package_names: dict[str, str],
) -> list[Finding]:
    enriched: list[Finding] = []
    for finding in findings:
        pkg = package_names.get(finding.path, "")
        if not pkg:
            for key, value in package_names.items():
                if finding.path.endswith(key):
                    pkg = value
                    break
        manifest_path = manifest_paths.get(finding.path)
        if manifest_path is None:
            for rel, path in manifest_paths.items():
                if finding.path.endswith(rel):
                    manifest_path = path
                    break
        fixed = None
        if finding.remediation and "upgrade to" in finding.remediation.casefold():
            fixed = (
                finding.remediation.casefold()
                .split("upgrade to", 1)[-1]
                .split(" or later", 1)[0]
                .strip()
            )
        enriched.append(
            _enrich_vuln_finding(
                finding,
                fixed_version=fixed or None,
                relationship=_dependency_relationship(manifest_path, pkg),
            )
        )
    return enriched


def _osv_package_names_by_file(raw: str) -> dict[str, str]:
    """Parse the raw ``osv-scanner`` JSON payload into ``{source filename: package name}``.

    Best-effort: malformed JSON or an unexpected shape yields an empty map
    rather than raising — the caller still has ``parse_osv_json``'s own
    findings even when this enrichment lookup comes up empty.
    """
    package_names: dict[str, str] = {}
    try:
        payload = json.loads(raw)
    except ValueError:
        return package_names
    if not isinstance(payload, dict):
        return package_names
    for result in payload.get("results") or []:
        if not isinstance(result, dict):
            continue
        source = result.get("source") or {}
        rel = Path(str(source.get("path") or "")).name
        for package in result.get("packages") or []:
            if not isinstance(package, dict):
                continue
            pkg_info = package.get("package") or {}
            pkg_name = str(pkg_info.get("name") or "")
            if pkg_name:
                package_names[rel] = pkg_name
    return package_names


def _enrich_osv_findings(
    findings: list[Finding],
    *,
    manifest_paths: dict[str, Path],
    package_names: dict[str, str],
) -> list[Finding]:
    """Attach fixed-version + dependency-relationship metadata to each OSV finding."""
    enriched: list[Finding] = []
    for finding in findings:
        rel_path = Path(finding.path).name
        manifest_path = manifest_paths.get(rel_path) or manifest_paths.get(finding.path)
        pkg = package_names.get(rel_path, "")
        fixed = None
        if finding.remediation and "upgrade to" in finding.remediation.casefold():
            fixed = (
                finding.remediation.casefold()
                .split("upgrade to", 1)[-1]
                .split(" or later", 1)[0]
                .strip()
            )
        enriched.append(
            _enrich_vuln_finding(
                finding,
                fixed_version=fixed,
                relationship=_dependency_relationship(manifest_path, pkg),
            )
        )
    return enriched


def _run_osv_scan(
    *,
    manifest: AnalyzerManifest,
    repo_root: Path,
    lockfiles: list[str],
    tier: TrustTier,
    allow_repo_binaries: bool = True,
) -> tuple[list[Finding], str | None, str | None]:
    """Return ``(findings, skip reason, nothing-to-scan reason)`` for one osv side."""
    from mergecraft.analyzers.resolve import resolve_analyzer

    plan = resolve_analyzer(
        manifest=manifest,
        repo_root=repo_root,
        managed_available=True,
        allow_repo_binaries=allow_repo_binaries,
    )
    provisioned, provision_failure = _provision_plan(plan, manifest=manifest, repo_root=repo_root)
    if provisioned is None:
        reason = provision_failure or plan.reason or f"skipped {manifest.id}: provisioning failed"
        return [], reason, None

    existing = [rel for rel in lockfiles if safe_repo_relative_path(repo_root, rel) is not None]
    argv = expand_analyzer_argv(provisioned.argv, repo_root=repo_root, changed_files=existing)

    finalized = finalize_plan(
        replace(provisioned, argv=argv, cwd=repo_root),
        manifest=manifest,
        repo_root=repo_root,
        changed_files=existing,
        tier=tier,
    )

    scratch = fresh_analyzer_scratch_dir(manifest.id)
    sandbox = plan_sandbox(
        manifest=manifest,
        tier=tier,
        repo_root=repo_root,
        scratch_dir=scratch,
    )
    if not sandbox.can_run:
        from mergecraft.analyzers.sandbox import sandbox_skip_findings

        return sandbox_skip_findings(sandbox), sandbox.skip_reason, None

    outcome = run_plan(finalized, sandbox_context=sandbox.context)
    if outcome.status == "timed_out":
        raise AnalyzerTimedOutError(outcome.output)
    if not outcome.ran:
        return [], outcome.output, None

    raw = (
        Path(outcome.output_path).read_text(encoding="utf-8")
        if outcome.output_path
        else outcome.output
    )
    benign = manifest.benign_exit_reason(outcome.exit_code, raw)
    if benign is not None:
        logger.info("{}: exit {} — {}", manifest.id, outcome.exit_code, benign)
        return [], None, benign
    manifest_paths = _manifest_paths(repo_root, existing)
    package_names = _osv_package_names_by_file(raw)
    findings = parse_output(raw, manifest=manifest, repo_root=repo_root)
    enriched = _enrich_osv_findings(
        findings, manifest_paths=manifest_paths, package_names=package_names
    )
    return enriched, None, None


# Trivy fetches its vulnerability DB over the network on every invocation (no
# offline/cached-DB mode is wired up here) — a slow or interrupted download
# can leave stdout without a valid JSON object at all (ghcr.io / trivy-db.
# github.io / mirror.gcr.io per the catalog's network_allowlist), which is a
# different failure than a legitimately clean scan: a clean scan is still
# valid JSON, just with an empty ``Results``, and never raises. Only the
# unparsable case is retried — an empty-but-valid result is never retried
# into a different answer.
_TRIVY_MAX_ATTEMPTS: Final[int] = 3
_TRIVY_RETRY_DELAY_S: Final[float] = 3.0


def _run_trivy_and_parse(
    finalized: AnalyzerPlan,
    *,
    manifest: AnalyzerManifest,
    repo_root: Path,
    sandbox_context: SandboxContext | None,
) -> tuple[list[Finding], str, str | None]:
    """Run trivy and parse its output, retrying only on unparsable output.

    Returns ``(findings, raw_output, error)``. ``error`` is set only for a
    process-level failure (``outcome.ran is False``); a parse failure that
    survives every retry is re-raised, matching the pre-retry contract.
    """
    last_error: ValueError | None = None
    for attempt in range(1, _TRIVY_MAX_ATTEMPTS + 1):
        outcome = run_plan(finalized, sandbox_context=sandbox_context)
        if outcome.status == "timed_out":
            raise AnalyzerTimedOutError(outcome.output)
        if not outcome.ran:
            return [], "", outcome.output

        raw = (
            Path(outcome.output_path).read_text(encoding="utf-8")
            if outcome.output_path
            else outcome.output
        )
        try:
            findings = parse_output(raw, manifest=manifest, repo_root=repo_root)
        except ValueError as exc:
            last_error = exc
            logger.warning(
                "{}: unparsable output on attempt {}/{}: {}",
                manifest.id,
                attempt,
                _TRIVY_MAX_ATTEMPTS,
                exc,
            )
            if attempt < _TRIVY_MAX_ATTEMPTS:
                time.sleep(_TRIVY_RETRY_DELAY_S)
            continue
        return findings, raw, None

    assert last_error is not None, "loop always assigns last_error before exhausting attempts"
    raise last_error


def _run_trivy_fs(
    *,
    manifest: AnalyzerManifest,
    repo_root: Path,
    files: list[str],
    tier: TrustTier,
    allow_repo_binaries: bool = True,
) -> tuple[list[Finding], str | None]:
    from mergecraft.analyzers.resolve import resolve_analyzer

    plan = resolve_analyzer(
        manifest=manifest,
        repo_root=repo_root,
        managed_available=True,
        allow_repo_binaries=allow_repo_binaries,
    )
    provisioned, provision_failure = _provision_plan(plan, manifest=manifest, repo_root=repo_root)
    if provisioned is None:
        return [], provision_failure or plan.reason or f"skipped {manifest.id}: provisioning failed"

    binary = provisioned.argv[0] if provisioned.argv else "trivy"
    argv = (
        binary,
        "fs",
        "--quiet",
        "--format",
        "json",
        "--scanners",
        "vuln",
        str(repo_root),
    )
    finalized = finalize_plan(
        replace(provisioned, argv=argv, cwd=repo_root),
        manifest=manifest,
        repo_root=repo_root,
        changed_files=files,
        tier=tier,
    )

    scratch = fresh_analyzer_scratch_dir(manifest.id)
    sandbox = plan_sandbox(
        manifest=manifest,
        tier=tier,
        repo_root=repo_root,
        scratch_dir=scratch,
    )
    if not sandbox.can_run:
        from mergecraft.analyzers.sandbox import sandbox_skip_findings

        return sandbox_skip_findings(sandbox), sandbox.skip_reason

    findings, raw, error = _run_trivy_and_parse(
        finalized,
        manifest=manifest,
        repo_root=repo_root,
        sandbox_context=sandbox.context,
    )
    if error is not None:
        return [], error

    return (
        _enrich_trivy_findings(
            findings,
            repo_root=repo_root,
            manifest_paths=_manifest_paths(repo_root, files),
            package_names=_package_names_from_trivy(raw),
        ),
        None,
    )


def _iac_files(files: list[str]) -> list[str]:
    selected: list[str] = []
    for rel in files:
        path = Path(rel)
        name = path.name.casefold()
        if name.startswith("dockerfile") or name.endswith(".dockerfile"):
            selected.append(rel)
            continue
        if name.startswith("docker-compose") and path.suffix.casefold() in {".yml", ".yaml"}:
            selected.append(rel)
            continue
        if path.suffix.casefold() in {".tf", ".tfvars"}:
            selected.append(rel)
    return selected


def _run_trivy_config(
    *,
    manifest: AnalyzerManifest,
    repo_root: Path,
    iac_files: list[str],
    tier: TrustTier,
    allow_repo_binaries: bool = True,
) -> tuple[list[Finding], str | None]:
    if not iac_files:
        return [], None

    from mergecraft.analyzers.resolve import resolve_analyzer

    plan = resolve_analyzer(
        manifest=manifest,
        repo_root=repo_root,
        managed_available=True,
        allow_repo_binaries=allow_repo_binaries,
    )
    provisioned, provision_failure = _provision_plan(plan, manifest=manifest, repo_root=repo_root)
    if provisioned is None:
        return [], provision_failure or plan.reason

    paths = [str(repo_root / rel) for rel in iac_files if (repo_root / rel).is_file()]
    if not paths:
        return [], None
    binary = provisioned.argv[0] if provisioned.argv else "trivy"
    argv = (binary, "config", "--quiet", "--format", "json", *paths)
    finalized = finalize_plan(
        replace(provisioned, argv=argv, cwd=repo_root),
        manifest=manifest,
        repo_root=repo_root,
        changed_files=iac_files,
        tier=tier,
    )

    scratch = fresh_analyzer_scratch_dir(f"{manifest.id}-config")
    sandbox = plan_sandbox(
        manifest=manifest,
        tier=tier,
        repo_root=repo_root,
        scratch_dir=scratch,
    )
    if not sandbox.can_run:
        from mergecraft.analyzers.sandbox import sandbox_skip_findings

        return sandbox_skip_findings(sandbox), sandbox.skip_reason

    findings, _raw, error = _run_trivy_and_parse(
        finalized,
        manifest=manifest,
        repo_root=repo_root,
        sandbox_context=sandbox.context,
    )
    if error is not None:
        return [], error
    return findings, None


def _scan_side(
    tool_id: str,
    *,
    manifest: AnalyzerManifest,
    repo_root: Path,
    files: list[str],
    tier: TrustTier,
    allow_repo_binaries: bool = True,
) -> tuple[list[Finding], str | None, str | None]:
    """Scan one side; returns ``(findings, skip reason, nothing-to-scan reason)``."""
    snapshot = _snapshot_dir(repo_root, files)
    try:
        if tool_id == "osv-scanner":
            return _run_osv_scan(
                manifest=manifest,
                repo_root=snapshot,
                lockfiles=files,
                tier=tier,
                allow_repo_binaries=allow_repo_binaries,
            )
        if tool_id == "trivy":
            fs_findings, err = _run_trivy_fs(
                manifest=manifest,
                repo_root=snapshot,
                files=files,
                tier=tier,
                allow_repo_binaries=allow_repo_binaries,
            )
            if err:
                return fs_findings, err, None
            try:
                config_findings, config_err = _run_trivy_config(
                    manifest=manifest,
                    repo_root=snapshot,
                    iac_files=_iac_files(files),
                    tier=tier,
                    allow_repo_binaries=allow_repo_binaries,
                )
            except AnalyzerTimedOutError as exc:
                raise AnalyzerTimedOutError(str(exc), fs_findings) from exc
            return fs_findings + config_findings, config_err, None
        msg = f"unsupported differential tool: {tool_id}"
        raise ValueError(msg)
    finally:
        shutil.rmtree(snapshot, ignore_errors=True)


def _timed_out_scan(
    tool_id: str, error: AnalyzerTimedOutError, head_findings: list[Finding]
) -> AdapterRunResult:
    """Report a scan with a side that timed out, keeping what the head side showed."""
    return replace(
        timed_out_result(tool_id, str(error)),
        findings=[
            item.model_copy(update={"introduced_by_pr": "unknown"}) for item in head_findings
        ],
    )


def run_differential_scan(
    *,
    tool_id: str,
    repo_root: Path,
    head_files: list[str],
    base_files: list[str],
    tier: TrustTier = "trusted",
    allow_repo_binaries: bool = True,
) -> AdapterRunResult:
    """Run base and head supply-chain scans; publish only the CVE delta (C2.1/C2.2)."""
    repo_root = repo_root.resolve()
    manifest = get_manifest(tool_id)

    if not head_files:
        return AdapterRunResult(
            findings=[],
            skipped=True,
            skip_reason=f"skipped {tool_id}: no head manifest paths",
        )

    if head_files == base_files:
        # Head and base resolve to the same manifest paths (e.g. scanning an
        # unchanged ``*.base`` lockfile). The CVE delta is empty by definition;
        # skip duplicate network scans that can flake under parallel xdist.
        return AdapterRunResult(findings=[])

    try:
        head_findings, head_err, head_pass_reason = _scan_side(
            tool_id,
            manifest=manifest,
            repo_root=repo_root,
            files=head_files,
            tier=tier,
            allow_repo_binaries=allow_repo_binaries,
        )
    except AnalyzerTimedOutError as exc:
        return _timed_out_scan(tool_id, exc, exc.findings)
    except ValueError:
        return AdapterRunResult(
            findings=[], skipped=True, tool_error=True, skip_reason="invalid supply-chain report"
        )
    if head_err:
        return AdapterRunResult(
            findings=head_findings, skipped=True, skip_reason=head_err, could_not_run=True
        )

    try:
        base_findings, base_err, _ = _scan_side(
            tool_id,
            manifest=manifest,
            repo_root=repo_root,
            files=base_files,
            tier=tier,
            allow_repo_binaries=allow_repo_binaries,
        )
    except AnalyzerTimedOutError as exc:
        return _timed_out_scan(tool_id, exc, head_findings)
    except ValueError:
        return AdapterRunResult(
            findings=head_findings,
            skipped=True,
            tool_error=True,
            skip_reason="invalid base supply-chain report",
        )
    if base_err and not head_findings:
        # The base side is incomplete, so its findings are not the PR's delta.
        return AdapterRunResult(
            findings=[],
            skipped=True,
            skip_reason=base_err,
            could_not_run=True,
        )

    if base_err:
        # The base side could not be scanned, so nothing shows which advisories the
        # change introduced. Report them without claiming novelty.
        logger.info("{}: base side not scanned — {}", tool_id, base_err)
        return AdapterRunResult(
            findings=[
                item.model_copy(update={"introduced_by_pr": "unknown"}) for item in head_findings
            ],
            pass_reason=head_pass_reason,
            could_not_run=True,
        )

    # A head side with nothing to scan keeps its reason on the passed row.
    return AdapterRunResult(
        findings=_delta_findings(
            base_findings,
            head_findings,
            head_path_of=dict(zip(base_files, head_files, strict=False)),
        ),
        pass_reason=head_pass_reason,
    )


def run_supply_chain_adapter(
    *,
    tool_id: str,
    repo_root: Path,
    changed_files: list[str],
    base_ref: str | None,
    tier: TrustTier = "trusted",
    allow_repo_binaries: bool = True,
) -> AdapterRunResult:
    """Run differential supply-chain adapters through the production adapter path (C2)."""
    from mergecraft.analyzers.registry import filter_changed_files_for_manifest

    if tool_id not in SUPPLY_CHAIN_DIFF_TOOLS:
        msg = f"unsupported supply-chain tool: {tool_id}"
        raise ValueError(msg)

    manifest = get_manifest(tool_id)
    scoped = filter_changed_files_for_manifest(manifest, changed_files)
    if not scoped:
        return AdapterRunResult(
            findings=[],
            skipped=True,
            skip_reason=f"skipped {tool_id}: no changed files match detect globs",
        )

    base_files: list[str] = []
    for head_rel in scoped:
        base_rel = _baseline_for(repo_root, head_rel, base_ref, tier=tier)
        base_files.append(base_rel or head_rel)

    return run_differential_scan(
        tool_id=tool_id,
        repo_root=repo_root,
        head_files=scoped,
        base_files=base_files,
        tier=tier,
        allow_repo_binaries=allow_repo_binaries,
    )


__all__ = ["SUPPLY_CHAIN_DIFF_TOOLS", "run_differential_scan", "run_supply_chain_adapter"]
