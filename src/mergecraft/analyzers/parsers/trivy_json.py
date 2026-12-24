"""Trivy JSON output parser."""

from __future__ import annotations

from typing import TYPE_CHECKING

from mergecraft.analyzers.finding import Finding, make_finding
from mergecraft.analyzers.parsers._common import (
    map_confidence,
    map_native_severity,
    require_fields,
    require_json_object,
    resolve_repo_relative_path,
    taxonomy_category,
)

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.analyzers.manifest import AnalyzerManifest


def parse_trivy_json(raw: str, *, manifest: AnalyzerManifest, repo_root: Path) -> list[Finding]:
    payload = require_json_object(raw, what="trivy JSON output")
    # Trivy omits Results on a clean target (json:",omitempty").
    if "Results" in payload:
        require_fields(payload, Results=list)
    else:
        require_fields(payload, SchemaVersion=int)

    category = taxonomy_category(manifest)
    findings: list[Finding] = []
    for result in payload.get("Results") or []:
        require_fields(result, Target=str)
        target = str(result.get("Target") or "unknown")
        path = resolve_repo_relative_path(target, repo_root=repo_root)
        if "Misconfigurations" in result:
            require_fields(result, Misconfigurations=list)
        misconfigs = result.get("Misconfigurations") or []
        for misconfig in misconfigs:
            require_fields(misconfig, ID=str)
            native_level = str(misconfig.get("Severity") or "unknown").casefold()
            rule_id = str(misconfig.get("ID") or "trivy-config")
            title = str(misconfig.get("Title") or misconfig.get("Description") or rule_id)
            findings.append(
                make_finding(
                    tool=manifest.id,
                    rule_id=rule_id,
                    category=category,
                    severity=map_native_severity(manifest, native_level),
                    confidence=map_confidence(None),
                    message=title,
                    path=path,
                    start_line=1,
                    end_line=1,
                    source="analyzer",
                )
            )
        if "Vulnerabilities" in result:
            require_fields(result, Vulnerabilities=list)
        for vulnerability in result.get("Vulnerabilities") or []:
            require_fields(vulnerability, VulnerabilityID=str)
            native_level = str(vulnerability.get("Severity") or "unknown").casefold()
            rule_id = str(vulnerability.get("VulnerabilityID") or "trivy")
            title = str(vulnerability.get("Title") or vulnerability.get("Description") or rule_id)
            pkg_name = str(vulnerability.get("PkgName") or "")
            fixed = str(vulnerability.get("FixedVersion") or "").strip()
            remediation = f"Upgrade to {fixed} or later" if fixed else None
            evidence = [f"package: {pkg_name}"] if pkg_name else []
            findings.append(
                make_finding(
                    tool=manifest.id,
                    rule_id=rule_id,
                    category=category,
                    severity=map_native_severity(manifest, native_level),
                    confidence=map_confidence(None),
                    message=title,
                    path=path,
                    start_line=1,
                    end_line=1,
                    source="analyzer",
                    remediation=remediation,
                    evidence=evidence,
                )
            )
    return findings


__all__ = ["parse_trivy_json"]
