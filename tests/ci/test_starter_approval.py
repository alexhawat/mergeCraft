"""Execute the starter workflow's approval gate against a stub Checks API."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml


@pytest.mark.parametrize(
    "conclusion", ["success", "neutral", "failure", "missing", "offline", "stale"]
)
def test_starter_approval(tmp_path: Path, conclusion: str) -> None:
    workflow = Path("examples/workflows/mergecraft.yml")
    steps = yaml.safe_load(workflow.read_text())["jobs"]["mergecraft"]["steps"]
    gate = next(step for step in steps if step.get("name") == "Enforce mergeCraft approval")
    assert "github.event.pull_request.head.repo.full_name == github.repository" in gate["if"]
    assert "github.event.pull_request.head.sha" in gate["env"]["HEAD_SHA"]
    gh = tmp_path / "gh"
    gh.write_text("""#!/bin/bash
[[ "$*" == *repos/acme/demo/commits/abc/check-runs* ]] || exit 2
case "$RESULT" in
  offline) exit 1 ;;
  missing) echo '{"check_runs":[]}' ;;
  stale) echo '{"check_runs":[{"name":"mergecraft-approval","head_sha":"abc","app":{"slug":"github-actions"},"external_id":"1:1","conclusion":"success"}]}' ;;
  *) printf '{"check_runs":[{"name":"mergecraft-approval","head_sha":"abc","app":{"slug":"github-actions"},"external_id":"1:2","conclusion":"%s"}]}' "$RESULT" ;;
esac
""")
    gh.chmod(0o755)
    result = subprocess.run(
        ["bash", "-ec", "sleep() { :; }\n" + gate["run"]],
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "GITHUB_REPOSITORY": "acme/demo",
            "HEAD_SHA": "abc",
            "GITHUB_RUN_ID": "1",
            "GITHUB_RUN_ATTEMPT": "2",
            "RESULT": conclusion,
        },
        check=False,
    )
    assert (result.returncode == 0) == (conclusion == "success")
