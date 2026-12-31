"""A dependency scan stopped at its time limit is a tool error on either side."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from mergecraft.analyzers import supply_chain
from mergecraft.analyzers.resolve import AnalyzerPlan
from mergecraft.analyzers.run import AnalyzerOutcome
from tests.analyzers.test_supply_chain_base_delta import _advisory

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.analyzers.adapters import AdapterRunResult


class _Sandbox:
    can_run = True
    skip_reason = None
    context = None


def _scan(
    monkeypatch: pytest.MonkeyPatch, repo: Path, tool_id: str, clean_runs: int
) -> AdapterRunResult:
    """Scan two sides where the run after *clean_runs* clean ones times out."""
    plan = AnalyzerPlan(manifest_id=tool_id, mode="managed", argv=(tool_id,))
    clean = AnalyzerOutcome(
        name=tool_id, command=tool_id, status="passed", output='{"results": []}', exit_code=0
    )
    stopped = AnalyzerOutcome(
        name=tool_id, command=tool_id, status="timed_out", output="timed out after 1s"
    )
    pending = iter([*[clean] * clean_runs, stopped])
    for name in ("Dockerfile", "package-lock.json", "base.package-lock.json"):
        (repo / name).write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(supply_chain, "plan_sandbox", lambda **_k: _Sandbox())
    monkeypatch.setattr(supply_chain, "_provision_plan", lambda *_a, **_k: (plan, None))
    monkeypatch.setattr(supply_chain, "finalize_plan", lambda p, **_k: p)
    monkeypatch.setattr(supply_chain, "run_plan", lambda _plan, **_k: next(pending))
    return supply_chain.run_differential_scan(
        tool_id=tool_id,
        repo_root=repo,
        head_files=["package-lock.json", "Dockerfile"],
        base_files=["base.package-lock.json", "Dockerfile"],
    )


@pytest.mark.parametrize(
    ("tool_id", "clean_runs"),
    [("osv-scanner", 0), ("osv-scanner", 1), ("trivy", 0), ("trivy", 1), ("trivy", 2)],
)
def test_a_timeout_on_any_run_is_a_tool_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool_id: str, clean_runs: int
) -> None:
    result = _scan(monkeypatch, tmp_path, tool_id, clean_runs)

    assert result.tool_error is True
    assert result.skipped is True
    assert "timed out after 1s" in (result.skip_reason or "")


@pytest.mark.parametrize(("clean_runs", "kept"), [(1, 1), (2, 2)], ids=["head", "base"])
def test_a_timeout_keeps_the_head_findings_already_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_runs: int, kept: int
) -> None:
    finding = _advisory("package-lock.json", introduced_by_pr="true")
    monkeypatch.setattr(supply_chain, "parse_output", lambda *_a, **_k: [finding])
    monkeypatch.setattr(supply_chain, "_enrich_trivy_findings", lambda found, **_k: found)

    result = _scan(monkeypatch, tmp_path, "trivy", clean_runs)

    assert result.tool_error is True
    assert [item.introduced_by_pr for item in result.findings] == ["unknown"] * kept
