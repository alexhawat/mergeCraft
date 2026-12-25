"""Bandit and the workflow lint report before promotion.

``ci-test.yml`` runs them on a pull request into ``test``. They add no required
context: ``Verify (test tier)`` stays the only one.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any, Final

import pytest

from tests.ci.workflow_support import WORKFLOWS, load_workflow

_TIER: Final = "ci-test.yml"
_CODE: Final = "needs.changes.outputs.code == 'true'"
_BASH: Final = ("bash", "--noprofile", "--norc", "-eo", "pipefail", "-c")


def _steps(job_id: str) -> list[dict[str, Any]]:
    steps = (load_workflow(_TIER).get("jobs") or {}).get(job_id, {}).get("steps") or []
    return [step for step in steps if isinstance(step, dict)]


def _step_running(job_id: str, command: str) -> dict[str, Any]:
    return next((step for step in _steps(job_id) if step.get("run") == command), {})


@pytest.mark.parametrize("command", ["make security-bandit", "make workflow-lint"])
def test_the_static_job_blocks_on_the_security_and_workflow_lint(command: str) -> None:
    step = _step_running("static", command)
    assert step.get("if") == _CODE, f"{command!r} must run for every code change"
    assert "continue-on-error" not in step


def test_the_workflow_lint_download_is_bounded() -> None:
    assert _step_running("static", "make workflow-lint").get("timeout-minutes") == 5


def test_the_tier_produces_one_required_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.ci.workflow_support import REPO_ROOT

    monkeypatch.syspath_prepend(str(REPO_ROOT / "scripts"))
    drift = importlib.import_module("check_ruleset_drift")
    (tmp_path / _TIER).write_bytes((WORKFLOWS / _TIER).read_bytes())
    produced, patterns = drift.produced_check_names(tmp_path)
    expected = json.loads(drift.DEFAULT_EXPECTED.read_bytes())
    missing = drift.unproduced_contexts(expected, tmp_path)
    assert patterns == []
    assert "Verify (test tier)" in produced
    # Of the contexts ``protect-test`` requires, only the review comes from elsewhere.
    assert [line for line in missing if line.startswith("protect-test:")] == [
        "protect-test: required check 'mergecraft review' is produced by no workflow job"
    ]
