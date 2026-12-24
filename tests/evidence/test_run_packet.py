"""Tests for the runtime seam that emits a packet from a finished run (#96).

These drive ``emit_run_packet`` against a realistic ``ToolContext`` — the
same object ``main()`` holds at end-of-run — and assert on the artifact that
lands on disk, not on the builder's return value. The defect these cover was
a missing *consumer*, so the assertions are about a file existing with real
content in it.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from pathlib import Path
from typing import Any

import pytest
from loguru import logger

from mergecraft.analyzers.finding import make_finding
from mergecraft.classify.blast_radius import ScopeSignal
from mergecraft.config.settings import RiskSettings
from mergecraft.evidence.packet import PACKET_SCHEMA_VERSION
from mergecraft.evidence.run_packet import (
    build_run_packet,
    classify_run_blast_radius,
    emit_run_packet,
    prepare_run_packet,
    resolve_packet_path,
    resolve_prepared_run_packet,
)
from mergecraft.mcp.context import PayloadEvent, RepoIdentity, ResolvedPayload, ToolContext
from mergecraft.mcp.tool_state import (
    AnalyzerRunState,
    AnalyzerStatusRow,
    ApprovalRecord,
    ProgressComment,
    init_tool_state,
    primary_repo_state,
)
from mergecraft.modes import compute_modes
from mergecraft.utils.diff_paths import changed_paths_from_diff
from mergecraft.utils.github import GitHubClient
from tests.support.publication import record_accepted

_MIGRATION_DIFF = """\
diff --git a/db/migrations/0007_drop_users.sql b/db/migrations/0007_drop_users.sql
new file mode 100644
--- /dev/null
+++ b/db/migrations/0007_drop_users.sql
@@ -0,0 +1,2 @@
+DROP TABLE users;
+ALTER TABLE accounts ADD COLUMN legacy boolean;
diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml
--- a/.github/workflows/ci.yml
+++ b/.github/workflows/ci.yml
@@ -1,2 +1,3 @@
 name: ci
+on: [push]
diff --git a/uv.lock b/uv.lock
--- a/uv.lock
+++ b/uv.lock
@@ -1,2 +1,3 @@
 version = 1
+requires-python = ">=3.14"
"""

_TRIVIAL_DIFF = """\
diff --git a/README.md b/README.md
--- a/README.md
+++ b/README.md
@@ -1,2 +1,2 @@
 # demo
-old line
+new line
"""


def _fix_proof_kwargs(classifier: Any) -> dict[str, Any]:
    """A non-fix ``fix_proof`` signal once the run classifier requires one.

    #1056 part 5 makes ``fix_proof`` a required keyword on ``classify_run_blast_radius``;
    a pull request that is not a fix leaves every part-2 gate exactly as before.
    """
    if "fix_proof" in inspect.signature(classifier).parameters:
        return {"fix_proof": {"required": False, "status": "not-required"}}
    return {}


def _classify_run(diff_text: str) -> Any:
    """Call the run's diff classifier with an undeclared scope once it requires one.

    #1056 part 3 makes ``scope`` a required keyword on ``classify_run_blast_radius``.
    """
    if "scope" in inspect.signature(classify_run_blast_radius).parameters:
        undeclared: ScopeSignal = {"declared": False, "globs": [], "invalid": False}
        return classify_run_blast_radius(
            diff_text, scope=undeclared, **_fix_proof_kwargs(classify_run_blast_radius)
        )
    return classify_run_blast_radius(diff_text, **_fix_proof_kwargs(classify_run_blast_radius))


def _make_ctx(
    tmp_path: Path,
    *,
    diff_text: str | None = _MIGRATION_DIFF,
    is_pr: bool = True,
    findings: list[dict[str, Any]] | None = None,
) -> ToolContext:
    """Build a ToolContext shaped like the one ``main()`` holds at end-of-run."""
    tool_state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    if diff_text is not None:
        diff_path = tmp_path / "pr-42.diff"
        diff_path.write_text(diff_text, encoding="utf-8")
        primary_repo_state(tool_state).diff_path = str(diff_path)
    tool_state.approval = ApprovalRecord(would_approve=True, sha="deadbeef")
    tool_state.analyzer_run = AnalyzerRunState(
        ran=True,
        analyzers=[AnalyzerStatusRow(id="ruff", status="completed", finding_count=1)],
        findings=findings if findings is not None else [_sample_finding()],
    )
    return ToolContext(
        agent_id="claude",
        repo=RepoIdentity(owner="acme", name="demo"),
        payload=ResolvedPayload(
            event=PayloadEvent(trigger="pull_request", issue_number=42, is_pr=is_pr),
        ),
        github=GitHubClient(token=""),
        github_installation_token="",
        git_token="",
        api_token="",
        modes=compute_modes("claude"),
        tool_state=tool_state,
        mcp_server_url="",
        tmpdir=str(tmp_path),
        resolved_model="claude-sonnet-4-5",
        trust_tier="trusted",
    )


def _sample_finding() -> dict[str, Any]:
    return make_finding(
        tool="ruff",
        rule_id="F401",
        category="Maintainability & Code Quality",
        severity="Minor",
        confidence="likely",
        message="unused import",
        path="db/migrations/0007_drop_users.sql",
        start_line=1,
        end_line=1,
        source="analyzer",
        introduced_by_pr="true",
    ).model_dump()


_UNSET: Any = object()


def _emit(
    ctx: ToolContext,
    *,
    run_succeeded: bool,
    packet: Any = _UNSET,
    extra_findings: list[Any] | None = None,
    **kwargs: Any,
) -> Path | None:
    if packet is _UNSET:
        packet = prepare_run_packet(
            ctx,
            run_succeeded=run_succeeded,
            change_id=kwargs.get("change_id"),
            extra_findings=extra_findings,
        )
    return emit_run_packet(
        ctx,
        packet=packet,
        **kwargs,
    )


@pytest.fixture(autouse=True)
def _isolate_packet_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep a stray RUNNER_TEMP / override from redirecting test artifacts."""
    monkeypatch.delenv("RUNNER_TEMP", raising=False)
    monkeypatch.delenv("MERGECRAFT_EVIDENCE_DIR", raising=False)


def test_emit_writes_a_packet_with_populated_blast_radius(tmp_path: Path) -> None:
    """The end-to-end artifact: a real file, with the section that was dead."""
    written = _emit(_make_ctx(tmp_path), run_succeeded=True)

    assert written is not None
    assert written.is_file(), "no packet reached disk — the emitter was not called"
    packet = json.loads(written.read_text(encoding="utf-8"))

    assert packet["schema_version"] == PACKET_SCHEMA_VERSION
    assert packet["change_id"] == "acme/demo#42"
    assert packet["blast_radius"] is not None, "blast_radius stayed None — classifier not consulted"
    assert packet["blast_radius"]["lane"] == "high"
    assert packet["blast_radius"]["auto_merge_lane"] == "forbidden"
    assert "migrations" in packet["blast_radius"]["categories"]
    assert packet["findings"], "analyzer findings did not reach the packet"
    assert packet["decision"] is not None
    assert packet["self_assessment"] == {"approved": True, "sha": "deadbeef"}


def test_packet_without_precomputed_grade_uses_risk_config(tmp_path: Path) -> None:
    """A skipped review still records base-side overrides and Jev's absence."""
    ctx = _make_ctx(tmp_path, diff_text=_TRIVIAL_DIFF.replace("README.md", "pyproject.toml"))
    ctx.tool_state.blast_rule_set = {"dependency_changes": {"lane": "high"}}
    ctx.tool_state.risk_settings = RiskSettings(mode="jev")

    written = _emit(ctx, run_succeeded=False)

    assert written is not None
    grade = json.loads(written.read_text(encoding="utf-8"))["blast_radius"]
    assert grade["lane"] == "high"
    assert grade["auto_merge_lane"] == "forbidden"
    by_code = {item["code"]: item for item in grade["reasons"]}
    assert by_code["deps.changed"]["lane"] == "high"
    assert by_code["jev.not.evaluated"]["lane"] == "low"


def test_packet_records_the_orchestrator_reviewed_head_sha(tmp_path: Path) -> None:
    """``reviewed_head_sha`` is the PR head the orchestrator checked out.

    It is not agent-controlled: the value comes from the run's checkout state,
    so a packet written by a review run always names exactly what it reviewed.
    """
    ctx = _make_ctx(tmp_path)
    primary_repo_state(ctx.tool_state).checkout_sha = "a" * 40

    written = _emit(ctx, run_succeeded=True)

    assert written is not None
    packet = json.loads(written.read_text(encoding="utf-8"))
    assert packet["reviewed_head_sha"] == "a" * 40


def test_packet_records_the_run_bound_progress_comment_id(tmp_path: Path) -> None:
    """``progress_comment_id`` names the run's sticky, written by the orchestrator."""
    ctx = _make_ctx(tmp_path)
    ctx.tool_state.progress_comment = ProgressComment(id="555", type="issue")

    written = _emit(ctx, run_succeeded=True)

    assert written is not None
    packet = json.loads(written.read_text(encoding="utf-8"))
    assert packet["progress_comment_id"] == 555


def test_packet_run_bound_fields_default_to_none_without_run_state(tmp_path: Path) -> None:
    """A run with no checkout or sticky records null, never a fabricated value."""
    ctx = _make_ctx(tmp_path)

    written = _emit(ctx, run_succeeded=True)

    assert written is not None
    packet = json.loads(written.read_text(encoding="utf-8"))
    assert packet["reviewed_head_sha"] is None
    assert packet["progress_comment_id"] is None


def test_files_changed_includes_scope_exception_paths(tmp_path: Path) -> None:
    """Workflows, migrations and lockfiles reach the packet via analyzers/scope."""
    written = _emit(_make_ctx(tmp_path), run_succeeded=True)
    assert written is not None
    packet = json.loads(written.read_text(encoding="utf-8"))

    assert set(packet["files_changed"]) == {
        ".github/workflows/ci.yml",
        "db/migrations/0007_drop_users.sql",
        "uv.lock",
    }


def test_deterministic_checks_carry_the_catalog_command(tmp_path: Path) -> None:
    """Analyzer rows become packet rows with the command that actually ran."""
    written = _emit(_make_ctx(tmp_path), run_succeeded=True)
    assert written is not None
    checks = json.loads(written.read_text(encoding="utf-8"))["deterministic_checks"]

    assert [check["name"] for check in checks] == ["ruff"]
    assert checks[0]["status"] == "completed"
    assert checks[0]["command"], "command must be recorded, not blank"


def test_resolve_prepared_run_packet_refinalizes_on_outcome_change(tmp_path: Path) -> None:
    """Publish-time success must not stick when finalize reports run failure (cd6ff87c)."""
    ctx = _make_ctx(tmp_path, diff_text=_TRIVIAL_DIFF)
    record_accepted(ctx)

    first = resolve_prepared_run_packet(ctx, run_succeeded=True)
    assert first is not None
    assert first.decision is not None
    assert first.decision.verdict == "success"

    cached = ctx.tool_state.prepared_run_packet
    assert cached is not None
    assert cached.decision is None, "cache must hold the evidence shell without a baked verdict"

    second = resolve_prepared_run_packet(ctx, run_succeeded=False)
    assert second is not None
    assert second.decision is not None
    assert second.decision.verdict != "success"
    assert second.decision.verdict == "neutral"


def test_failed_run_still_emits_a_packet(tmp_path: Path) -> None:
    """Evidence matters most when the run did not succeed."""
    written = _emit(
        _make_ctx(tmp_path, diff_text=None, findings=[]),
        run_succeeded=False,
    )

    assert written is not None
    decision = json.loads(written.read_text(encoding="utf-8"))["decision"]
    assert decision["verdict"] == "neutral", (
        "failed run without blockers must not propagate a permissive outcome (D3)"
    )


def test_self_assessment_alone_never_yields_auto_merge(tmp_path: Path) -> None:
    """#41's hard rule survives the wiring: prose cannot outvote the evidence."""
    ctx = _make_ctx(tmp_path, diff_text=None, findings=[])
    written = _emit(ctx, run_succeeded=True)

    assert written is not None
    packet = json.loads(written.read_text(encoding="utf-8"))
    assert packet["self_assessment"]["approved"] is True
    assert packet["decision"]["verdict"] == "neutral", (
        "self-assessment-only packet must reach neutral verdict per #41 (D3)"
    )
    assert packet["decision"]["action"] != "auto_merge", (
        "self-assessment-only run must not route to auto_merge gate action (#41)"
    )


def test_non_pr_run_emits_nothing(tmp_path: Path) -> None:
    """A run with no proposed merge has no change to attest to."""
    assert emit_run_packet(_make_ctx(tmp_path, is_pr=False)) is None


def test_emission_never_raises_into_the_run(tmp_path: Path) -> None:
    """A packet is an audit artifact; failing to write one cannot fail the run."""
    ctx = _make_ctx(tmp_path)
    ctx.tool_state.repos.clear()  # primary_repo_state() will raise

    prepared = prepare_run_packet(ctx, run_succeeded=True)
    assert prepared is None
    assert emit_run_packet(ctx, packet=prepared) is None


def test_emit_run_packet_does_not_rebuild_when_packet_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _make_ctx(tmp_path)
    packet = build_run_packet(ctx, change_id="acme/demo#42", run_succeeded=True)
    calls = {"n": 0}

    def _boom(*args: object, **kwargs: object) -> None:
        calls["n"] += 1
        msg = "must not rebuild"
        raise RuntimeError(msg)

    monkeypatch.setattr("mergecraft.evidence.run_packet.build_run_packet", _boom)
    written = emit_run_packet(ctx, packet=packet)
    assert calls["n"] == 0
    assert written is not None
    assert json.loads(written.read_text(encoding="utf-8"))["change_id"] == packet.change_id


def test_missing_diff_leaves_blast_radius_unset(tmp_path: Path) -> None:
    """No diff means no classification — not a fabricated 'low' lane."""
    written = _emit(_make_ctx(tmp_path, diff_text=None), run_succeeded=True)

    assert written is not None
    assert json.loads(written.read_text(encoding="utf-8"))["blast_radius"] is None


def test_explicit_change_id_and_output_path_are_honored(tmp_path: Path) -> None:
    """The offline path supplies both, having no PR and its own destination."""
    target = tmp_path / "nested" / "packet.json"
    written = _emit(
        _make_ctx(tmp_path, is_pr=False),
        run_succeeded=True,
        change_id="local/demo@origin/main",
        output_path=target,
    )

    assert written == target
    assert json.loads(target.read_text(encoding="utf-8"))["change_id"] == "local/demo@origin/main"


def test_extra_findings_merge_without_duplicating(tmp_path: Path) -> None:
    """Agent findings join analyzer findings, deduplicated by fingerprint."""
    duplicate = make_finding(**_sample_finding_kwargs())
    written = _emit(
        _make_ctx(tmp_path),
        run_succeeded=True,
        extra_findings=[duplicate],
    )

    assert written is not None
    findings = json.loads(written.read_text(encoding="utf-8"))["findings"]
    # Assert the dedup property itself rather than the packet's total, which
    # also carries trajectory findings since Batch C (#43).
    matches = [f for f in findings if f["fingerprint"] == duplicate.fingerprint]
    assert len(matches) == 1, "the same finding from two sources must not double-count"


def _sample_finding_kwargs() -> dict[str, Any]:
    return {
        "tool": "ruff",
        "rule_id": "F401",
        "category": "Maintainability & Code Quality",
        "severity": "Minor",
        "confidence": "likely",
        "message": "unused import",
        "path": "db/migrations/0007_drop_users.sql",
        "start_line": 1,
        "end_line": 1,
        "source": "analyzer",
        "introduced_by_pr": "true",
    }


class TestPacketPathResolution:
    """``resolve_packet_path`` must land outside the checkout and survive the step."""

    def test_prefers_the_explicit_override(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("MERGECRAFT_EVIDENCE_DIR", "/tmp/override")
        monkeypatch.setenv("RUNNER_TEMP", "/tmp/runner")
        path = resolve_packet_path(tmpdir="/tmp/run", change_slug="acme-demo-42")
        assert path.parent == Path("/tmp/override")

    def test_falls_back_to_runner_temp(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("MERGECRAFT_EVIDENCE_DIR", raising=False)
        monkeypatch.setenv("RUNNER_TEMP", "/tmp/runner")
        path = resolve_packet_path(tmpdir="/tmp/run", change_slug="acme-demo-42")
        assert path.parent == Path("/tmp/runner/mergecraft")

    def test_falls_back_to_the_run_tmpdir(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("MERGECRAFT_EVIDENCE_DIR", raising=False)
        monkeypatch.delenv("RUNNER_TEMP", raising=False)
        path = resolve_packet_path(tmpdir="/tmp/run", change_slug="acme-demo-42")
        assert path.parent == Path("/tmp/run/evidence")


class TestActionOutputSurfacing:
    """The packet is worthless to an operator if its path never leaves the run.

    Retargeted (test-creator, W5 xfail reconciliation) from the dead
    ``action`` package's ``entry`` module (``_write_outputs``) onto the
    *live* entrypoint — ``action.yml`` -> ``docker-entrypoint.sh`` ->
    ``mergecraft gha`` -> ``cli/gha_cmd.py::_run_main`` (confirmed via
    ``action.yml``). W5.4 pinned the output value as the packet JSON body
    itself (heredoc-delimited), not the bare path the dead writer used — see
    ``cli/gha_cmd.py::_write_evidence_packet_output``.
    """

    def test_packet_path_is_written_to_github_output(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from mergecraft.cli.gha_cmd import _write_evidence_packet_output

        packet_path = tmp_path / "packet.json"
        packet_path.write_text('{"schema_version": "1.5.0"}', encoding="utf-8")
        output_file = tmp_path / "gh_output"
        monkeypatch.setenv("GITHUB_OUTPUT", str(output_file))

        _write_evidence_packet_output(str(packet_path))

        written = output_file.read_text(encoding="utf-8")
        assert "evidence_packet" in written
        assert '{"schema_version": "1.5.0"}' in written

    def test_absent_packet_omits_the_output(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A workflow must be able to gate on the output being set at all.

        Drives the real ``_run_main`` orchestration (not the writer in
        isolation) since the "no packet" case is ``_run_main`` choosing not
        to call ``_write_evidence_packet_output`` at all when
        ``MainResult.evidence_packet_path`` is falsy — that call-site
        decision is exactly what this test pins.
        """
        from mergecraft.cli.gha_cmd import _run_main
        from mergecraft.main import MainResult

        output_file = tmp_path / "gh_output"
        output_file.touch()
        monkeypatch.setenv("GITHUB_OUTPUT", str(output_file))

        async def _fake_main() -> MainResult:
            return MainResult(success=True, result="ok", evidence_packet_path=None)

        import mergecraft.main as main_mod

        monkeypatch.setattr(main_mod, "main", _fake_main)

        asyncio.run(_run_main())

        assert "evidence_packet" not in output_file.read_text(encoding="utf-8")

    def test_action_yml_declares_the_output(self) -> None:
        """The Python side writing the key is only half the Action contract."""
        import yaml

        action = yaml.safe_load(
            (Path(__file__).resolve().parents[2] / "action.yml").read_text(encoding="utf-8")
        )
        assert "evidence_packet" in action["outputs"]


class TestBlastRadiusFromDiff:
    """The classifier is fed from the analyzer scope parser, not a second one."""

    def test_empty_diff_classifies_to_nothing(self) -> None:
        assert _classify_run("") is None

    def test_lockfile_change_is_detected(self) -> None:
        classification = _classify_run(_MIGRATION_DIFF)
        assert classification is not None
        assert "dependency_changes" in classification.categories

    def test_changed_paths_are_deduplicated_and_sorted(self) -> None:
        paths = changed_paths_from_diff(_MIGRATION_DIFF)
        assert paths == sorted(set(paths))


class TestModePromptVersions:
    """S5 (#145) — the packet names the prompt that produced its verdict, not the catalog.

    The catalog (``ctx.modes``) carries every available mode; ``state.selected_mode``
    is the one the agent actually dispatched on. The packet must record the latter
    so an archived verdict is attributable to the prompt that produced it. These
    tests pin both branches so the catalog-vs-selected confusion the review found
    cannot regress.
    """

    def test_run_packet_emits_only_selected_mode(self, tmp_path: Path) -> None:
        """A run that selected ``Review`` records exactly one row, on the Review mode."""
        ctx = _make_ctx(tmp_path)
        # ``_make_ctx`` seeds a full ``compute_modes(...)`` catalog; mark just
        # the Review mode as dispatched. ``build_run_packet`` must ignore
        # every other mode in the catalog.
        ctx.tool_state.selected_mode = "Review"
        packet = build_run_packet(ctx, change_id="acme/demo#42", run_succeeded=True)

        versions = packet.mode_prompt_versions
        assert versions is not None
        assert len(versions) == 1, (
            f"expected one ModePromptVersion row, got {len(versions)} — "
            "ctx.modes (catalog) leaked into mode_prompt_versions"
        )
        only = versions[0]
        assert only.mode_name == "Review"
        # The version should match the catalog's Review mode version, not be
        # the empty string for "unknown catalog entry".
        expected_version = next(m.version for m in ctx.modes if m.name == "Review")
        assert only.prompt_version == expected_version

    def test_run_packet_no_selected_mode_yields_empty_field(self, tmp_path: Path) -> None:
        """A run with no selected mode emits an empty ``mode_prompt_versions`` list."""
        ctx = _make_ctx(tmp_path)
        assert ctx.tool_state.selected_mode is None  # _make_ctx leaves it unset
        packet = build_run_packet(ctx, change_id="acme/demo#42", run_succeeded=True)

        # An empty sequence is normalised to ``None`` at the packet wire
        # boundary (``build_packet`` and the existing schema contract); this
        # matches what the pre-S5 envelope returns when no mode ran.
        assert packet.mode_prompt_versions is None or (len(packet.mode_prompt_versions) == 0)


def test_merge_findings_empty_fingerprint_does_not_duplicate() -> None:
    """Empty fingerprints must not always append; use a stable fallback key."""
    from mergecraft.analyzers.finding import Finding
    from mergecraft.evidence.merge import merge_findings

    shared = {
        "tool": "agent",
        "rule_id": "X",
        "category": "Security & Privacy",
        "severity": "Major",
        "confidence": "certain",
        "message": "same issue",
        "path": "src/a.py",
        "start_line": 3,
        "end_line": 3,
        "fingerprint": "",
        "evidence": [],
        "remediation": None,
        "autofix": None,
        "introduced_by_pr": "true",
        "source": "agent",
        "cluster_id": None,
    }
    left = Finding.model_validate(shared)
    right = Finding.model_validate(shared)
    merged = merge_findings([left], [right])
    assert len(merged) == 1


def test_merge_findings_keeps_higher_severity_on_fingerprint_collision() -> None:
    """A Major/Critical CI row must not lose to an earlier Minor agent duplicate."""
    from mergecraft.analyzers.finding import make_finding
    from mergecraft.evidence.merge import merge_findings

    agent = make_finding(
        tool="agent",
        rule_id="F401",
        category="Maintainability & Code Quality",
        severity="Minor",
        confidence="certain",
        message="unused import",
        path="src/app.py",
        start_line=3,
        end_line=3,
        source="agent",
        fingerprint="same-fp",
    )
    ci = make_finding(
        tool="ruff",
        rule_id="F401",
        category="Maintainability & Code Quality",
        severity="Major",
        confidence="certain",
        message="unused import",
        path="src/app.py",
        start_line=3,
        end_line=3,
        source="ci",
        fingerprint="same-fp",
    )
    merged = merge_findings([agent], [ci])
    assert len(merged) == 1
    assert merged[0].severity == "Major"
    assert merged[0].source == "ci"


def test_typed_findings_from_rows_skips_pydantic_validation_error() -> None:
    from pydantic import ValidationError

    from mergecraft.analyzers.finding import Finding
    from mergecraft.evidence.merge import typed_findings_from_rows

    valid = make_finding(
        tool="ruff",
        rule_id="F401",
        category="Maintainability & Code Quality",
        severity="Minor",
        confidence="likely",
        message="unused import",
        path="src/app.py",
        start_line=1,
        end_line=1,
        source="analyzer",
    )
    extra_field = {**valid.model_dump(), "not_a_finding_field": True}
    missing = {"tool": "ruff"}
    with pytest.raises((ValidationError, ValueError)):
        Finding.model_validate(extra_field)

    typed = typed_findings_from_rows([valid.model_dump(), extra_field, missing, "nope"])
    assert len(typed) == 1
    assert typed[0].rule_id == "F401"


def test_load_run_findings_skips_malformed_agent_row(tmp_path: Path) -> None:
    from mergecraft.evidence.findings import load_run_findings

    ctx = _make_ctx(tmp_path)
    good = make_finding(
        tool="agent",
        rule_id="A1",
        category="Maintainability & Code Quality",
        severity="Minor",
        confidence="likely",
        message="note",
        path="src/app.py",
        start_line=1,
        end_line=1,
        source="agent",
    )
    ctx.tool_state.agent_findings = [good.model_dump(), {"tool": "bad"}]
    loaded = load_run_findings(ctx)
    assert any(row.rule_id == "A1" for row in loaded)


def test_load_run_findings_keeps_ci_blocker_over_agent_minor(tmp_path: Path) -> None:
    from mergecraft.ci.evidence import record_ci_findings
    from mergecraft.evidence.findings import load_run_findings

    ctx = _make_ctx(tmp_path)
    agent = make_finding(
        tool="agent",
        rule_id="F401",
        category="Maintainability & Code Quality",
        severity="Minor",
        confidence="certain",
        message="unused import",
        path="src/app.py",
        start_line=3,
        end_line=3,
        source="agent",
        fingerprint="same-fp",
    )
    ci = make_finding(
        tool="ruff",
        rule_id="F401",
        category="Maintainability & Code Quality",
        severity="Critical",
        confidence="certain",
        message="unused import",
        path="src/app.py",
        start_line=3,
        end_line=3,
        source="ci",
        fingerprint="same-fp",
    )
    ctx.tool_state.agent_findings = [agent.model_dump()]
    record_ci_findings(ctx.tool_state, [ci])
    loaded = load_run_findings(ctx)
    matching = [item for item in loaded if item.fingerprint == "same-fp"]
    assert len(matching) == 1
    assert matching[0].severity == "Critical"
    assert matching[0].source == "ci"


def _capture_logs() -> tuple[list[tuple[str, str]], int]:
    """Loguru sink capture — ``caplog`` does not bridge to loguru in this repo
    without a project-wide interceptor (see ``tests/agents/test_cov_codex_paths.py``).
    """
    records: list[tuple[str, str]] = []

    def _sink(record: Any) -> None:
        entry = record.record
        records.append((entry["level"].name, entry["message"]))

    return records, logger.add(_sink, level="DEBUG")


async def test_verified_agent_finding_survives_load_run_findings(tmp_path: Path) -> None:
    """The #623 regression: a verified agent finding must reach the packet.

    Builds the stored row the way ``verify_agent_findings_tool`` actually
    builds it in production — through ``normalize_agent_findings_via_pipeline``
    / ``agent_finding_to_finding`` — rather than hand-writing a dict that
    happens to already be ``Finding``-shaped, which is why the earlier test
    (``test_load_run_findings_skips_malformed_agent_row``) never caught the
    #623 bug: it only ever fed ``load_run_findings`` a correctly-shaped row.
    """
    from mergecraft.evidence.findings import load_run_findings
    from mergecraft.mcp.verification import verify_agent_findings_tool

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    ctx = _make_ctx(tmp_path, findings=[])

    result = await verify_agent_findings_tool(ctx).execute(
        {
            "findings": [
                {
                    "path": "src/app.py",
                    "line": 1,
                    "severity": "Critical",
                    "body": "this token is logged in plaintext",
                }
            ]
        }
    )
    payload = json.loads(result.content[0]["text"])
    assert payload["ready"] is True
    assert len(payload["dispatch"]) == 1, "the drafted finding never reached the verifier queue"
    dispatch_fingerprint = payload["dispatch"][0]["fingerprint"]

    loaded = load_run_findings(ctx)
    matching = [item for item in loaded if item.fingerprint == dispatch_fingerprint]
    assert len(matching) == 1, (
        "the verified agent finding never reached load_run_findings — the #623 leak"
    )
    assert matching[0].message == "this token is logged in plaintext"


def test_dropped_finding_rows_warn_and_produce_run_health_finding(tmp_path: Path) -> None:
    """Task 1/2 together: a discarded row is loud (warning) and visible in the packet."""
    ctx = _make_ctx(tmp_path, findings=[])
    ctx.tool_state.agent_findings = [{"tool": "bad", "path": "src/app.py"}]

    records, sink_id = _capture_logs()
    try:
        written = _emit(ctx, run_succeeded=True)
    finally:
        logger.remove(sink_id)

    warnings = [
        message
        for level, message in records
        if level == "WARNING" and "malformed finding row" in message
    ]
    assert warnings, "a dropped finding row must log at warning, not swallow the failure"
    assert "src/app.py" in warnings[0], "identifying info (path) must reach the log line"

    assert written is not None
    packet = json.loads(written.read_text(encoding="utf-8"))
    run_health = packet.get("run_health")
    assert run_health is not None, "a dropped row must produce a run_health section"
    assert run_health["conclusion"] == "advisory"
    findings = run_health["findings"]
    assert any("1 finding row" in item["message"] for item in findings)
    assert all(item["scope"] == "run" for item in findings), (
        "a dropped-row finding must be run-scoped so it can never block approval"
    )

    decision = packet["decision"]
    assert decision["verdict"] != "failure", (
        "a run-scoped health finding must never block approval on its own"
    )


def test_packet_audit_flags_a_worked_run_with_no_completion_signal(tmp_path: Path) -> None:
    """Control for #1074: work without a completion claim is still flagged."""
    from mergecraft.evidence.trajectory import record_tool_call

    ctx = _make_ctx(tmp_path)
    record_tool_call(
        ctx.tool_state,
        tool="shell",
        arguments={"command": "cat src/app.py"},
        ok=True,
    )

    packet = build_run_packet(ctx, run_succeeded=True)

    health = packet.run_health
    rule_ids = {finding.rule_id for finding in health.findings} if health else set()
    assert "missing-completion-signal" in rule_ids


def test_packet_audit_counts_the_in_flight_terminal_call_as_completion(
    tmp_path: Path,
) -> None:
    """#1074: the record renders inside the terminal publish call, before that
    call lands on the trajectory — the in-flight call is the signal."""
    from mergecraft.evidence.trajectory import record_tool_call

    ctx = _make_ctx(tmp_path)
    record_tool_call(
        ctx.tool_state,
        tool="shell",
        arguments={"command": "cat src/app.py"},
        ok=True,
    )

    packet = build_run_packet(ctx, run_succeeded=True, in_flight_tool="create_pull_request_review")

    health = packet.run_health
    rule_ids = {finding.rule_id for finding in health.findings} if health else set()
    assert "missing-completion-signal" not in rule_ids


def test_zero_finding_packet_with_in_flight_terminal_call_has_no_run_health_rows(
    tmp_path: Path,
) -> None:
    """#1074, the clean case: zero findings anywhere, and the audit stays silent.

    No analyzer finding, no diff, one read call, no completion claim — the
    in-flight terminal call alone suppresses ``missing-completion-signal``, so
    a clean self-published run emits no run-health rows at all.

    The approval gate's zero-typed-findings attestation still reads a non-empty
    findings list, so this packet's decision remains ``neutral`` until the
    clean-approve attestation change (#1072) lands; that layer owns
    ``gates.py`` and pins ``decision.verdict == "success"`` for this shape.
    """
    from mergecraft.evidence.trajectory import record_tool_call

    ctx = _make_ctx(tmp_path, diff_text=None, findings=[])
    record_tool_call(
        ctx.tool_state,
        tool="shell",
        arguments={"command": "cat src/app.py"},
        ok=True,
    )

    packet = build_run_packet(ctx, run_succeeded=True, in_flight_tool="create_pull_request_review")

    assert packet.findings == []
    assert packet.run_health is None or packet.run_health.findings == []


def test_zero_finding_packet_without_in_flight_tool_keeps_the_signal(
    tmp_path: Path,
) -> None:
    """Green guard: the suppression is scoped to the in-flight terminal call."""
    from mergecraft.evidence.trajectory import record_tool_call

    ctx = _make_ctx(tmp_path, diff_text=None, findings=[])
    record_tool_call(
        ctx.tool_state,
        tool="shell",
        arguments={"command": "cat src/app.py"},
        ok=True,
    )

    packet = build_run_packet(ctx, run_succeeded=True)

    health = packet.run_health
    assert health is not None
    assert any(f.rule_id == "missing-completion-signal" for f in health.findings)


def test_emit_run_packet_skips_without_rebuild_when_packet_omitted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _make_ctx(tmp_path)
    calls = {"n": 0}

    def _boom(*args: object, **kwargs: object) -> None:
        calls["n"] += 1
        msg = "must not rebuild"
        raise RuntimeError(msg)

    monkeypatch.setattr("mergecraft.evidence.run_packet.build_run_packet", _boom)
    assert emit_run_packet(ctx) is None
    assert emit_run_packet(ctx, packet=None) is None
    assert calls["n"] == 0


def test_emit_and_status_do_not_accept_unused_assembly_kwargs() -> None:
    import inspect

    from mergecraft.utils.status_checks import report_status_checks

    emit_params = inspect.signature(emit_run_packet).parameters
    assert "run_succeeded" not in emit_params
    assert "extra_findings" not in emit_params
    status_params = inspect.signature(report_status_checks).parameters
    assert "extra_findings" not in status_params
    assert "run_succeeded" in status_params


def test_deterministic_checks_unknown_id_is_keyerror_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.evidence import run_packet as run_packet_mod

    ctx = _make_ctx(tmp_path)
    ctx.tool_state.analyzer_run = AnalyzerRunState(
        ran=True,
        analyzers=[AnalyzerStatusRow(id="not-a-catalog-tool", status="completed", finding_count=0)],
    )
    packet = build_run_packet(ctx, run_succeeded=True)
    names = {row.name: row.command for row in packet.deterministic_checks}
    assert names["not-a-catalog-tool"] == "not-a-catalog-tool"

    def _raise_os(*_args: object, **_kwargs: object) -> None:
        msg = "catalog unreadable"
        raise OSError(msg)

    monkeypatch.setattr("mergecraft.analyzers.registry.get_manifest", _raise_os)
    with pytest.raises(OSError, match="catalog unreadable"):
        run_packet_mod._deterministic_checks(ctx.tool_state)


def test_malformed_diff_preserves_packet_but_cannot_approve(tmp_path: Path) -> None:
    """A malformed path header is missing scope evidence, not an assembly crash."""
    ctx = _make_ctx(
        tmp_path, diff_text="diff --git a/x b/y b/z\nsimilarity index 100%\n", findings=[]
    )
    packet = build_run_packet(ctx, run_succeeded=True)
    assert packet.decision is not None
    assert packet.decision.verdict != "success"
    assert packet.blast_radius is None
    assert packet.run_health is not None
    assert any(row.rule_id == "unparseable-diff-paths" for row in packet.run_health.findings)


def test_report_summarizes_emitted_packets_and_deduplicates_copies(tmp_path: Path) -> None:
    from shutil import copyfile

    from typer.testing import CliRunner

    from mergecraft.agents.shared import AgentUsage
    from mergecraft.cli.app import app

    for filename, change, cost, duration in (
        ("packet-opencode-go.json", 42, 1.25, 10.0),
        ("packet-codex.json", 42, 0.75, 30.0),
        ("other-merge-evidence-packet.json", 43, 0.0, 20.0),
        ("run-packet.json", 44, None, 0.0),
    ):
        ctx = _make_ctx(tmp_path)
        packet = prepare_run_packet(ctx, run_succeeded=True, change_id=f"acme/demo#{change}")
        assert packet is not None
        if duration:
            ctx.tool_state.phase_elapsed_s["agent"] = duration
        if cost is not None:
            ctx.tool_state.usage_entries.append(AgentUsage("claude", 1, 1, cost_usd=cost))
        assert emit_run_packet(ctx, packet=packet, output_path=tmp_path / filename)

    duplicate_dir = tmp_path / "copy"
    duplicate_dir.mkdir()
    copyfile(tmp_path / "packet-opencode-go.json", duplicate_dir / "run-packet.json")
    output = tmp_path / "report.json"

    runner = CliRunner()
    invocation = ["report", str(tmp_path), "--output", str(output)]
    result = runner.invoke(app, invocation)
    assert result.exit_code == 0, result.output
    data = json.loads(output.read_text())
    assert data["cost_per_pr_usd"] == 1.0
    assert data["time_to_review_seconds"] == 20.0
    assert data["runs"] == 4
    assert data["pull_requests"] == 3
    assert data["costed_pull_requests"] == 2
    assert data["timed_runs"] == 3
    assert runner.invoke(app, invocation).exit_code != 0
    assert json.loads(output.read_text()) == data


def test_report_counts_legacy_and_conflicting_packets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from mergecraft.agents.shared import AgentUsage
    from mergecraft.cli.app import app

    monkeypatch.chdir(tmp_path)
    artifacts = Path("artifacts")
    artifacts.mkdir()
    for change, success, tier in ((42, True, None), (43, False, None), (44, True, "skip")):
        ctx = _make_ctx(tmp_path)
        ctx.tool_state.phase_elapsed_s["agent"] = 5
        ctx.tool_state.usage_entries.append(AgentUsage("claude", 1, 1, cost_usd=1))
        path = artifacts / f"packet-{change}.json"
        assert _emit(ctx, run_succeeded=success, change_id=f"acme/demo#{change}", output_path=path)
        payload = json.loads(path.read_text())
        if change == 43:
            # Older packets did not identify the invocation or record cost.
            payload.pop("run_id")
            for key in ("recorded_cost_usd", "cost_availability", "cost_notes"):
                payload["run_metrics"].pop(key)
            payload["schema_version"] = "1.19.0"
        if tier is not None:
            payload["triage"] = {"tier": tier}
        path.write_text(json.dumps(payload))

    conflict = json.loads((artifacts / "packet-42.json").read_text())
    conflict["run_metrics"]["recorded_cost_usd"] = 2
    (artifacts / "packet-conflict.json").write_text(json.dumps(conflict))
    (artifacts / "packet-broken.json").write_text("{")
    (artifacts / "packet-symlink.json").symlink_to("packet-43.json")
    linked_dir = artifacts / "linked"
    linked_dir.symlink_to(".", target_is_directory=True)

    runner = CliRunner()
    result = runner.invoke(app, ["report", "artifacts", "-o", "summary.json"])
    assert result.exit_code == 0, result.output
    data = json.loads(Path("summary.json").read_text())
    assert data["acceptance_rate"] is None
    assert data["cost_per_pr_usd"] is None
    assert data["time_to_review_seconds"] == 5
    assert data["runs"] == 2
    assert data["skipped_runs"] == 1
    assert data["timed_runs"] == 1
    assert data["conflicting_runs"] == 1
    assert data["invalid_packets"] == 2
    assert data["unknown_cost_runs"] == 1

    destination = Path("keep.json")
    destination.write_text("preserve")
    Path("link.json").symlink_to(destination)
    result = runner.invoke(app, ["report", "artifacts", "-o", "link.json"])
    assert result.exit_code != 0
    assert destination.read_text() == "preserve"


def test_emit_leaves_unfinalized_agent_timing_unknown_across_copies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from time import monotonic

    ctx = _make_ctx(tmp_path)
    start = monotonic()
    ctx.tool_state.agent_started_monotonic = start
    prepared = prepare_run_packet(ctx, run_succeeded=False)
    assert prepared is not None
    for filename, after_start in (("first.json", 5), ("second.json", 120)):
        monkeypatch.setattr(
            "mergecraft.evidence.run_packet.time.monotonic",
            lambda after_start=after_start: start + after_start,
        )
        assert emit_run_packet(ctx, packet=prepared, output_path=tmp_path / filename)

    first = json.loads((tmp_path / "first.json").read_text())
    second = json.loads((tmp_path / "second.json").read_text())
    assert first["run_id"] == second["run_id"]
    assert "agent" not in first["run_metrics"]["phase_elapsed_s"]
    assert first["run_metrics"] == second["run_metrics"]


def test_report_labels_and_calculates_review_pass_rate(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from mergecraft.cli.app import app

    ctx = _make_ctx(tmp_path)
    seed = tmp_path / "seed.json"
    assert _emit(ctx, run_succeeded=True, output_path=seed)
    packet = json.loads(seed.read_text())
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    for index, (verdict, tier, version) in enumerate(
        (
            ("success", "full", PACKET_SCHEMA_VERSION),
            ("success", None, "1.19.0"),
            ("failure", "full", PACKET_SCHEMA_VERSION),
            ("neutral", None, PACKET_SCHEMA_VERSION),
            (None, None, PACKET_SCHEMA_VERSION),
            ("failure", "lite", PACKET_SCHEMA_VERSION),
            ("success", "skip", PACKET_SCHEMA_VERSION),
            ("failure", "full", "2.0.0"),
        )
    ):
        stored = {
            **packet,
            "run_id": None if version == "1.19.0" else f"test-run-{index}",
            "schema_version": version,
            "decision": {**packet["decision"], "verdict": verdict} if verdict else None,
            "triage": {"tier": tier} if tier else None,
        }
        (artifacts / f"packet-{index}.json").write_text(json.dumps(stored))

    output = tmp_path / "report.json"
    result = CliRunner().invoke(app, ["report", str(artifacts), "--output", str(output)])
    assert result.exit_code == 0, result.output
    report = json.loads(output.read_text())
    assert report["acceptance_rate"] == pytest.approx(2 / 3)
    assert "review pass rate" in report["metric_definitions"]["acceptance_rate"].lower()
    assert report["passed_runs"] == 2
    assert report["failed_runs"] == 1
    assert report["neutral_runs"] == 1
    assert report["unknown_verdict_runs"] == 1
    assert report["lite_runs"] == 1
    assert report["skipped_runs"] == 1
    assert report["invalid_packets"] == 1


def test_report_counts_non_pr_and_oversized_packets(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from mergecraft.cli.app import app

    ctx = _make_ctx(tmp_path)
    assert _emit(ctx, run_succeeded=True, output_path=tmp_path / "packet-pr.json")
    assert _emit(
        ctx,
        run_succeeded=True,
        change_id="local/demo@main",
        output_path=tmp_path / "packet-offline.json",
    )
    oversized = tmp_path / "packet-large.json"
    with oversized.open("wb") as packet:
        packet.truncate(16 * 1024 * 1024 + 1)

    output = tmp_path / "summary.json"
    result = CliRunner().invoke(app, ["report", str(tmp_path), "-o", str(output)])
    assert result.exit_code == 0, result.output
    report = json.loads(output.read_text())
    assert report["runs"] == 1
    assert report["non_pr_packets"] == 1
    assert report["invalid_packets"] == 1


@pytest.mark.parametrize(
    ("limit_name", "limit_message"),
    [
        ("_MAX_TOTAL_BYTES", "MiB"),
        ("_MAX_PACKETS", "files"),
        ("_MAX_ENTRIES", "entries"),
    ],
    ids=["aggregate-bytes", "packet-count", "directory-entries"],
)
def test_report_does_not_write_output_when_input_limit_is_exceeded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit_name: str, limit_message: str
) -> None:
    from typer.testing import CliRunner

    from mergecraft.cli.app import app
    from mergecraft.cli.exits import CLI_USAGE_EXIT_CODE
    from mergecraft.evidence import report

    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    ctx = _make_ctx(tmp_path)
    first = artifacts / "packet-first.json"
    assert _emit(ctx, run_succeeded=True, output_path=first)
    second = artifacts / "packet-second.json"
    second.write_bytes(first.read_bytes())
    limit = first.stat().st_size if limit_name == "_MAX_TOTAL_BYTES" else 1
    monkeypatch.setattr(report, limit_name, limit)

    output = tmp_path / "summary.json"
    result = CliRunner().invoke(app, ["report", str(artifacts), "-o", str(output)])
    assert result.exit_code == CLI_USAGE_EXIT_CODE, result.output
    assert "exceed" in result.output
    assert limit_message in result.output
    assert not output.exists()


def test_fix_brief_keeps_current_actionable_and_deferred_findings(tmp_path: Path) -> None:
    from mergecraft.analyzers.budget import finding_to_deferred_row
    from mergecraft.analyzers.finding import Finding
    from mergecraft.mcp.tool_state import ReviewRecord, TerminalSubmission

    ctx = _make_ctx(tmp_path)
    primary_repo_state(ctx.tool_state).checkout_sha = "a" * 40
    ctx.tool_state.terminal_submission = TerminalSubmission(
        id="submission",
        verdict="request_changes",
        summary="reviewed",
        findings=[],
        payload_hash="hash",
        submitted_at="2026-11-14T00:00:00Z",
        attempt_id=1,
    )
    ctx.tool_state.review = ReviewRecord(
        id=1,
        node_id="receipt",
        reviewed_sha="a" * 40,
        verdict="request_changes",
    )
    run = ctx.tool_state.analyzer_run
    assert run is not None
    sample = Finding.model_validate(_sample_finding())
    deferred = sample.model_copy(update={"fingerprint": "b" * 24, "message": "Recall finding"})
    overflow = sample.model_copy(
        update={"fingerprint": "e" * 16, "message": "Analyzer overflow", "evidence": ["proof"]}
    )
    nit = sample.model_copy(update={"fingerprint": "c" * 24, "severity": "Trivial"})
    withdrawn = sample.model_copy(update={"fingerprint": "d" * 24})
    run.findings.extend([nit.model_dump(), withdrawn.model_dump(), overflow.model_dump()])
    run.deferred_findings.extend(
        [finding_to_deferred_row(row) for row in (deferred, withdrawn, overflow)]
    )
    ctx.tool_state.withdrawn_fingerprints.add(withdrawn.fingerprint)

    written = _emit(ctx, run_succeeded=True, completed_review=True)

    assert written is not None
    path = written.with_stem(f"{written.stem}-fix-brief")
    brief = json.loads(path.read_text(encoding="utf-8"))
    assert brief["reviewed_head_sha"] == "a" * 40
    assert brief["change_id"] == "acme/demo#42"
    rows = {row["fingerprint"]: row for row in brief["findings"]}
    assert {fp: row["status"] for fp, row in rows.items()} == {
        sample.fingerprint: "actionable",
        deferred.fingerprint: "deferred",
        overflow.fingerprint: "deferred",
    }
    assert rows[overflow.fingerprint]["evidence"] == ["proof"]
    assert all("autofix" not in row for row in brief["findings"])


def test_fix_brief_is_unavailable_without_a_reviewed_head(tmp_path: Path) -> None:
    packet_path = tmp_path / "packet.json"
    stale = packet_path.with_name("packet-fix-brief.json")
    stale.write_text("old brief", encoding="utf-8")

    written = _emit(_make_ctx(tmp_path), run_succeeded=True, output_path=packet_path)

    assert written == packet_path
    assert not stale.exists()
