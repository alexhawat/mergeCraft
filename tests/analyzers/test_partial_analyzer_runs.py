"""An analyzer that reports findings and then fails keeps them and is incomplete."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from mergecraft.analyzers import adapters, pipeline
from mergecraft.analyzers.adapters import AdapterRunResult, run_adapter
from mergecraft.analyzers.registry import get_manifest
from tests.analyzers.test_tool_error_status import _outcome, _plan, _stub_adapter_chain

if TYPE_CHECKING:
    from pathlib import Path

_RUFF = json.dumps(
    [
        {
            "filename": "src/app.py",
            "message": "unused import",
            "code": "F401",
            "location": {"row": 1, "column": 1},
            "end_location": {"row": 1, "column": 2},
        }
    ]
)
_OXLINT = json.dumps(
    {
        "diagnostics": [
            {
                "message": "unused",
                "code": "eslint(no-unused-vars)",
                "severity": "warning",
                "filename": "src/app.js",
                "labels": [{"span": {"line": 1, "column": 1, "offset": 0, "length": 1}}],
            }
        ]
    }
)
_STYLELINT = json.dumps(
    [
        {
            "source": "src/app.css",
            "warnings": [
                {
                    "line": 1,
                    "column": 1,
                    "rule": "color-no-invalid-hex",
                    "severity": "error",
                    "text": "bad",
                }
            ],
        }
    ]
)
_VULTURE = "src/app.py:1: unused import 'os' (90% confidence)"
_CASES = {
    "ruff": ("src/app.py", _RUFF),
    "oxlint": ("src/app.js", _OXLINT),
    "stylelint": ("src/app.css", _STYLELINT),
    "vulture": ("src/app.py", _VULTURE),
}


def _run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool_id: str, exit_code: int
) -> AdapterRunResult:
    changed, stdout = _CASES[tool_id]
    (tmp_path / "src").mkdir()
    (tmp_path / changed).write_text("x\n", encoding="utf-8")
    plan = _plan(tool_id, tmp_path)
    _stub_adapter_chain(
        monkeypatch, plan=plan, outcome=_outcome(plan, returncode=exit_code, stdout=stdout)
    )
    monkeypatch.setattr(adapters, "_run_ruff_format_check", lambda *_a, **_k: [])
    return run_adapter(tool_id=tool_id, repo_root=tmp_path, changed_files=[changed], tier="trusted")


@pytest.mark.parametrize(
    ("tool_id", "exit_code"),
    [("ruff", 2), ("oxlint", 2), ("stylelint", 1), ("vulture", 1), ("ruff", -9), ("ruff", 139)],
)
@pytest.mark.xfail(reason="green after W3", strict=True)
def test_a_failed_run_keeps_its_findings_and_is_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool_id: str, exit_code: int
) -> None:
    result = _run(tmp_path, monkeypatch, tool_id, exit_code)

    assert len(result.findings) == 1
    assert result.skipped is False
    assert result.could_not_run is True
    assert f"exited {exit_code}" in (getattr(result, "incomplete_reason", None) or "")


@pytest.mark.parametrize(
    ("tool_id", "exit_code"),
    [("ruff", 0), ("ruff", 1), ("oxlint", 1), ("stylelint", 2), ("vulture", 3)],
)
def test_the_exit_code_that_means_findings_is_a_finished_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool_id: str, exit_code: int
) -> None:
    result = _run(tmp_path, monkeypatch, tool_id, exit_code)

    assert len(result.findings) == 1
    assert (result.skipped, result.could_not_run) == (False, False)


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_the_pipeline_records_why_a_run_with_findings_did_not_finish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    partial = _run(tmp_path, monkeypatch, "ruff", 2)
    monkeypatch.setattr(adapters, "run_adapter", lambda **_kwargs: partial)
    monkeypatch.setattr(pipeline, "detect_enabled", lambda **_k: [get_manifest("ruff")])
    state = pipeline.run_analyzer_pipeline(
        repo_root=tmp_path, changed_files=["src/app.py"], tier="trusted"
    )

    row = next(row for row in state.analyzers if row.id == "ruff")
    assert (row.status, row.could_not_run) == ("failed", True)
    assert "exited 2" in (row.reason or "")
    assert "exited 2" in (state.pre_merge_summary or "")
    assert str(pipeline.catalog_scan_status(state)) == "findings"
