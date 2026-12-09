"""``catalog-pins.yml`` files staleness, and only staleness, as a tracking issue.

``scripts/sync_catalog_pins.py --check`` exits 1 when a generated copy lags
``uv.lock`` and 2 when an input is malformed. The measuring step must report the
first as ``stale=true`` and fail the job on the second, so a broken lock or
manifest is never filed as an ordinary "lags uv.lock" issue. The step's own
shell is run here against a stand-in interpreter that exits with each code.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from typing import TYPE_CHECKING, Any, Final

import pytest

from tests.ci.workflow_support import load_workflow

if TYPE_CHECKING:
    from pathlib import Path

_WORKFLOW: Final = "catalog-pins.yml"


def _job() -> dict[str, Any]:
    job: dict[str, Any] = load_workflow(_WORKFLOW)["jobs"]["catalog-pins"]
    return job


def _measure_script() -> str:
    steps = [step for step in _job()["steps"] if step.get("id") == "measure"]
    assert len(steps) == 1, "catalog-pins.yml must have exactly one measure step"
    return str(steps[0]["run"])


def _run_measure(tmp_path: Path, exit_code: int) -> tuple[subprocess.CompletedProcess[str], str]:
    python = tmp_path / ".venv-dev" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text(f"#!/bin/sh\necho checker output\nexit {exit_code}\n", encoding="utf-8")
    python.chmod(0o755)
    output = tmp_path / "github_output"
    output.write_text("", encoding="utf-8")
    bash = shutil.which("bash")
    assert bash is not None
    completed = subprocess.run(
        [bash, "-e", "-c", _measure_script()],
        cwd=tmp_path,
        env={**os.environ, "GITHUB_OUTPUT": str(output)},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    return completed, output.read_text(encoding="utf-8")


@pytest.mark.parametrize(("exit_code", "stale"), [(0, "false"), (1, "true")])
def test_the_check_result_becomes_the_stale_output(
    tmp_path: Path, exit_code: int, stale: str
) -> None:
    completed, output = _run_measure(tmp_path, exit_code)

    assert completed.returncode == 0, completed.stderr
    assert output == f"stale={stale}\n"
    assert "checker output" in completed.stdout


def test_a_malformed_input_fails_the_job_instead_of_filing_an_issue(tmp_path: Path) -> None:
    completed, output = _run_measure(tmp_path, 2)

    assert completed.returncode == 2
    assert output == ""
    assert "::error::sync_catalog_pins.py --check failed with exit 2" in completed.stdout


def test_the_job_only_runs_on_main_with_issue_write_only() -> None:
    job = _job()

    assert job["if"] == "github.ref == 'refs/heads/main'"
    assert job["permissions"] == {"contents": "read", "issues": "write"}
