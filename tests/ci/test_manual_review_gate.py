"""A manual review run must not turn the required check green without an approval.

``workflow_dispatch`` reports ``mergecraft review`` on the branch tip, which is the
head of that branch's pull request. The enforcing step used to run only on
``pull_request_target``, so a manual run concluded success whatever the review said.
These tests run the real scripts from the workflow.
"""

from __future__ import annotations

import json
import os
import subprocess
from typing import TYPE_CHECKING, Any

import pytest

from tests.ci.workflow_support import job, load_workflow, workflow_on

if TYPE_CHECKING:
    from pathlib import Path

_WORKFLOW = "mergecraft.yml"
_MANUAL_GATE = "Fail when a manual review would not approve"
_PR_GATE = "Fail when mergeCraft would not approve"
_RECORD = "Record the approval verdict from the last review rung"
_SHA = "a" * 40
_OTHER_SHA = "b" * 40


def _step(job_name: str, name: str) -> dict[str, Any]:
    steps = job(load_workflow(_WORKFLOW), job_name).get("steps")
    assert isinstance(steps, list)
    found = [step for step in steps if isinstance(step, dict) and step.get("name") == name]
    assert len(found) == 1, f"{job_name}: expected exactly one step {name!r}"
    return found[0]


def _run(script: object, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    assert isinstance(script, str)
    return subprocess.run(
        ["bash", "-c", script],
        check=False,
        capture_output=True,
        text=True,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **env},
    )


def _gate(*, verdict: str, reviewed: str, run_sha: str = _SHA) -> subprocess.CompletedProcess[str]:
    return _run(
        _step("approval-gate", _MANUAL_GATE).get("run"),
        {
            "APPROVAL_VERDICT": verdict,
            "APPROVAL_RUNG": "codex",
            "REVIEWED_SHA": reviewed,
            "RUN_SHA": run_sha,
        },
    )


def test_an_approval_of_the_dispatched_commit_passes() -> None:
    result = _gate(verdict="success", reviewed=_SHA)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "verdict=success" in result.stdout


@pytest.mark.parametrize(
    ("verdict", "reviewed", "run_sha", "title"),
    [
        ("", _SHA, _SHA, "mergecraft review incomplete"),
        ("failure", _SHA, _SHA, "mergecraft requested changes"),
        ("neutral", _SHA, _SHA, "mergecraft requested changes"),
        ("success", "", _SHA, "mergecraft review on another commit"),
        ("success", _OTHER_SHA, _SHA, "mergecraft review on another commit"),
        ("success", "", "", "mergecraft review on another commit"),
    ],
    ids=["no-verdict", "failure", "neutral", "no-pr-head", "other-head", "no-run-sha"],
)
def test_everything_else_fails_closed(
    verdict: str, reviewed: str, run_sha: str, title: str
) -> None:
    result = _gate(verdict=verdict, reviewed=reviewed, run_sha=run_sha)
    assert result.returncode == 1
    assert f"::error title={title}::" in result.stdout


def test_each_event_that_reaches_the_gate_job_has_one_enforcing_step() -> None:
    manual = " ".join(str(_step("approval-gate", _MANUAL_GATE).get("if")).split())
    automatic = " ".join(str(_step("approval-gate", _PR_GATE).get("if")).split())
    shared = "needs.changes.outputs.image_only != 'true' && env.HAS_AUTH == 'true'"
    assert manual == f"github.event_name == 'workflow_dispatch' && {shared}"
    assert automatic == (
        "github.event_name == 'pull_request_target' && "
        "needs.review.outputs.split_selected != 'true' && "
        f"{shared} && steps.split.outputs.accepted != 'true'"
    )
    on = workflow_on(load_workflow(_WORKFLOW))
    assert isinstance(on, dict)
    assert set(on) == {"pull_request_target", "workflow_dispatch"}


def test_the_gate_reads_this_runs_outputs_and_commit() -> None:
    env = _step("approval-gate", _MANUAL_GATE).get("env")
    assert env == {
        "RUN_SHA": "${{ github.sha }}",
        "REVIEWED_SHA": (
            "${{ inputs.split_parts && needs.split-verdict.outputs.approval_head_sha"
            " || needs.review-backstop.outputs.approval_head_sha }}"
        ),
        "APPROVAL_VERDICT": (
            "${{ inputs.split_parts && needs.split-verdict.outputs.approval_verdict"
            " || needs.review-backstop.outputs.approval_verdict }}"
        ),
        "APPROVAL_RUNG": (
            "${{ inputs.split_parts && 'split review'"
            " || needs.review-backstop.outputs.approval_rung }}"
        ),
    }
    outputs = job(load_workflow(_WORKFLOW), "review-backstop").get("outputs")
    assert isinstance(outputs, dict)
    assert outputs["approval_head_sha"] == "${{ steps.approval_verdict.outputs.approval_head_sha }}"


@pytest.mark.parametrize("head", [_SHA, None], ids=["reviewed", "no-checkout"])
def test_the_recorder_exposes_the_reviewed_commit(tmp_path: Path, head: str | None) -> None:
    packet = tmp_path / "codex.json"
    packet.write_text(
        json.dumps({"decision": {"verdict": "success"}, "reviewed_head_sha": head}),
        encoding="utf-8",
    )
    output = tmp_path / "output"
    result = _run(
        _step("review-backstop", _RECORD).get("run"),
        {
            "CLAUDE_PACKET_FILE": str(tmp_path / "absent-claude.json"),
            "CODEX_PACKET_FILE": str(packet),
            "OPENCODE_GO_PACKET_FILE": str(tmp_path / "absent-go.json"),
            "GITHUB_OUTPUT": str(output),
            "HEAD_SHA": "",
        },
    )
    assert result.returncode == 0, result.stderr
    lines = output.read_text(encoding="utf-8").splitlines()
    assert "approval_verdict=success" in lines
    assert f"approval_head_sha={head or ''}" in lines
