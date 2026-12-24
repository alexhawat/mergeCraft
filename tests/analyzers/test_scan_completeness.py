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
    "ember_template_lint_json": "{}",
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
    if parser in {"mypy_json", "buf_native", "trufflehog_jsonl", "cargo_deny_json", "rustc_json"}:
        with pytest.raises(ValueError, match=r"."):
            parse("[]", manifest=manifest, repo_root=tmp_path)
    bad_shapes = ("{}", '{"error":"x"}', "null", "[1]", '{"Results":"x"}', '{"results":{}}')
    if parser == "ember_template_lint_json":
        bad_shapes = tuple(raw for raw in bad_shapes if raw != "{}")
    for raw in bad_shapes:
        with pytest.raises(ValueError, match=r"."):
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


def test_invalid_row_cannot_create_empty_path(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="empty finding path"):
        get_parser("ruff_json")(
            '[{"message":"missing filename"}]', manifest=get_manifest("ruff"), repo_root=tmp_path
        )


def test_withheld_hit_is_named_without_its_contents(tmp_path: Path) -> None:
    from mergecraft.analyzers.dispositions import DispositionLedger
    from mergecraft.analyzers.scope import scope_findings

    parse = get_parser("ruff_json")
    findings = parse(
        '[{"filename":"ignored.py","message":"private contents","code":"E401"},{"filename":"other.py","message":"other","code":"E402"}]',
        manifest=get_manifest("ruff"),
        repo_root=tmp_path,
    )
    ledger = DispositionLedger()
    ledger.register_raw(findings)
    kept = scope_findings(
        findings,
        diff_text="diff --git a/a.py b/a.py\n@@ -1 +1 @@\n-x\n+y\n",
        ledger=ledger,
        changed_paths=["a.py", "ignored.py"],
    )
    assert kept == []
    assert ledger.summary().dropped_by_stage == {"withheld": 1, "out_of_scope": 1}
    ctx: Any = SimpleNamespace(
        tool_state=SimpleNamespace(analyzer_run=AnalyzerRunState(ran=True, dispositions=ledger))
    )
    summary = _catalog_unavailable_banner(ctx) or ""
    assert f"ignored.py E401 {findings[0].severity}" in summary
    assert "private contents" not in summary
    assert "other.py" not in summary


@pytest.mark.parametrize("rule_id", ["RUSTSEC-2024-0001", "analyzers.sandbox-unavailable"])
def test_withheld_path_level_finding_is_metadata_only(rule_id: str) -> None:
    from mergecraft.analyzers.dispositions import DispositionLedger
    from mergecraft.analyzers.finding import make_finding
    from mergecraft.analyzers.scope import scope_findings

    finding = make_finding(
        tool="cargo-audit",
        rule_id=rule_id,
        category="Security & Privacy",
        severity="Major",
        confidence="certain",
        message="private report details",
        path="Cargo.lock",
        start_line=None,
        end_line=None,
        source="analyzer",
    )
    ledger = DispositionLedger()
    ledger.register_raw([finding])
    diff = "diff --git a/src/app.py b/src/app.py\n@@ -1 +1 @@\n-old\n+new\n"

    kept = scope_findings(
        [finding],
        diff_text=diff,
        ledger=ledger,
        changed_paths=["src/app.py", "Cargo.lock"],
    )

    assert kept == []
    assert ledger.summary().dropped_by_stage == {"withheld": 1}
    summary = ledger.withheld_summary()
    assert "Cargo.lock" in summary
    assert rule_id in summary
    assert "private report details" not in summary


@pytest.mark.parametrize("kind", ["sandbox", "egress", "isolation"])
def test_adapter_refusals(kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from mergecraft.analyzers import adapters, sandbox
    from mergecraft.analyzers.resolve import AnalyzerPlan

    plan = AnalyzerPlan(manifest_id="ruff", mode="repo-native", argv=("ruff",))
    monkeypatch.setattr(adapters, "resolve_analyzer", lambda **kw: plan)
    monkeypatch.setattr(adapters, "finalize_plan", lambda plan, **kw: plan)
    monkeypatch.setattr(
        sandbox, "analyzer_egress_skip_reason", lambda **kw: "refused" if kind == "egress" else None
    )
    monkeypatch.setattr(
        adapters,
        "plan_sandbox",
        lambda **kw: SimpleNamespace(
            can_run=kind != "sandbox", skip_reason="refused", context=None, skip_finding=None
        ),
    )
    monkeypatch.setattr(
        adapters,
        "run_plan",
        lambda *a, **kw: SimpleNamespace(ran=False, output="isolation unavailable"),
    )
    result = adapters.run_adapter(
        tool_id="ruff", repo_root=tmp_path, changed_files=["x.py"], tier="trusted"
    )
    assert result.skipped
    assert result.could_not_run
