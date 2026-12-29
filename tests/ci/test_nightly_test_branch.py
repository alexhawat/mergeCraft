"""Contract of the advisory check on the integration branch."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.ci.workflow_support import WORKFLOWS, job, load_workflow


def test_floor_collection_uses_a_separate_environment() -> None:
    steps = job(load_workflow("ci-test.yml"), "static")["steps"]
    runs = [step for step in steps if "compileall" in step.get("run", "")]
    assert len(runs) == 1
    step = runs[0]
    assert step["if"] == "needs.changes.outputs.code == 'true'"
    assert "--python 3.11" in step["run"]
    assert 'bin/python" -m pytest --collect-only' in step["run"]
    assert step["env"]["UV_PROJECT_ENVIRONMENT"].endswith("/floor")


def test_shards_retry_in_clean_destinations() -> None:
    steps = job(load_workflow("ci.yml"), "coverage-gate")["steps"]
    step = next(s for s in steps if s.get("name") == "Download coverage shards")
    assert "for attempt in 1 2" in step["run"]
    assert step["run"].index("rm -rf") > step["run"].index("for attempt")
    assert "exit 1" in step["run"]


def test_nightly_uses_one_pinned_checkout_without_promotion_reuse() -> None:
    assert (WORKFLOWS / "test-nightly.yml").is_file()
    doc = load_workflow("test-nightly.yml")
    assert set(doc["on"]) == {"schedule", "workflow_dispatch"}
    assert doc["permissions"] == {"contents": "read"}
    verify = job(doc, "verify")
    assert verify["strategy"]["matrix"]["lane"] == ["unit", "coverage", "mutation"]
    step = verify["steps"][0]
    assert step["with"]["ref"] == "${{ needs.resolve.outputs.sha }}"
    assert step["with"]["persist-credentials"] is False
    assert "reuse" not in str(verify)


@pytest.mark.parametrize(
    ("previous", "record", "expected"),
    [("", "", "true"), ("14", "", "true"), ("14", "b", "true"), ("14", "a", "false")],
)
def test_resolve_only_skips_a_success_for_the_current_commit(
    tmp_path: Path,
    previous: str,
    record: str,
    expected: str,
) -> None:
    script = job(load_workflow("test-nightly.yml"), "resolve")["steps"][0]["run"]
    output = tmp_path / "output"
    fake = r"""
gh() {
  case "$2" in
    */git/ref/heads/test) echo "$HEAD_SHA" ;;
    */runs\?*) echo "$PREVIOUS" ;;
    */jobs) echo "Verified test $RECORD" ;;
    *) exit 2 ;;
  esac
}
"""
    sha = "a" * 40
    subprocess.run(
        ["bash", "-ec", fake + script],
        cwd=tmp_path,
        env={
            **os.environ,
            "HEAD_SHA": sha,
            "PREVIOUS": previous,
            "RECORD": record * 40,
            "GITHUB_REPOSITORY": "example/repo",
            "GITHUB_OUTPUT": str(output),
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        },
        check=True,
    )
    assert output.read_text().splitlines() == [f"sha={sha}", f"run={expected}"]


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ("{}", "status unavailable"),
        ('{"workflow_runs":[]}', "status unavailable"),
        ('{"workflow_runs":[{"conclusion":"success"}]}', "No failure reported"),
        (
            '{"workflow_runs":[{"conclusion":"cancelled","id":9},'
            '{"conclusion":"failure","id":8},{"conclusion":"failure","id":7}]}',
            "https://github.com/example/repo/actions/runs/8",
        ),
    ],
)
def test_summary_links_the_latest_substantive_failure(
    tmp_path: Path, payload: str, message: str
) -> None:
    steps = job(load_workflow("ci-test.yml"), "static")["steps"]
    script = next(
        step["run"] for step in steps if step.get("name") == "Last nightly integration check"
    )
    summary = tmp_path / "summary"
    subprocess.run(
        ["bash", "-ec", 'curl() { echo "$PAYLOAD"; }\n' + script],
        cwd=tmp_path,
        env={
            **os.environ,
            "PAYLOAD": payload,
            "GITHUB_SERVER_URL": "https://github.com",
            "GITHUB_REPOSITORY": "example/repo",
            "GITHUB_STEP_SUMMARY": str(summary),
        },
        check=True,
    )
    assert message in summary.read_text()
