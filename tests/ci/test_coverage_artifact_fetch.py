"""#1363 — the PR coverage delta waits for CI's artifact instead of re-measuring coverage."""

from __future__ import annotations

import json
import os
import subprocess
import zipfile
from typing import TYPE_CHECKING

import pytest

from tests.ci.workflow_support import REPO_ROOT, job, load_workflow

if TYPE_CHECKING:
    from pathlib import Path

_SCRIPT = REPO_ROOT / "scripts" / "ci_fetch_coverage_artifact.sh"


_CI = ".github/workflows/ci.yml"
_CICD = ".github/workflows/ci-cd.yml"
_INTEGRATION = ".github/workflows/integration.yml"
_SELF_RUN = 900


def _run(
    run_id: int,
    status: str,
    path: str = _CI,
    artifact: bool = False,
    conclusion: str | None = None,
) -> dict[str, object]:
    row: dict[str, object] = {"id": run_id, "status": status, "path": path, "artifact": artifact}
    if conclusion is not None:
        row["conclusion"] = conclusion
    return row


def _fetch(
    tmp_path: Path,
    runs: list[dict[str, object]],
    attempt: str | None = None,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    api = {"workflow_runs": [{k: v for k, v in r.items() if k != "artifact"} for r in runs]}
    (tmp_path / "runs.json").write_text(json.dumps(api), encoding="utf-8")
    with zipfile.ZipFile(tmp_path / "cov.zip", "w") as archive:
        archive.writestr("coverage.json", '{"totals": {}}')
    cases = ""
    for r in runs:
        listing = [{"id": 7, "name": "mergecraft-coverage-json", "expired": False}]
        body = json.dumps({"artifacts": listing if r["artifact"] else []})
        cases += f"  */actions/runs/{r['id']}/artifacts*) echo '{body}' ;;\n"
    gh = bin_dir / "gh"
    gh.write_text(
        "#!/bin/sh\n"
        'case "$2" in\n'
        f'  */actions/runs\\?*) echo "$2" >> "{tmp_path}/queries.log"; cat "{tmp_path}/runs.json" ;;\n'
        f'  */artifacts/7/zip) cat "{tmp_path}/cov.zip" ;;\n' + cases + "esac\n",
        encoding="utf-8",
    )
    gh.chmod(0o755)
    return subprocess.run(
        ["bash", str(_SCRIPT), "a" * 40, str(tmp_path / "out.json")],
        env={
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "GITHUB_REPOSITORY": "acme/demo",
            "GH_TOKEN": "fixture",
            "GITHUB_RUN_ID": str(_SELF_RUN),
            "MERGECRAFT_COVERAGE_ARTIFACT_STATUS": "any",
            **({"MERGECRAFT_COVERAGE_ATTEMPT": attempt} if attempt else {}),
            **(extra_env or {}),
        },
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    ("runs", "expected"),
    [
        # publisher still running: keep waiting
        ([_run(1, "in_progress")], 1),
        ([_run(1, "queued"), _run(2, "completed")], 1),
        # publisher finished with the artifact: found
        ([_run(1, "completed", artifact=True)], 0),
        ([_run(1, "in_progress", artifact=True)], 0),
        # publisher finished without it (failed or cancelled): stop at once
        ([_run(1, "completed")], 3),
        ([_run(1, "completed"), _run(2, "completed")], 3),
        # only the polling Integration run itself, or other workflows, in the list
        ([_run(_SELF_RUN, "in_progress", _INTEGRATION)], 3),
        ([_run(5, "in_progress", _INTEGRATION)], 3),
        ([_run(_SELF_RUN, "in_progress", _INTEGRATION), _run(1, "completed")], 3),
        ([_run(_SELF_RUN, "in_progress", _INTEGRATION), _run(1, "in_progress")], 1),
        # our own run id is never a publisher, even on a publisher path
        ([_run(_SELF_RUN, "in_progress")], 3),
        # ci-cd publishes the base coverage on main
        ([_run(1, "in_progress", _CICD)], 1),
        ([_run(1, "completed", _CICD)], 3),
    ],
)
def test_exit_status_tracks_whether_a_publisher_can_still_deliver(
    tmp_path: Path, runs: list[dict[str, object]], expected: int
) -> None:
    result = _fetch(tmp_path, runs)
    assert result.returncode == expected, result.stderr
    output = tmp_path / "out.json"
    totals = json.loads(output.read_text())["totals"] if output.is_file() else None
    assert totals == ({} if expected == 0 else None)


def test_ci_delta_base_fetch_is_bounded_and_stops_when_the_base_run_finished() -> None:
    """ci.yml's delta step polls a handful of times, never a 25-minute re-glance."""
    steps = job(load_workflow("ci.yml"), "coverage-gate")["steps"]
    delta = next(s for s in steps if str(s.get("name")) == "Coverage delta vs main")
    assert "for attempt in 1 2 3 4 5 6" in delta["run"]
    assert "MERGECRAFT_COVERAGE_EMPTY_GRACE_ATTEMPTS=2" in delta["run"]
    assert '"${rc}" -eq 3' in delta["run"]
    assert delta["env"]["MERGECRAFT_COVERAGE_ARTIFACT_STATUS"] == "any"
    assert delta["env"]["MERGECRAFT_COVERAGE_ARTIFACT_EVENT"] == "push"
    assert delta["env"]["MERGECRAFT_COVERAGE_ARTIFACT_REQUIRE_SUCCESS"] == "1"


@pytest.mark.parametrize("status", ["queued", "waiting", "requested", "pending", "in_progress"])
def test_every_unfinished_publisher_status_keeps_the_wait_going(
    tmp_path: Path, status: str
) -> None:
    assert _fetch(tmp_path, [_run(1, status)], attempt="999").returncode == 1


@pytest.mark.parametrize(
    ("runs", "attempt", "expected"),
    [
        ([], "1", 1),
        ([], "36", 1),
        ([], "37", 3),
        ([_run(_SELF_RUN, "in_progress", _INTEGRATION)], "2", 1),
        ([_run(_SELF_RUN, "in_progress", _INTEGRATION)], "40", 3),
        ([_run(1, "completed")], "1", 3),
    ],
)
def test_an_unlisted_publisher_gets_a_grace_period(
    tmp_path: Path, runs: list[dict[str, object]], attempt: str, expected: int
) -> None:
    """A fresh push may poll before GitHub has registered ci.yml's run for the SHA."""
    assert _fetch(tmp_path, runs, attempt=attempt).returncode == expected


_ANOTHER = ".github/workflows/some-other-workflow.yml"


def test_an_artifact_uploaded_by_another_workflow_is_never_trusted(tmp_path: Path) -> None:
    """CIR-F19: only ci.yml and ci-cd.yml runs may supply a coverage baseline."""
    result = _fetch(tmp_path, [_run(1, "completed", _ANOTHER, artifact=True)])
    assert result.returncode != 0, "a foreign workflow's artifact was reused"
    assert not (tmp_path / "out.json").exists()


def test_a_trusted_workflow_run_wins_over_an_earlier_foreign_one(tmp_path: Path) -> None:
    runs = [_run(1, "completed", _ANOTHER, artifact=True), _run(2, "completed", artifact=True)]
    result = _fetch(tmp_path, runs)
    assert result.returncode == 0, result.stderr
    assert "from run 2" in result.stdout


def test_the_polling_run_is_never_its_own_baseline(tmp_path: Path) -> None:
    result = _fetch(tmp_path, [_run(_SELF_RUN, "in_progress", artifact=True)])
    assert result.returncode != 0


def test_the_base_lookup_can_require_a_successful_main_run(tmp_path: Path) -> None:
    env = {
        "MERGECRAFT_COVERAGE_ARTIFACT_BRANCH": "main",
        "MERGECRAFT_COVERAGE_ARTIFACT_REQUIRE_SUCCESS": "1",
    }
    failed = _fetch(
        tmp_path, [_run(1, "completed", artifact=True, conclusion="failure")], extra_env=env
    )
    assert failed.returncode == 3, failed.stderr
    assert "branch=main" in (tmp_path / "queries.log").read_text(encoding="utf-8")


def test_a_successful_or_still_running_base_run_is_accepted(tmp_path: Path) -> None:
    env = {"MERGECRAFT_COVERAGE_ARTIFACT_REQUIRE_SUCCESS": "1"}
    ok = _fetch(
        tmp_path, [_run(1, "completed", artifact=True, conclusion="success")], extra_env=env
    )
    assert ok.returncode == 0, ok.stderr


def test_a_failed_run_is_still_accepted_when_success_is_not_required(tmp_path: Path) -> None:
    """The head lookup keeps working for a PR whose other jobs failed."""
    result = _fetch(tmp_path, [_run(1, "completed", artifact=True, conclusion="failure")])
    assert result.returncode == 0, result.stderr


def test_ci_delta_base_lookup_passes_the_branch_and_success_filters() -> None:
    steps = job(load_workflow("ci.yml"), "coverage-gate")["steps"]
    base = next(s for s in steps if str(s.get("name")) == "Coverage delta vs main")
    assert base["env"]["MERGECRAFT_COVERAGE_ARTIFACT_BRANCH"] == "${{ github.base_ref }}"
    assert base["env"]["MERGECRAFT_COVERAGE_ARTIFACT_REQUIRE_SUCCESS"] == "1"
