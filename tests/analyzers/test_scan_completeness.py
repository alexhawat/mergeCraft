"""Contract tests for incomplete catalog scans and malformed tool reports."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mergecraft.analyzers.parsers import _PARSERS, get_parser
from mergecraft.analyzers.pipeline import catalog_scan_status
from mergecraft.analyzers.registry import get_manifest, load_catalog
from mergecraft.mcp.tool_state import AnalyzerRunState, AnalyzerStatusRow
from mergecraft.utils.status_checks import _catalog_unavailable_banner

_EMPTY = {
    "bandit_json": '{"results":[]}',
    "biome_json": '{"diagnostics":[]}',
    "bundler_audit_json": '{"results":[]}',
    "cargo_audit_json": '{"vulnerabilities":{"list":[]},"warnings":{}}',
    "cargo_deny_json": "",
    "buf_native": "",
    "ember_template_lint_json": "[]",
    "jscpd_json": '{"duplicates":[]}',
    "knip_json": '{"files":[],"issues":[]}',
    "mypy_json": "",
    "osv_json": '{"results":[]}',
    "oxlint_json": '{"diagnostics":[]}',
    "prisma_lint_json": '{"violations":[]}',
    "pyright_json": '{"generalDiagnostics":[]}',
    "rustc_json": '{"reason":"build-finished","success":true}',
    "sarif": '{"version":"2.1.0","runs":[]}',
    "sqlfluff_json": "[]",
    "trivy_json": '{"SchemaVersion":2,"ArtifactName":"."}',
    "trufflehog_jsonl": "",
    **{
        f"{name}_json": "[]"
        for name in (
            "eslint",
            "gherkin_lint",
            "htmlhint",
            "markdownlint",
            "oasdiff",
            "ruff",
            "shellcheck",
            "squawk",
            "stylelint",
        )
    },
}
_TEXT = {"vulture_text", "checkmake_text", "luacheck_text", "tsc_pretty", "yamllint_parsable"}


def test_every_parser_has_a_shape() -> None:
    assert _EMPTY.keys() | _TEXT == _PARSERS.keys()


@pytest.mark.parametrize(("parser", "clean"), _EMPTY.items())
def test_report_shape(parser: str, clean: str, tmp_path: Path) -> None:
    manifest = next((m for m in load_catalog() if m.parser == parser), get_manifest("ruff"))
    parse = get_parser(parser)
    assert parse(clean, manifest=manifest, repo_root=tmp_path) == []
    for raw in ("{}", '{"error":"x"}', "null", "[1]", '{"Results":"x"}', '{"results":{}}'):
        with pytest.raises(ValueError):
            parse(raw, manifest=manifest, repo_root=tmp_path)


@pytest.mark.parametrize("status", ["unavailable", "tool-error"])
def test_missing_selected_tool_is_named(status: str) -> None:
    state = AnalyzerRunState(
        ran=True,
        analyzers=[
            AnalyzerStatusRow("ruff", "passed"),
            AnalyzerStatusRow("mypy", status),
            AnalyzerStatusRow("eslint", "unavailable"),
        ],
    )
    if status == "unavailable":
        state.analyzers[1].could_not_run = True
    ctx: Any = SimpleNamespace(tool_state=SimpleNamespace(analyzer_run=state))
    assert catalog_scan_status(state) == "incomplete"
    assert _catalog_unavailable_banner(ctx) == "analyzers: incomplete (mypy)"
