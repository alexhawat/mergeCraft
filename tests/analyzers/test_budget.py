"""Inline noise budget (D14)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from mergecraft.config.settings import AnalyzersSettings
from mergecraft.review_taxonomy import BODY_ONLY_EFFORT, BODY_ONLY_SEVERITY, FindingSource
from tests.analyzers.support import INLINE_BUDGET

if TYPE_CHECKING:
    from mergecraft.analyzers.finding import Finding


def _finding(
    severity: str, source: FindingSource = "analyzer", path: str = "src/a.py", line: int = 1
) -> Finding:
    import mergecraft.analyzers.finding as finding_mod

    return finding_mod.make_finding(
        tool="actionlint",
        rule_id="rule",
        category="Maintainability & Code Quality",
        severity=severity,
        confidence="likely",
        message=f"finding at {path}:{line}",
        path=path,
        start_line=line,
        end_line=line,
        source=source,
    )


def test_inline_budget_matches_w0_measurement() -> None:
    import mergecraft.analyzers.budget as budget

    assert budget.default_inline_budget() == INLINE_BUDGET


def test_resolve_inline_budget_honours_an_explicit_zero() -> None:
    """``inlineBudget: 0`` is a configured value, not "unset" (D14 / #899).

    A falsey ``0 or default`` resolution silently restores 8, so the prompt, the
    pre-pass key and the tool request describe different placement contracts.
    The resolver is ``None``-aware: only a genuinely unset budget falls back.
    """
    import mergecraft.analyzers.budget as budget

    assert budget.resolve_inline_budget(AnalyzersSettings(inlineBudget=0)) == 0
    assert budget.resolve_inline_budget(AnalyzersSettings()) == budget.default_inline_budget()
    # ``inline_budget`` is typed ``int`` (default 8), so ``None`` is only
    # reachable outside validation — the documented fallback still covers it.
    unset = AnalyzersSettings.model_construct(inline_budget=None)
    assert budget.resolve_inline_budget(unset) == budget.default_inline_budget()

    # The bug this pins: the falsey form replaces the explicit 0 with the default.
    zero = AnalyzersSettings(inlineBudget=0).inline_budget
    assert (zero or budget.default_inline_budget()) == budget.default_inline_budget()
    assert budget.resolve_inline_budget(AnalyzersSettings(inlineBudget=0)) != (
        zero or budget.default_inline_budget()
    )


def test_zero_budget_places_every_finding_in_overflow() -> None:
    """``inlineBudget: 0`` is a supported zero-slot cap — nothing renders inline.

    Every candidate overflows to its lane: analyzer findings to the mechanical
    section, agent findings to deferred, and the batch-resolved short-id map
    covers only the overflow rows. (``test_mechanical_section_includes_short_ids``
    pins the overflow short id; this pins the zero-slot placement itself.)
    """
    import mergecraft.analyzers.budget as budget

    analyzer_findings = [_finding("Major", path=f"src/a{i}.py", line=i) for i in range(1, 4)]
    agent_findings = [
        {"severity": "Major", "path": f"src/g{i}.py", "line": i, "body": f"agent {i}"}
        for i in range(1, 4)
    ]
    placement = budget.place_findings(
        analyzer_findings, inline_budget=0, agent_findings=agent_findings
    )
    assert placement.inline == []
    assert {f.fingerprint for f in placement.mechanical} == {
        f.fingerprint for f in analyzer_findings
    }
    assert len(placement.deferred) == len(agent_findings)
    overflow = {f.fingerprint for f in (*placement.mechanical, *placement.deferred)}
    assert set(placement.short_ids) <= overflow


def test_overflow_lands_in_mechanical_section() -> None:
    import mergecraft.analyzers.budget as budget

    findings = [_finding("Major", path=f"src/f{i}.py", line=i) for i in range(1, INLINE_BUDGET + 4)]
    placement = budget.place_findings(findings, inline_budget=INLINE_BUDGET)
    assert len(placement.inline) <= INLINE_BUDGET
    assert placement.mechanical_section is not None
    assert "### 🔧 Mechanical findings" in placement.mechanical_section


def test_mechanical_section_includes_short_ids() -> None:
    """Production markdown surfaces batch-resolved short ids for overflow findings."""
    import mergecraft.analyzers.budget as budget
    import mergecraft.analyzers.finding as finding_mod

    findings = [_finding("Major", path=f"src/f{i}.py", line=i) for i in range(1, INLINE_BUDGET + 2)]
    placement = budget.place_findings(findings, inline_budget=0)
    assert placement.mechanical_section is not None
    overflow = findings[0]
    short_id = finding_mod.finding_short_id(overflow.fingerprint)
    assert short_id in placement.mechanical_section


def test_sync_deferred_section_includes_short_ids() -> None:
    """Live markdown regen keeps batch-resolved short ids on deferred overflow rows."""
    import mergecraft.analyzers.budget as budget
    import mergecraft.analyzers.finding as finding_mod
    from mergecraft.mcp.tool_state import AnalyzerRunState

    finding = _finding("Major", path="src/deferred.py", line=9)
    run_state = AnalyzerRunState(
        ran=True,
        findings=[{"fingerprint": finding.fingerprint}],
        deferred_findings=[budget.finding_to_deferred_row(finding)],
    )
    budget.sync_deferred_section(run_state)
    assert run_state.deferred_section is not None
    short_id = finding_mod.finding_short_id(finding.fingerprint)
    assert short_id in run_state.deferred_section


def test_cross_lane_short_ids_disambiguate_collisions() -> None:
    """Inline and mechanical lanes share one batch-resolved ``MC-…`` mapping."""
    import mergecraft.analyzers.budget as budget
    import mergecraft.analyzers.finding as finding_mod
    from mergecraft.review.finding_lookup import fingerprint_for_short_id
    from tests.analyzers.support_short_id import collision_fingerprints

    fp1, fp2 = collision_fingerprints()
    inline_finding = finding_mod.make_finding(
        tool="actionlint",
        rule_id="inline",
        category="Maintainability & Code Quality",
        severity="Major",
        confidence="likely",
        message="inline collision",
        path="src/inline.py",
        start_line=1,
        end_line=1,
        source="analyzer",
        fingerprint=fp1,
    )
    mechanical_finding = finding_mod.make_finding(
        tool="actionlint",
        rule_id="overflow",
        category="Maintainability & Code Quality",
        severity="Major",
        confidence="likely",
        message="mechanical collision",
        path="src/mechanical.py",
        start_line=2,
        end_line=2,
        source="analyzer",
        fingerprint=fp2,
    )
    placement = budget.place_findings(
        [inline_finding, mechanical_finding],
        inline_budget=1,
    )
    expected_short_ids = finding_mod.resolve_finding_short_ids([fp1, fp2])
    assert placement.short_ids == expected_short_ids
    assert placement.short_ids[fp1] != placement.short_ids[fp2]
    assert placement.mechanical_section is not None
    assert f"**{placement.short_ids[fp2]}**" in placement.mechanical_section
    displayed = placement.short_ids[fp2]
    assert fingerprint_for_short_id(displayed, (fp1, fp2)) == fp2


def test_trivial_severity_never_inline() -> None:
    import mergecraft.analyzers.budget as budget

    trivial = _finding(BODY_ONLY_SEVERITY)
    placement = budget.place_findings([trivial], inline_budget=INLINE_BUDGET)
    assert trivial not in placement.inline
    assert BODY_ONLY_SEVERITY not in {f.severity for f in placement.inline}


def test_low_value_effort_never_inline() -> None:
    import mergecraft.analyzers.budget as budget

    placement = budget.place_findings(
        [],
        inline_budget=INLINE_BUDGET,
        agent_findings=[{"severity": "Minor", "effort": BODY_ONLY_EFFORT, "path": "src/x.py"}],
    )
    assert not any(row.get("effort") == BODY_ONLY_EFFORT for row in placement.inline)


def test_overflow_agent_findings_get_distinct_fingerprints() -> None:
    """Overflowed agent findings must stay individually identifiable (C5)."""
    import mergecraft.analyzers.budget as budget
    import mergecraft.review_taxonomy as taxonomy

    agent_findings = [
        {
            "severity": "Major",
            "path": f"src/agent{i:02d}.py",
            "line": i,
            "body": f"agent finding number {i}",
        }
        for i in range(1, INLINE_BUDGET + 4)
    ]
    placement = budget.place_findings(
        [], inline_budget=INLINE_BUDGET, agent_findings=agent_findings
    )
    overflow = [f for f in placement.deferred if f.source == "agent"]
    assert len(overflow) == 3
    fingerprints = [f.fingerprint for f in overflow]
    assert len(set(fingerprints)) == len(fingerprints)
    assert "agent-inline" not in fingerprints
    by_path = {str(row["path"]): str(row["body"]) for row in agent_findings}
    assert overflow
    for finding in overflow:
        assert finding.fingerprint == taxonomy.finding_fingerprint(
            path=finding.path, body=by_path[finding.path]
        )


def test_overflow_agent_finding_keeps_supplied_fingerprint() -> None:
    import mergecraft.analyzers.budget as budget

    agent_findings: list[dict[str, object]] = [
        {"severity": "Major", "path": f"src/a{i:02d}.py", "line": i, "body": f"filler {i}"}
        for i in range(1, INLINE_BUDGET + 1)
    ]
    agent_findings.append(
        {
            "severity": "Major",
            "path": "src/zz-last.py",
            "line": 3,
            "body": "already stamped",
            "fingerprint": "deadbeefcafe",
        }
    )
    placement = budget.place_findings(
        [], inline_budget=INLINE_BUDGET, agent_findings=agent_findings
    )
    overflow = [f for f in placement.deferred if f.source == "agent"]
    assert [f.fingerprint for f in overflow] == ["deadbeefcafe"]


def test_agent_findings_win_ties_over_analyzer() -> None:
    import mergecraft.analyzers.budget as budget

    agent = _finding("Major", source="agent", path="src/tie.py", line=10)
    analyzer = _finding("Major", source="analyzer", path="src/tie.py", line=10)
    at_cap = [_finding("Major", path=f"src/other{i}.py", line=i) for i in range(1, INLINE_BUDGET)]
    placement = budget.place_findings([*at_cap, agent, analyzer], inline_budget=INLINE_BUDGET)
    inline_sources = {f.source for f in placement.inline if f.path == "src/tie.py"}
    assert "agent" in inline_sources
    assert "analyzer" not in inline_sources
    assert analyzer in placement.mechanical
