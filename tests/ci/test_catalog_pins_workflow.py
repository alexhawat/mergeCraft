"""``catalog-pins.yml`` files staleness, and only staleness, as a tracking issue.

``scripts/sync_catalog_pins.py --check`` exits 1 when a generated copy lags
``uv.lock`` and 2 when an input is malformed. The measuring step must report the
first as ``stale=true`` and fail the job on the second, so a broken lock or
manifest is never filed as an ordinary "lags uv.lock" issue. The step's own
shell is run here against a stand-in interpreter that exits with each code.

The issue steps keep one tracking issue: they create it only when none is
open, refresh it in place while stale, close it once fresh, and fail without
touching any issue when the search itself fails. Their shell runs against a
stand-in ``gh`` that records each call.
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


# --- tracking issue: one issue, refreshed in place, closed when fresh --------

_GH_STUB: Final = """#!/bin/sh
printf '%s\\n' "$*" >> "$GH_CALLS"
if [ "$1 $2" = "issue list" ]; then
  if [ -n "$GH_LIST_FAILS" ]; then
    echo "gh: search unavailable" >&2
    exit 1
  fi
  printf '%s' "$GH_EXISTING"
fi
exit 0
"""


def _issue_step(stale: bool) -> dict[str, Any]:
    wanted = f"steps.measure.outputs.stale == '{'true' if stale else 'false'}'"
    steps = [step for step in _job()["steps"] if step.get("if") == wanted]
    assert len(steps) == 1, f"catalog-pins.yml must have exactly one step guarded by {wanted}"
    return steps[0]


def _run_issue_step(
    tmp_path: Path, *, stale: bool, existing: str, list_fails: bool = False
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Run the step the measure output selects, against a stand-in ``gh`` on PATH."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(_GH_STUB, encoding="utf-8")
    gh.chmod(0o755)
    calls = tmp_path / "gh-calls"
    calls.write_text("", encoding="utf-8")
    (tmp_path / "catalog-pins.log").write_text("stale typos.yaml\n", encoding="utf-8")
    step = _issue_step(stale)
    bash = shutil.which("bash")
    assert bash is not None
    env = {
        **os.environ,
        **{key: "stand-in" for key in step.get("env", {})},
        **load_workflow(_WORKFLOW)["env"],
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "GH_CALLS": str(calls),
        "GH_EXISTING": existing,
        "GH_LIST_FAILS": "1" if list_fails else "",
    }
    completed = subprocess.run(
        [bash, "-e", "-c", str(step["run"])],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    return completed, calls.read_text(encoding="utf-8").splitlines()


def _verbs(calls: list[str]) -> list[str]:
    return [" ".join(call.split()[:2]) for call in calls]


def test_stale_with_no_open_issue_creates_exactly_one(tmp_path: Path) -> None:
    completed, calls = _run_issue_step(tmp_path, stale=True, existing="")

    assert completed.returncode == 0, completed.stderr
    assert _verbs(calls) == ["issue list", "issue create"]
    title = load_workflow(_WORKFLOW)["env"]["ISSUE_TITLE"]
    assert f"--title {title} --body-file issue-body.md" in calls[1]
    assert "stale typos.yaml" in (tmp_path / "issue-body.md").read_text(encoding="utf-8")


def test_stale_with_an_open_issue_refreshes_it_and_creates_none(tmp_path: Path) -> None:
    completed, calls = _run_issue_step(tmp_path, stale=True, existing="41")

    assert completed.returncode == 0, completed.stderr
    assert _verbs(calls) == ["issue list", "issue edit"]
    assert calls[1] == "issue edit 41 --body-file issue-body.md"


def test_fresh_with_an_open_issue_closes_it(tmp_path: Path) -> None:
    completed, calls = _run_issue_step(tmp_path, stale=False, existing="41")

    assert completed.returncode == 0, completed.stderr
    assert _verbs(calls) == ["issue list", "issue close"]
    assert calls[1].startswith("issue close 41 --comment ")


def test_fresh_with_no_open_issue_does_nothing(tmp_path: Path) -> None:
    completed, calls = _run_issue_step(tmp_path, stale=False, existing="")

    assert completed.returncode == 0, completed.stderr
    assert _verbs(calls) == ["issue list"]


@pytest.mark.parametrize("stale", [True, False], ids=["stale", "fresh"])
def test_a_failed_issue_search_fails_the_job_and_touches_no_issue(
    tmp_path: Path, stale: bool
) -> None:
    completed, calls = _run_issue_step(tmp_path, stale=stale, existing="", list_fails=True)

    assert completed.returncode != 0
    assert "gh: search unavailable" in completed.stderr
    assert _verbs(calls) == ["issue list"]
