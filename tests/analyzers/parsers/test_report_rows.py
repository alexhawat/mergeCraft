"""Every JSON parser rejects report rows missing the tool's required keys."""

from __future__ import annotations

from pathlib import Path

import pytest

from mergecraft.analyzers.parsers import get_parser
from mergecraft.analyzers.registry import load_catalog

# Each tool's documented empty result (W0.5) must remain a clean scan.
_CLEAN: dict[str, str] = {
    "bandit_json": '{"errors": [], "metrics": {}, "results": []}',
    "biome_json": '{"summary": {}, "diagnostics": [], "command": "lint"}',
    "buf_native": "",
    "bundler_audit_json": '{"version": "0.9.2", "results": []}',
    "cargo_audit_json": (
        '{"vulnerabilities": {"found": false, "count": 0, "list": []}, "warnings": {}}'
    ),
    "cargo_deny_json": "",
    "ember_template_lint_json": "{}",
    "eslint_json": "[]",
    "gherkin_lint_json": "[]",
    "htmlhint_json": "[]",
    "jscpd_json": '{"duplicates": [], "statistics": {}}',
    "knip_json": '{"files": [], "issues": []}',
    "markdownlint_json": "[]",
    "mypy_json": "",
    "oasdiff_json": "[]",
    "osv_json": '{"results": []}',
    "oxlint_json": "[]",
    "prisma_lint_json": '{"violations": []}',
    "pyright_json": '{"generalDiagnostics": []}',
    "ruff_json": "[]",
    "rustc_json": '{"reason": "build-finished", "success": true}',
    "sarif": '{"version": "2.1.0", "runs": []}',
    "shellcheck_json": "[]",
    "sqlfluff_json": "[]",
    "squawk_json": "[]",
    "stylelint_json": "[]",
    "trivy_json": '{"SchemaVersion": 2, "ArtifactName": ".", "ArtifactType": "filesystem"}',
    "trufflehog_jsonl": "",
}

# A report whose row lacks the tool's required keys must be a tool error, not clean.
_BAD_ROW: dict[str, str] = {
    "bandit_json": '{"results":[{"error":"x"}]}',
    "biome_json": '{"diagnostics":[{"error":"x"}]}',
    "buf_native": '{"error":"x"}',
    "bundler_audit_json": '{"results":[{"error":"x"}]}',
    "cargo_audit_json": '{"vulnerabilities":{"list":[{"error":"x"}]},"warnings":{}}',
    "cargo_deny_json": '{"error":"x"}',
    "ember_template_lint_json": '[{"error":"x"}]',
    "eslint_json": '[{"error":"x"}]',
    "gherkin_lint_json": '[{"error":"x"}]',
    "htmlhint_json": '[{"error":"x"}]',
    "jscpd_json": '{"duplicates":[{"error":"x"}]}',
    "knip_json": '{"files":[],"issues":[{"error":"x"}]}',
    "markdownlint_json": '[{"error":"x"}]',
    "mypy_json": '{"error":"x"}',
    "oasdiff_json": '[{"error":"x"}]',
    "osv_json": '{"results":[{"error":"x"}]}',
    "oxlint_json": '[{"error":"x"}]',
    "prisma_lint_json": '{"violations":[{"error":"x"}]}',
    "pyright_json": '{"generalDiagnostics":[{"error":"x"}]}',
    "ruff_json": '[{"error":"x"}]',
    "rustc_json": '{"error":"x"}',
    "sarif": '{"version":"2.1.0","runs":[{"error":"x"}]}',
    "shellcheck_json": '[{"error":"x"}]',
    "sqlfluff_json": '[{"error":"x"}]',
    "squawk_json": '[{"error":"x"}]',
    "stylelint_json": '[{"error":"x"}]',
    "trivy_json": '{"Results":[{"error":"x"}]}',
    "trufflehog_jsonl": '{"error":"x"}',
}


def _manifest(parser_id: str):
    return next((m for m in load_catalog() if m.parser == parser_id), None)


def _parse(parser_id: str, raw: str, tmp_path: Path):
    manifest = _manifest(parser_id)
    assert manifest is not None, f"no catalog manifest declares parser {parser_id}"
    return get_parser(parser_id)(raw, manifest=manifest, repo_root=tmp_path)


def test_every_json_parser_is_covered() -> None:
    json_parsers = {
        manifest.parser
        for manifest in load_catalog()
        if manifest.parser.endswith(("_json", "_jsonl"))
        or manifest.parser in {"buf_native", "sarif"}
    }
    assert set(_CLEAN) == json_parsers
    assert set(_BAD_ROW) == json_parsers


@pytest.mark.parametrize("parser_id", sorted(_CLEAN))
def test_real_clean_report_is_accepted(parser_id: str, tmp_path: Path) -> None:
    assert _parse(parser_id, _CLEAN[parser_id], tmp_path) == []


@pytest.mark.parametrize("parser_id", sorted(_BAD_ROW))
def test_report_row_missing_required_keys_is_a_tool_error(parser_id: str, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"JSON|requires|empty"):
        _parse(parser_id, _BAD_ROW[parser_id], tmp_path)
