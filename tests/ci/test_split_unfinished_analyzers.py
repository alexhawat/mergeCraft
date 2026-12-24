"""The combined review of a split run names the analyzers that did not finish."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from mergecraft.evidence.run_packet import _deterministic_checks
from mergecraft.mcp.tool_state import AnalyzerRunState, AnalyzerStatusRow
from tests.ci.test_split_review import _plan, _records, _run_verdict

if TYPE_CHECKING:
    from pathlib import Path


def _checks(*unfinished: str) -> list[dict[str, Any]]:
    """The packet rows the product writes for a run with these unfinished analyzers."""
    rows = [AnalyzerStatusRow("ruff", "passed")]
    rows += [AnalyzerStatusRow(name, "tool-error", reason="stopped") for name in unfinished]
    state: Any = SimpleNamespace(analyzer_run=AnalyzerRunState(ran=True, analyzers=rows))
    return [row.model_dump(mode="json") for row in _deterministic_checks(state)]


def _body(tmp_path: Path, checks: dict[int, Any]) -> tuple[int, str]:
    records = _records(_plan())
    for number, rows in checks.items():
        records[number]["packet"]["deterministic_checks"] = rows
    code, _output, posted = _run_verdict(tmp_path, records)
    assert len(posted) == 1
    return code, posted[0]["body"]


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_the_combined_review_names_them_by_part(tmp_path: Path) -> None:
    code, body = _body(tmp_path, {1: _checks("trivy", "osv-scanner"), 2: _checks()})

    assert code == 0, "an unfinished analyzer is shown and does not block"
    assert "**Analyzers that did not finish**" in body
    assert "- Part 1: `trivy`, `osv-scanner`" in body
    assert "- Part 2: `" not in body


def test_a_run_whose_analyzers_all_finished_has_no_such_section(tmp_path: Path) -> None:
    _code, body = _body(tmp_path, {number: _checks() for number in (1, 2, 3, 4)})

    assert "did not finish" not in body


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_malformed_check_rows_do_not_stop_the_verdict(tmp_path: Path) -> None:
    odd = [{"name": "analyzers", "status": "incomplete", "command": 7}, "x", {"name": "analyzers"}]
    code, body = _body(tmp_path, {1: odd, 2: "x"})

    assert code == 0
    assert "- Part 1: not named in the evidence packet" in body
