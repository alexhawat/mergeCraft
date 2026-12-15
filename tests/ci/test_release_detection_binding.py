"""The release gate binds prereleases once published campaign inputs exist.

``scripts/release_detection_gate.py --published-inputs <dir>`` makes a gate
refusal fail every release version while the directory is present. When the
directory is absent a prerelease still warns and continues, and a crashed check
still fails every version. The release workflow passes the sealed published
inputs directory to the script.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Final

import pytest

from tests.ci.workflow_support import REPO_ROOT, job, load_workflow

_SCRIPT: Final = REPO_ROOT / "scripts" / "release_detection_gate.py"
_REFUSE: Final = (sys.executable, "-c", "raise SystemExit(30)")
_PASS: Final = (sys.executable, "-c", "raise SystemExit(0)")
_CRASH: Final = (sys.executable, "-c", "raise SystemExit(2)")
_ERROR: Final = "::error title=Published detection result::"
_WARNING: Final = "::warning title=Published detection result::"


def _gate(
    version: str,
    command: tuple[str, ...],
    *,
    published_inputs: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    args = [sys.executable, str(_SCRIPT), "--version", version]
    if published_inputs is not None:
        args.extend(["--published-inputs", str(published_inputs)])
    args.append("--")
    args.extend(command)
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_present_inputs_make_a_prerelease_refusal_an_error(tmp_path: Path) -> None:
    inputs = tmp_path / "evals" / "campaigns" / "published"
    inputs.mkdir(parents=True)
    result = _gate("0.1.0a10", _REFUSE, published_inputs=inputs)
    assert result.returncode == 1, result.stdout + result.stderr
    assert _ERROR in result.stdout
    assert _WARNING not in result.stdout


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_present_inputs_still_refuse_a_final_release(tmp_path: Path) -> None:
    inputs = tmp_path / "published"
    inputs.mkdir()
    result = _gate("0.1.0", _REFUSE, published_inputs=inputs)
    assert result.returncode == 1, result.stdout + result.stderr
    assert _ERROR in result.stdout
    assert _WARNING not in result.stdout


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_absent_inputs_keep_the_prerelease_warning(tmp_path: Path) -> None:
    result = _gate("0.1.0a10", _REFUSE, published_inputs=tmp_path / "absent")
    assert result.returncode == 0, result.stdout + result.stderr
    assert _WARNING in result.stdout
    assert _ERROR not in result.stdout


@pytest.mark.xfail(reason="green after W4", strict=True)
@pytest.mark.parametrize("inputs_present", [True, False])
@pytest.mark.parametrize("version", ["0.1.0a10", "0.1.0"])
def test_a_crashed_check_fails_every_version_and_input_state(
    tmp_path: Path, inputs_present: bool, version: str
) -> None:
    inputs = tmp_path / "published"
    if inputs_present:
        inputs.mkdir()
    result = _gate(version, _CRASH, published_inputs=inputs)
    assert result.returncode == 1, result.stdout + result.stderr
    assert _ERROR in result.stdout
    assert _WARNING not in result.stdout


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_a_passing_check_still_passes_with_inputs_present(tmp_path: Path) -> None:
    inputs = tmp_path / "published"
    inputs.mkdir()
    result = _gate("0.1.0a10", _PASS, published_inputs=inputs)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _WARNING not in result.stdout
    assert _ERROR not in result.stdout


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_release_workflow_passes_the_published_inputs_directory() -> None:
    steps = job(load_workflow("release.yml"), "eval-gate")["steps"]
    found = [
        step
        for step in steps
        if isinstance(step, dict)
        and "scripts/release_detection_gate.py" in str(step.get("run", ""))
    ]
    assert len(found) == 1
    step = found[0]
    run = str(step["run"])
    assert "--published-inputs" in run
    env = step.get("env") or {}
    assert env.get("PUBLISHED_DETECTION_INPUTS") == "evals/campaigns/published"
