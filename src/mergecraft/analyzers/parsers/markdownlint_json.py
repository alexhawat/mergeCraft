"""markdownlint-cli ``--json`` array parser."""

from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

from mergecraft.analyzers.finding import Finding, make_finding
from mergecraft.analyzers.parsers._common import (
    coerce_line,
    map_confidence,
    map_native_severity,
    require_fields,
    require_json_array,
    require_rows,
    require_string_list,
    resolve_repo_relative_path,
    taxonomy_category,
)

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.analyzers.manifest import AnalyzerManifest


def parse_markdownlint_json(
    raw: str, *, manifest: AnalyzerManifest, repo_root: Path
) -> list[Finding]:
    payload = require_json_array(raw, what="markdownlint JSON output")
    require_rows(payload)
    category = taxonomy_category(manifest)
    findings: list[Finding] = []
    for item in payload:
        require_fields(item, fileName=str, lineNumber=int)
        names = require_string_list(item.get("ruleNames"), "ruleNames")
        rule_id = "markdownlint"
        if isinstance(names, list) and names:
            rule_id = str(names[0])
        start_line = coerce_line(item.get("lineNumber", 1))
        message = str(item.get("ruleDescription") or item.get("errorDetail") or rule_id)
        # markdownlint 0.47.0 added warning support and 0.49.1 emits a per-finding
        # `severity`. Older releases omit it, so fall back to "error" — hardcoding
        # it meant a future `warning` would have been reported as a Major.
        #
        # An unmapped native raises, and adapters.py catches that as a parse
        # failure for the whole run — so one unexpected severity would drop every
        # finding, reported as "failed to parse analyzer output" with nothing
        # pointing at the cause. Degrade the odd finding instead of the run.
        native_severity = str(item.get("severity") or "error").strip().lower() or "error"
        if native_severity not in manifest.severity_map:
            logger.info(
                "markdownlint reported unmapped severity {!r}; grading it as error",
                native_severity,
            )
            native_severity = "error"
        findings.append(
            make_finding(
                tool=manifest.id,
                rule_id=rule_id,
                category=category,
                severity=map_native_severity(manifest, native_severity),
                confidence=map_confidence(None),
                message=message,
                path=resolve_repo_relative_path(
                    str(item.get("fileName") or ""), repo_root=repo_root
                )
                or "unknown.md",
                start_line=start_line,
                end_line=start_line,
                source="analyzer",
            )
        )
    return findings


__all__ = ["parse_markdownlint_json"]
