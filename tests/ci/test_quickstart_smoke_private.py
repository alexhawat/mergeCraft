"""Offline smoke checks for dedicated public and private scratch repositories."""

from __future__ import annotations

import importlib
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.ci.test_quickstart_smoke import _scenario_args, _ScenarioRunner
from tests.ci.workflow_support import REPO_ROOT, load_workflow, workflow_on

WORKFLOW = "quickstart-smoke.yml"


def test_quickstart_smoke_has_no_pr_secret_triggers() -> None:
    doc = load_workflow(WORKFLOW)
    assert set(workflow_on(doc)) == {"workflow_dispatch", "workflow_call", "schedule"}
    assert doc["permissions"] == {"contents": "read"}


@pytest.mark.xfail(reason="green after W3", strict=True)
@pytest.mark.parametrize("visibility", ["private", "public"])
@pytest.mark.parametrize("mode", ["posted", "exception", "missing", "wrong-target"])
def test_quickstart_smoke_private_mode_asserts_review_and_cleanup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, visibility: str, mode: str
) -> None:
    monkeypatch.syspath_prepend(str(REPO_ROOT / "scripts"))
    smoke = importlib.import_module("quickstart_smoke")
    assert hasattr(smoke, "run_live")
    args = _scenario_args(smoke, tmp_path, "release")
    args.visibility = visibility
    scenario = _ScenarioRunner(with_review=mode != "missing")
    calls: list[str] = []

    def runner(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        command = " ".join(argv)
        calls.append(command)
        if command == "gh api -X GET repos/o/r":
            data = {
                "full_name": "o/r",
                "visibility": "internal" if mode == "wrong-target" else visibility,
            }
            return subprocess.CompletedProcess(argv, 0, json.dumps(data), "")
        if "commits?sha=main" in command:
            return subprocess.CompletedProcess(argv, 0, scenario.root, "")
        if mode == "exception" and "push origin" in command:
            return subprocess.CompletedProcess(argv, 1, "", "failed")
        return scenario(argv, **kwargs)

    ctx = smoke.Context(
        repo="o/r", token="token-placeholder", api_key="key-placeholder", runner=runner
    )
    try:
        posted = smoke.run_live(ctx, args).ok
    except smoke.SmokeError:
        posted = None
    expected = {"posted": True, "missing": False, "wrong-target": None, "exception": None}
    assert posted is expected[mode]
    allowed = mode != "wrong-target"
    assert (calls == ["gh api -X GET repos/o/r"]) is (not allowed)
    assert any("PATCH repos/o/r/git/refs/heads/main" in call for call in calls) is allowed
    assert ("actions/secrets" in calls[-1]) is allowed


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_quickstart_smoke_missing_secret_does_not_report_live_pass(tmp_path: Path) -> None:
    job = load_workflow(WORKFLOW)["jobs"]["smoke"]
    gate = job["steps"][0]
    result = subprocess.run(
        ["bash", "-c", gate["run"]],
        cwd=tmp_path,
        env={"GITHUB_STEP_SUMMARY": "summary", "GITHUB_OUTPUT": "output"},
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0
    assert "enabled=false" in (tmp_path / "output").read_text()
    assert "skipped (secrets not provisioned)" in result.stdout
    assert "passed" not in result.stdout
