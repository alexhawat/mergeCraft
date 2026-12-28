"""Path gate for the analyzers image security scan."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from tests.ci.workflow_support import REPO_ROOT, job, load_workflow

_SCRIPT = REPO_ROOT / "scripts" / "ci_pr_touches_analyzer_image.py"


def _run(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(_SCRIPT), *args],
        cwd=cwd or REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_classifier_step_reads_from_the_base_blob() -> None:
    step = next(
        step
        for step in job(load_workflow("classify-pr.yml"), "changes")["steps"]
        if step.get("id") == "analyzers"
    )
    assert 'git show "$BASE_SHA:scripts/ci_pr_touches_analyzer_image.py"' in step["run"]


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        (["src/mergecraft/cli/main.py"], "analyzers=false"),
        (["docker/Dockerfile.analyzers"], "analyzers=true"),
        (["src/mergecraft/analyzers/catalog/foo.py"], "analyzers=true"),
        (["uv.lock"], "analyzers=true"),
        (["scripts/package-lock.json"], "analyzers=true"),
        (["scripts/package.json"], "analyzers=true"),
        (["scripts/hatch_build.py"], "analyzers=true"),
    ],
)
def test_script_classifies_paths(  # honesty: allow text-only workflow
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, paths: list[str], expected: str
) -> None:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import ci_pr_touches_analyzer_image as module

    monkeypatch.setattr(module, "_changed_files", lambda _base: paths)
    monkeypatch.setattr(sys, "argv", ["ci_pr_touches_analyzer_image.py", "--event", "pull_request"])
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out.txt"))
    assert module.main() == 0
    assert expected in (tmp_path / "out.txt").read_text(encoding="utf-8")


def test_non_pr_events_default_to_running_the_scan() -> None:
    run = _run("--event", "push")
    assert run.returncode == 0
    assert run.stdout.strip() == "analyzers=true"
