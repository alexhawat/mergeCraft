"""The release workflow asks for the published detection result.

A prerelease (a PEP 440 ``a``, ``b``, ``rc`` or ``dev`` version) that lacks a
passing result is published with a warning annotation; any other version is
refused. The decision is made by ``scripts/release_detection_gate.py`` from the
version the release prepares, not by ``continue-on-error`` on the step.
"""

from __future__ import annotations

import re
import subprocess
import sys
from typing import Any, Final

import pytest

from tests.ci.workflow_support import REPO_ROOT, job, load_workflow, read_text

_SCRIPT: Final = REPO_ROOT / "scripts" / "release_detection_gate.py"
_FAIL: Final = (sys.executable, "-c", "raise SystemExit(30)")
_PASS: Final = (sys.executable, "-c", "raise SystemExit(0)")
_PUBLISHED_DIRS: Final = re.compile(r"`(evals/(?:results/)?campaigns/[^`]+)`")


def _gate(version: str, command: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(_SCRIPT), "--version", version, "--", *command],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


@pytest.mark.xfail(reason="green after W5", strict=True)
@pytest.mark.parametrize(
    "version", ["0.1.0a9", "0.1.0rc1", "0.1.0.dev3", "v1.0.0b2", "0.1.0a9.dev0"]
)
def test_a_prerelease_without_a_result_warns(version: str) -> None:
    result = _gate(version, _FAIL)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "::warning title=Published detection result::" in result.stdout
    assert "::error" not in result.stdout


@pytest.mark.xfail(reason="green after W5", strict=True)
@pytest.mark.parametrize("version", ["0.1.0", "1.2.3.post1", "v2.0.0"])
def test_a_final_release_without_a_result_is_refused(version: str) -> None:
    result = _gate(version, _FAIL)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "::error title=Published detection result::" in result.stdout


@pytest.mark.xfail(reason="green after W5", strict=True)
@pytest.mark.parametrize("version", ["", "auto", "1.0.0-banana", "latest"])
def test_an_unreadable_version_is_treated_as_a_final_release(version: str) -> None:
    result = _gate(version, _FAIL)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "::error title=Published detection result::" in result.stdout


@pytest.mark.xfail(reason="green after W5", strict=True)
@pytest.mark.parametrize("version", ["0.1.0a9", "0.1.0"])
def test_a_passing_result_passes_without_annotation(version: str) -> None:
    result = _gate(version, _PASS)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "::warning" not in result.stdout
    assert "::error" not in result.stdout


@pytest.mark.xfail(reason="green after W5", strict=True)
def test_a_command_that_cannot_start_is_a_failed_check() -> None:
    result = _gate("0.1.0", ("/nonexistent/mergecraft-gate",))
    assert result.returncode == 1, result.stdout + result.stderr
    assert "::error title=Published detection result::" in result.stdout


def _published_step() -> dict[str, Any]:
    steps = job(load_workflow("release.yml"), "eval-gate")["steps"]
    found = [
        step
        for step in steps
        if isinstance(step, dict) and "--require-published-detection" in str(step.get("run", ""))
    ]
    assert len(found) == 1, "release.yml's eval-gate job does not ask for a published result"
    return found[0]


@pytest.mark.xfail(reason="green after W5", strict=True)
def test_release_workflow_requires_the_published_result_through_the_script() -> None:
    step = _published_step()
    run = str(step["run"])
    assert "scripts/release_detection_gate.py" in run
    assert '--version "$RELEASE_VERSION"' in run
    assert (step.get("env") or {}).get("RELEASE_VERSION") == "${{ needs.prepare.outputs.version }}"
    assert "continue-on-error" not in step, "the script decides, not continue-on-error"
    publish = job(load_workflow("release.yml"), "publish")
    assert "eval-gate" in publish["needs"]


@pytest.mark.xfail(reason="green after W5", strict=True)
def test_release_workflow_checks_the_path_the_release_criteria_name() -> None:
    env = _published_step().get("env") or {}
    named = set(_PUBLISHED_DIRS.findall(read_text("evals/release-criteria.md")))
    assert env.get("PUBLISHED_DETECTION") in named, (env, named)
    assert env.get("PUBLISHED_DETECTION_INPUTS") in named, (env, named)


def test_release_workflow_keeps_the_regression_gate() -> None:
    runs = "\n".join(
        str(step.get("run", ""))
        for step in job(load_workflow("release.yml"), "eval-gate")["steps"]
        if isinstance(step, dict)
    )
    assert "--baseline evals/results/latest.json" in runs
    assert "--require-halves" in runs
