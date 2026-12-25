"""Bandit, the workflow lint and the approval-gate mutation run report before promotion.

``ci-test.yml`` runs them on a pull request into ``test``. They add no required
context: ``Verify (test tier)`` stays the only one and depends on each of them.
"""

from __future__ import annotations

import importlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any, Final

import pytest

from tests.ci.workflow_support import REPO_ROOT, WORKFLOWS, as_list, job, load_workflow

_TIER: Final = "ci-test.yml"
_CLASSIFIER: Final = "scripts/ci_touches_mutation_gate.py"
_CODE: Final = "needs.changes.outputs.code == 'true'"
_BASH: Final = ("bash", "--noprofile", "--norc", "-eo", "pipefail", "-c")


def _steps(job_id: str) -> list[dict[str, Any]]:
    steps = (load_workflow(_TIER).get("jobs") or {}).get(job_id, {}).get("steps") or []
    return [step for step in steps if isinstance(step, dict)]


def _step_running(job_id: str, command: str) -> dict[str, Any]:
    return next((step for step in _steps(job_id) if step.get("run") == command), {})


@pytest.mark.parametrize("command", ["make security-bandit", "make workflow-lint"])
def test_the_static_job_blocks_on_the_security_and_workflow_lint(command: str) -> None:
    step = _step_running("static", command)
    assert step.get("if") == _CODE, f"{command!r} must run for every code change"
    assert "continue-on-error" not in step


def test_the_workflow_lint_download_is_bounded() -> None:
    assert _step_running("static", "make workflow-lint").get("timeout-minutes") == 5


def test_the_mutation_run_follows_the_classifier() -> None:
    run = _step_running("mutation-gate", "make mutation-test-gates")
    assert run.get("if") == "steps.gate.outputs.run == 'true'"
    assert "continue-on-error" not in run


def _repository(tmp_path: Path, changed: str) -> tuple[Path, str]:
    """A clone whose ``origin/test`` holds the classifier and whose head changes one file."""
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args: str) -> str:
        identity = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid")
        done = subprocess.run(
            ["git", *identity, *args], cwd=repo, check=True, capture_output=True, text=True
        )
        return done.stdout.strip()

    git("init", "-q", "-b", "test")
    classifier = repo / _CLASSIFIER
    classifier.parent.mkdir()
    classifier.write_bytes((REPO_ROOT / _CLASSIFIER).read_bytes())
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    base = git("rev-parse", "HEAD")
    git("update-ref", "refs/remotes/origin/test", base)
    target = repo / changed
    target.parent.mkdir(parents=True, exist_ok=True)
    # The head's own classifier always answers "no"; it must never be the one consulted.
    classifier.write_text("raise SystemExit('the head classifier ran')\n", encoding="utf-8")
    if target != classifier:
        target.write_text("changed\n", encoding="utf-8")
    git("add", "-A")
    if target != classifier:
        git("checkout", "-q", base, "--", _CLASSIFIER)
    git("commit", "-q", "-m", "head")
    return repo, base


@pytest.mark.parametrize(
    ("changed", "expected"),
    [
        ("src/mergecraft/agents/gates.py", "run=true"),
        ("scripts/mutation_modules.toml", "run=true"),
        (_CLASSIFIER, "run=true"),
        ("src/mergecraft/cli/main.py", "run=false"),
    ],
)
def test_the_base_classifier_decides_whether_the_mutation_run_is_needed(
    tmp_path: Path, changed: str, expected: str
) -> None:
    decide = next((step for step in _steps("mutation-gate") if step.get("id") == "gate"), {})
    repo, base = _repository(tmp_path, changed)
    output = tmp_path / "github-output"
    output.touch()
    subprocess.run(
        [*_BASH, str(decide.get("run", ":"))],
        cwd=repo,
        env={
            "PATH": os.environ["PATH"],
            "RUNNER_TEMP": str(tmp_path),
            "GITHUB_OUTPUT": str(output),
            "EVENT": "pull_request",
            "BASE_REF": "test",
            "BASE_SHA": base,
        },
        check=True,
        capture_output=True,
    )
    assert output.read_text(encoding="utf-8").split() == [expected]


@pytest.mark.parametrize("result", ["failure", "cancelled", "skipped"])
@pytest.mark.parametrize("code", ["true", "false"])
def test_the_required_context_fails_with_the_mutation_job(result: str, code: str) -> None:
    verify = job(load_workflow(_TIER), "verify")
    results: dict[str, Any] = {
        name: {"result": "success"} for name in as_list(verify["needs"]) if name != "mutation-gate"
    }
    results["changes"]["outputs"] = {"code": code}
    guard = next(step for step in verify["steps"] if "run" in step)

    def exit_code() -> int:
        return subprocess.run(
            [*_BASH, str(guard["run"])],
            env={
                "PATH": os.environ["PATH"],
                "REQUIRED_JOB_RESULTS": json.dumps(results),
                "EVENT_NAME": "pull_request",
            },
            check=False,
            capture_output=True,
        ).returncode

    results["mutation-gate"] = {"result": "success"}
    assert exit_code() == 0
    results["mutation-gate"] = {"result": result}
    assert exit_code() == 1


def test_the_required_context_waits_for_the_mutation_job() -> None:
    assert "mutation-gate" in as_list(job(load_workflow(_TIER), "verify")["needs"])


def test_the_tier_produces_one_required_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(REPO_ROOT / "scripts"))
    drift = importlib.import_module("check_ruleset_drift")
    (tmp_path / _TIER).write_bytes((WORKFLOWS / _TIER).read_bytes())
    produced, patterns = drift.produced_check_names(tmp_path)
    expected = json.loads(drift.DEFAULT_EXPECTED.read_bytes())
    missing = drift.unproduced_contexts(expected, tmp_path)
    assert patterns == []
    assert "Verify (test tier)" in produced
    # Of the contexts ``protect-test`` requires, only the review comes from elsewhere.
    assert [line for line in missing if line.startswith("protect-test:")] == [
        "protect-test: required check 'mergecraft review' is produced by no workflow job"
    ]
