"""Native and SARIF analyzer output parsers."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from mergecraft.analyzers.finding import Finding
from mergecraft.analyzers.parsers.bandit_json import parse_bandit_json
from mergecraft.analyzers.parsers.biome_json import parse_biome_json
from mergecraft.analyzers.parsers.buf_native import parse_buf_native
from mergecraft.analyzers.parsers.bundler_audit_json import parse_bundler_audit_json
from mergecraft.analyzers.parsers.cargo_audit_json import parse_cargo_audit_json
from mergecraft.analyzers.parsers.cargo_deny_json import parse_cargo_deny_json
from mergecraft.analyzers.parsers.checkmake_text import parse_checkmake_text
from mergecraft.analyzers.parsers.ember_template_lint_json import parse_ember_template_lint_json
from mergecraft.analyzers.parsers.eslint_json import parse_eslint_json
from mergecraft.analyzers.parsers.gherkin_lint_json import parse_gherkin_lint_json
from mergecraft.analyzers.parsers.htmlhint_json import parse_htmlhint_json
from mergecraft.analyzers.parsers.jscpd_json import parse_jscpd_json
from mergecraft.analyzers.parsers.knip_json import parse_knip_json
from mergecraft.analyzers.parsers.luacheck_text import parse_luacheck_text
from mergecraft.analyzers.parsers.markdownlint_json import parse_markdownlint_json
from mergecraft.analyzers.parsers.mypy_json import parse_mypy_json
from mergecraft.analyzers.parsers.oasdiff_json import parse_oasdiff_json
from mergecraft.analyzers.parsers.osv_json import parse_osv_json
from mergecraft.analyzers.parsers.oxlint_json import parse_oxlint_json
from mergecraft.analyzers.parsers.prisma_lint_json import parse_prisma_lint_json
from mergecraft.analyzers.parsers.pyright_json import parse_pyright_json
from mergecraft.analyzers.parsers.ruff_json import parse_ruff_json
from mergecraft.analyzers.parsers.rustc_json import parse_rustc_json
from mergecraft.analyzers.parsers.sarif import parse_sarif
from mergecraft.analyzers.parsers.shellcheck_json import parse_shellcheck_json
from mergecraft.analyzers.parsers.sqlfluff_json import parse_sqlfluff_json
from mergecraft.analyzers.parsers.squawk_json import parse_squawk_json
from mergecraft.analyzers.parsers.stylelint_json import parse_stylelint_json
from mergecraft.analyzers.parsers.trivy_json import parse_trivy_json
from mergecraft.analyzers.parsers.trufflehog_jsonl import parse_trufflehog_jsonl
from mergecraft.analyzers.parsers.tsc_pretty import parse_tsc_pretty
from mergecraft.analyzers.parsers.vulture_text import parse_vulture_text
from mergecraft.analyzers.parsers.yamllint_parsable import parse_yamllint_parsable

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.analyzers.manifest import AnalyzerManifest

ParserFn = Callable[..., list[Finding]]

_PARSERS: dict[str, ParserFn] = {
    "bandit_json": parse_bandit_json,
    "buf_native": parse_buf_native,
    "sarif": parse_sarif,
    "ruff_json": parse_ruff_json,
    "eslint_json": parse_eslint_json,
    "biome_json": parse_biome_json,
    "oxlint_json": parse_oxlint_json,
    "mypy_json": parse_mypy_json,
    "pyright_json": parse_pyright_json,
    "oasdiff_json": parse_oasdiff_json,
    "osv_json": parse_osv_json,
    "squawk_json": parse_squawk_json,
    "trivy_json": parse_trivy_json,
    "trufflehog_jsonl": parse_trufflehog_jsonl,
    "shellcheck_json": parse_shellcheck_json,
    "cargo_audit_json": parse_cargo_audit_json,
    "cargo_deny_json": parse_cargo_deny_json,
    "vulture_text": parse_vulture_text,
    "tsc_pretty": parse_tsc_pretty,
    "knip_json": parse_knip_json,
    "jscpd_json": parse_jscpd_json,
    "bundler_audit_json": parse_bundler_audit_json,
    "sqlfluff_json": parse_sqlfluff_json,
    "rustc_json": parse_rustc_json,
    "gherkin_lint_json": parse_gherkin_lint_json,
    "htmlhint_json": parse_htmlhint_json,
    "stylelint_json": parse_stylelint_json,
    "yamllint_parsable": parse_yamllint_parsable,
    "markdownlint_json": parse_markdownlint_json,
    "prisma_lint_json": parse_prisma_lint_json,
    "luacheck_text": parse_luacheck_text,
    "checkmake_text": parse_checkmake_text,
    "ember_template_lint_json": parse_ember_template_lint_json,
}


def get_parser(parser_id: str) -> ParserFn:
    parser = _PARSERS.get(parser_id)
    if parser is None:
        msg = f"unknown analyzer parser: {parser_id!r}"
        raise KeyError(msg)

    def checked(raw: str, *, manifest: AnalyzerManifest, repo_root: Path) -> list[Finding]:
        findings = parser(raw, manifest=manifest, repo_root=repo_root)
        if any(not finding.path.strip() for finding in findings):
            msg = "analyzer output contains an empty finding path"
            raise ValueError(msg)
        return findings

    return checked


def parse_output(
    raw: str,
    *,
    manifest: AnalyzerManifest,
    repo_root: Path,
) -> list[Finding]:
    """Parse analyzer output text using the manifest's configured parser."""
    return get_parser(manifest.parser)(raw, manifest=manifest, repo_root=repo_root)


__all__ = ["get_parser", "parse_output"]
