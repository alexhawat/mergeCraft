"""Every artifact download in a workflow has a time limit, and automatic ones one retry.

A download that stalls must not hold a runner until the job's own limit.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any, Final

import pytest

from tests.ci.workflow_support import WORKFLOWS, job, load_workflow

_ACTION: Final = "actions/download-artifact@"
_ARTIFACT_MINUTES: Final = 5
_IMAGE_MINUTES: Final = 15
# The slim image tarball, by name or through the called workflows' inputs.
_IMAGE_NAMES: Final = ("slim-image", "inputs.image-artifact", "inputs.slim-artifact")
# An operator starts this job by hand to carry an earlier run's parts forward and
# can start it again, so its download gets the time limit but no second attempt.
_STARTED_BY_HAND: Final = "mergecraft.yml:split-plan"
_BASH: Final = ("bash", "--noprofile", "--norc", "-eo", "pipefail", "-c")


def _step_lists() -> dict[str, list[dict[str, Any]]]:
    return {
        f"{path.name}:{job_id}": list(spec.get("steps") or [])
        for path in sorted(WORKFLOWS.glob("*.yml"))
        for job_id, spec in (load_workflow(path.name).get("jobs") or {}).items()
    }


def _limit(step: dict[str, Any]) -> int:
    wanted = str((step.get("with") or {}).get("name", "")) + str(step.get("run", ""))
    return _IMAGE_MINUTES if any(name in wanted for name in _IMAGE_NAMES) else _ARTIFACT_MINUTES


def _is_retry_of(first: dict[str, Any], second: dict[str, Any]) -> bool:
    return (
        bool(first.get("id"))
        and first.get("continue-on-error") is True
        and second.get("if") == f"steps.{first['id']}.outcome == 'failure'"
        and second.get("uses") == first.get("uses")
        and second.get("with") == first.get("with")
    )


def test_every_artifact_download_has_a_time_limit() -> None:
    downloads = {
        f"{where}:{index}": (step.get("timeout-minutes"), _limit(step))
        for where, steps in _step_lists().items()
        for index, step in enumerate(steps)
        if str(step.get("uses", "")).startswith(_ACTION)
    }
    assert len(downloads) >= 10
    assert {where: pair for where, pair in downloads.items() if pair[0] != pair[1]} == {}


def test_every_artifact_download_is_retried_once() -> None:
    downloads = {
        where: [step for step in steps if str(step.get("uses", "")).startswith(_ACTION)]
        for where, steps in _step_lists().items()
        if where != _STARTED_BY_HAND
    }
    not_paired = {
        where: len(found)
        for where, found in downloads.items()
        if len(found) % 2
        or not all(_is_retry_of(*pair) for pair in zip(found[::2], found[1::2], strict=True))
    }
    assert not_paired == {}


def test_a_retry_follows_its_first_attempt_directly() -> None:
    apart = [
        f"{where}:{index}"
        for where, steps in _step_lists().items()
        for index, step in enumerate(steps)
        if str(step.get("uses", "")).startswith(_ACTION)
        and "outcome == 'failure'" in str(step.get("if", ""))
        and not _is_retry_of(steps[index - 1], step)
    ]
    assert apart == []


def test_every_cli_run_download_has_a_time_limit() -> None:
    limits = {
        f"{where}:{step.get('name')}": (step.get("timeout-minutes"), _limit(step))
        for where, steps in _step_lists().items()
        for step in steps
        if "gh run download" in str(step.get("run", ""))
    }
    assert len(limits) == 3
    assert {where: pair for where, pair in limits.items() if pair[0] != pair[1]} == {}


# A ``gh`` that fails the first ``FAIL`` calls and then delivers the named file.
_GH: Final = """#!/bin/bash
echo call >> "$CALLS"
if [ "$(wc -l < "$CALLS")" -le "$FAIL" ]; then exit 1; fi
while [ "$1" != -D ]; do shift; done
mkdir -p "$2"
[ -e "$2/$DELIVER" ] && { echo "$2/$DELIVER exists" >&2; exit 1; }
cp "$PAYLOAD" "$2/$DELIVER"
"""
# ``timeout`` records its limit and runs the command.
_TIMEOUT: Final = '#!/bin/bash\necho "$1" >> "$LIMITS"\nshift\nexec "$@"\n'


def _run_download(
    tmp_path: Path, job_id: str, name: str, deliver: str, fail: int
) -> tuple[int, Path]:
    steps = job(load_workflow("ci.yml"), job_id)["steps"]
    script = next(str(step["run"]) for step in steps if step.get("name") == name)
    binaries = tmp_path / "bin"
    binaries.mkdir()
    for command, body in (("gh", _GH), ("timeout", _TIMEOUT), ("sleep", "#!/bin/bash\n")):
        (binaries / command).write_text(body, encoding="utf-8")
        (binaries / command).chmod(0o755)
    payload = tmp_path / "payload"
    subprocess.run(["tar", "-cf", str(payload), "-C", str(tmp_path), "bin"], check=True)
    for record in ("calls", "limits", "output"):
        (tmp_path / record).touch()
    work = tmp_path / "work"
    work.mkdir()
    done = subprocess.run(
        [*_BASH, script],
        cwd=work,
        env={
            "PATH": f"{binaries}:{os.environ['PATH']}",
            "RUNNER_TEMP": str(tmp_path / "temp"),
            "GITHUB_OUTPUT": str(tmp_path / "output"),
            "SOURCE": "1",
            "SOURCE_RUN_ID": "1",
            "CALLS": str(tmp_path / "calls"),
            "LIMITS": str(tmp_path / "limits"),
            "PAYLOAD": str(payload),
            "DELIVER": deliver,
            "FAIL": str(fail),
        },
        check=False,
        capture_output=True,
    )
    return done.returncode, tmp_path


def _records(tmp_path: Path, name: str) -> list[str]:
    return (tmp_path / name).read_text(encoding="utf-8").split()


@pytest.mark.parametrize(
    ("job_id", "name", "deliver", "minutes"),
    [
        (
            "coverage-gate",
            "Reuse the promotion coverage artifact",
            "coverage.json",
            _ARTIFACT_MINUTES,
        ),
        (
            "slim-image",
            "Recover promotion image for downstream jobs",
            "mergecraft-slim.tar",
            _IMAGE_MINUTES,
        ),
    ],
)
def test_a_failed_run_download_is_tried_a_second_time(
    tmp_path: Path, job_id: str, name: str, deliver: str, minutes: int
) -> None:
    code, records = _run_download(tmp_path, job_id, name, deliver, fail=1)
    assert _records(records, "calls") == ["call", "call"]
    assert code == 0
    limits = _records(records, "limits")
    assert len(limits) == 2
    # Both attempts fit in the step's own limit.
    assert sum(int(limit.removesuffix("s")) for limit in limits) < minutes * 60


def test_a_coverage_artifact_that_cannot_be_fetched_fails_the_gate(tmp_path: Path) -> None:
    name = "Reuse the promotion coverage artifact"
    code, records = _run_download(tmp_path, "coverage-gate", name, "coverage.json", fail=9)
    assert code != 0
    assert not (records / "work" / "coverage.json").exists()


def test_an_image_that_cannot_be_fetched_is_rebuilt(tmp_path: Path) -> None:
    name = "Recover promotion image for downstream jobs"
    code, records = _run_download(tmp_path, "slim-image", name, "mergecraft-slim.tar", fail=9)
    assert code == 0
    assert _records(records, "output") == []


def test_the_base_coverage_lookup_bounds_each_attempt(tmp_path: Path) -> None:
    steps = job(load_workflow("ci.yml"), "coverage-gate")["steps"]
    delta = next(step for step in steps if step.get("name") == "Coverage delta vs main")
    binaries = tmp_path / "bin"
    binaries.mkdir()
    scripts = {"timeout": _TIMEOUT, "sleep": "#!/bin/bash\n", "bash": "#!/bin/sh\nexit 124\n"}
    for command, body in scripts.items():
        (binaries / command).write_text(body, encoding="utf-8")
        (binaries / command).chmod(0o755)
    (tmp_path / "limits").touch()
    done = subprocess.run(
        ["/bin/bash", "-c", str(delta["run"])],
        cwd=tmp_path,
        env={
            "PATH": f"{binaries}:{os.environ['PATH']}",
            "RUNNER_TEMP": str(tmp_path),
            "BASE_SHA": "0" * 40,
            "LIMITS": str(tmp_path / "limits"),
        },
        check=False,
        capture_output=True,
        text=True,
    )
    # A stalled lookup is a miss: the floors and the patch check still gate.
    assert done.returncode == 0
    assert "Coverage delta skipped" in done.stdout
    assert _records(tmp_path, "limits") == ["60"] * 6
