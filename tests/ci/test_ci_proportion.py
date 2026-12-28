"""Proportionate CI: one suite run per edge, and a gate that reuses it.

These tests pin the contracts of the proportionate-CI wave: a pull request
measures the coverage delta once, `ci-cd.yml` reuses `ci.yml`'s result for the
same commit on a branch push instead of re-running the suite, the platform
matrix follows the pushed range, and the required contexts keep reporting
under their exact names.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from tests.ci.workflow_support import (
    REPO_ROOT,
    WORKFLOWS,
    as_list,
    job,
    load_workflow,
    workflow_on,
)

_DELTA_MARKERS = ("check_coverage_delta.py", "ci_coverage_delta_gate.sh")
_WAIT_SCRIPT = REPO_ROOT / "scripts" / "ci_wait_for_ci_run.sh"
_SHA = "a" * 40


def _pr_workflows() -> list[tuple[str, dict[str, Any]]]:
    found: list[tuple[str, dict[str, Any]]] = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        doc = load_workflow(path.name)
        on_block = workflow_on(doc)
        if isinstance(on_block, dict) and (
            "pull_request" in on_block or "pull_request_target" in on_block
        ):
            found.append((path.name, doc))
    return found


def _run_steps(spec: dict[str, Any]) -> list[str]:
    return [
        step["run"]
        for step in spec.get("steps") or []
        if isinstance(step, dict) and isinstance(step.get("run"), str)
    ]


def _job_names(doc: dict[str, Any]) -> set[str]:
    """Render every job name, expanding simple ``${{ matrix.<key> }}`` lists."""
    names: set[str] = set()
    for job_id, spec in (doc.get("jobs") or {}).items():
        if not isinstance(spec, dict):
            continue
        template = str(spec.get("name") or job_id)
        keys = sorted(set(re.findall(r"matrix\.(\w+)", template)))
        matrix = (spec.get("strategy") or {}).get("matrix") or {}
        columns: list[list[str]] = []
        resolvable = True
        for key in keys:
            raw = matrix.get(key) if isinstance(matrix, dict) else None
            if not isinstance(raw, list):
                resolvable = False
                break
            columns.append([str(value) for value in raw])
        if not resolvable:
            continue
        combinations = list(itertools.product(*columns)) if columns else [()]
        for combination in combinations:
            rendered = template
            for key, value in zip(keys, combination, strict=True):
                rendered = re.sub(
                    r"\$\{\{\s*matrix\." + re.escape(key) + r"\s*\}\}", value, rendered
                )
            names.add(rendered)
    return names


# ---------------------------------------------------------------------------
# §I1 — one coverage-delta measurement per pull request
# ---------------------------------------------------------------------------


def test_no_pr_job_measures_the_coverage_delta_twice() -> None:
    measuring: list[tuple[str, str]] = []
    for workflow, doc in _pr_workflows():
        for job_id, spec in (doc.get("jobs") or {}).items():
            if not isinstance(spec, dict):
                continue
            if any(marker in script for script in _run_steps(spec) for marker in _DELTA_MARKERS):
                measuring.append((workflow, str(job_id)))
    assert measuring == [("ci.yml", "coverage-gate")], (
        "exactly one job may measure the coverage delta on a pull request"
    )


def test_ci_cd_verify_runs_make_ci_only_for_tags_and_dispatch() -> None:
    doc = load_workflow("ci-cd.yml")
    verify = job(doc, "verify")
    steps = verify["steps"]

    make_ci = [step for step in steps if step.get("run") == "make ci"]
    assert len(make_ci) == 1, "verify keeps exactly one `make ci` step"
    condition = str(make_ci[0].get("if", ""))
    assert "github.event_name == 'workflow_dispatch'" in condition
    assert "startsWith(github.ref, 'refs/tags/')" in condition
    assert "github.event_name == 'push'" not in condition, (
        "a branch push must not run the whole suite here"
    )

    waits = [step for step in steps if "scripts/ci_wait_for_ci_run.sh" in str(step.get("run"))]
    unguarded = [
        step for step in waits if "github.ref != 'refs/heads/main'" not in str(step.get("if", ""))
    ]
    assert unguarded == [], "a main push starts ci-cd when CI completes instead of polling"
    triggers = workflow_on(doc)
    assert isinstance(triggers, dict)
    workflow_run = triggers.get("workflow_run")
    assert isinstance(workflow_run, dict), "ci-cd.yml starts on CI completed for main"
    assert as_list(workflow_run.get("workflows")) == ["CI"]
    assert workflow_run.get("branches") == ["main"]
    assert "completed" in as_list(workflow_run.get("types"))
    text = "\n".join(str(step.get("run", "")) for step in steps) + "\n" + str(verify.get("if", ""))
    assert "workflow_run.conclusion == 'success'" in text
    assert "workflow_run.event == 'push'" in text
    assert "workflow_run.head_branch == 'main'" in text

    assert verify["permissions"]["actions"] == "read", (
        "reading another workflow's runs needs the Actions read scope"
    )
    # The only write scopes ci-cd.yml may hold are the ones it already had.
    allowed_writes = {
        "build-dist": {"id-token": "write", "attestations": "write"},
        "build-images": {"packages": "write"},
        "sign-attest": {
            "packages": "write",
            "id-token": "write",
            "attestations": "write",
        },
        "publish-canonical": {"packages": "write"},
        "promote": {"packages": "write"},
    }
    writes_by_job = {
        str(job_id): {
            key: value for key, value in (spec.get("permissions") or {}).items() if value == "write"
        }
        for job_id, spec in (doc.get("jobs") or {}).items()
        if isinstance(spec, dict)
    }
    assert writes_by_job == {job_id: allowed_writes.get(job_id, {}) for job_id in writes_by_job}


def _write_gh_stub(tmp_path: Path, runs: list[dict[str, Any]]) -> tuple[Path, Path, dict[str, str]]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    fixture = tmp_path / "runs.json"
    fixture.write_text(json.dumps({"workflow_runs": runs}), encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "gh"
    stub.write_text('#!/usr/bin/env bash\ncat "$GH_RUNS_FIXTURE"\n', encoding="utf-8")
    stub.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "GH_RUNS_FIXTURE": str(fixture),
        "GITHUB_SHA": _SHA,
        "GITHUB_REF_NAME": "main",
        "GITHUB_REPOSITORY": "owner/repo",
        "WAIT_TIMEOUT_SECONDS": "1",
        "WAIT_INTERVAL_SECONDS": "1",
    }
    return bin_dir, fixture, env


def _ci_run(**overrides: Any) -> dict[str, Any]:
    run = {
        "id": 1,
        "path": ".github/workflows/ci.yml",
        "event": "push",
        "head_sha": _SHA,
        "head_branch": "main",
        "status": "completed",
        "conclusion": "success",
        "html_url": "https://github.com/owner/repo/actions/runs/1",
    }
    run.update(overrides)
    return run


def _run_wait(tmp_path: Path, runs: list[dict[str, Any]]) -> subprocess.CompletedProcess[str]:
    assert _WAIT_SCRIPT.is_file(), f"{_WAIT_SCRIPT.relative_to(REPO_ROOT)} is missing"
    _bin, _fixture, env = _write_gh_stub(tmp_path, runs)
    return subprocess.run(
        ["/bin/bash", str(_WAIT_SCRIPT)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def test_wait_script_fails_closed(tmp_path: Path) -> None:
    failed = _run_wait(tmp_path / "failed", [_ci_run(conclusion="failure")])
    assert failed.returncode == 1

    other_workflow = _run_wait(
        tmp_path / "other",
        [_ci_run(path=".github/workflows/codeql.yml")],
    )
    assert other_workflow.returncode == 1, "another workflow's green run is not this commit's"

    pull_request_run = _run_wait(
        tmp_path / "pr",
        [_ci_run(event="pull_request")],
    )
    assert pull_request_run.returncode == 1, "a pull-request run is not the push run"

    missing = _run_wait(tmp_path / "missing", [])
    assert missing.returncode == 1

    success = _run_wait(tmp_path / "success", [_ci_run()])
    assert success.returncode == 0
    assert "https://github.com/owner/repo/actions/runs/1" in success.stdout


def test_e2e_gate_runs_on_tags_and_dispatch_and_build_images_accepts_skip() -> None:
    doc = load_workflow("ci-cd.yml")
    e2e_condition = str(job(doc, "e2e-gate")["if"])
    assert "github.event_name == 'workflow_dispatch'" in e2e_condition
    assert "startsWith(github.ref, 'refs/tags/')" in e2e_condition
    assert "github.event_name == 'push'" not in e2e_condition

    build = job(doc, "build-images")
    build_condition = str(build["if"])
    assert "needs.verify.result == 'success'" in build_condition
    assert 'contains(fromJSON(\'["success","skipped"]\'), needs.e2e-gate.result)' in (
        build_condition
    )
    assert set(as_list(build["needs"])) == {"verify", "e2e-gate"}


def test_ci_matrix_push_scope_uses_the_pushed_range() -> None:
    step = next(
        candidate
        for candidate in job(load_workflow("ci-matrix.yml"), "scope")["steps"]
        if candidate.get("id") == "scope"
    )
    # The pushed range arrives as step env; inspect the whole step, not just run.
    script = "\n".join(
        [str(step["run"])] + [str(value) for value in (step.get("env") or {}).values()]
    )
    assert "github.event.before" in script
    assert "git diff --name-only" in script
    assert "full=true" in script
    assert "schedule" in script
    assert "workflow_dispatch" in script


# ---------------------------------------------------------------------------
# Characterisation — the required contexts and the PR suite must not change
# ---------------------------------------------------------------------------


def test_required_contexts_are_still_produced() -> None:
    expected = json.loads(
        (REPO_ROOT / ".github" / "rulesets.expected.json").read_text(encoding="utf-8")
    )
    rule = expected["rulesets"]["require-ci-on-main"]["rules"]["required_status_checks"]
    contexts = {check["context"] for check in rule["required_status_checks"]}

    produced: set[str] = set()
    for workflow in ("ci.yml", "mergecraft.yml", "merge-source.yml"):
        produced |= _job_names(load_workflow(workflow))

    assert contexts - produced == set(), "every required context needs a matching job"
    assert "mergecraft review" in contexts


def test_three_eleven_shards_and_coverage_gate_still_run_the_suite() -> None:
    ci = load_workflow("ci.yml")
    test_job = job(ci, "test")
    assert "3.11" in test_job["strategy"]["matrix"]["python"]
    suite_steps = [
        step
        for step in test_job["steps"]
        if isinstance(step, dict) and step.get("run") == "make test"
    ]
    assert len(suite_steps) == 1
    assert "matrix.python != '3.14'" in str(suite_steps[0]["if"])

    gate_steps = [
        step
        for step in job(ci, "coverage-gate")["steps"]
        if isinstance(step, dict) and step.get("run") == "make coverage-combine-gate"
    ]
    assert len(gate_steps) == 1
    shard_steps = [
        step
        for step in job(ci, "coverage-gate-shard")["steps"]
        if isinstance(step, dict) and step.get("run") == "make coverage-measure"
    ]
    assert len(shard_steps) == 1


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }
    result = subprocess.run(
        ["git", *args], cwd=repo, env=env, capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


def _commit_file(repo: Path, name: str, content: str) -> str:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", f"change {name}")
    return _git(repo, "rev-parse", "HEAD")


def _run_matrix_scope(tmp_path: Path, repo: Path, event: str, before: str, head: str) -> str:
    step = next(
        candidate
        for candidate in job(load_workflow("ci-matrix.yml"), "scope")["steps"]
        if candidate.get("id") == "scope"
    )
    script = tmp_path / "scope.sh"
    script.write_text(step["run"], encoding="utf-8")
    output = tmp_path / "github-output"
    output.write_text("", encoding="utf-8")
    result = subprocess.run(
        ["/bin/bash", str(script)],
        cwd=repo,
        env={
            **os.environ,
            "EVENT": event,
            "BASE_REF": "main",
            "BEFORE": before,
            "HEAD_SHA": head,
            "GITHUB_OUTPUT": str(output),
            "RUNNER_TEMP": str(tmp_path),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return output.read_text(encoding="utf-8")


def test_ci_matrix_push_scope_runs_full_only_for_a_platform_change(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "commit.gpgsign", "false")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.invalid")
    base = _commit_file(repo, "README.md", "base\n")
    docs_head = _commit_file(repo, "src/a.py", "x = 1\n")
    platform_head = _commit_file(
        repo, "pyproject.toml", "[project]\nname = 'x'\nrequires-python = \">=3.12\"\n"
    )

    assert _run_matrix_scope(tmp_path, repo, "push", base, docs_head) == "full=false\n"
    assert _run_matrix_scope(tmp_path, repo, "push", docs_head, platform_head) == "full=true\n"
    assert _run_matrix_scope(tmp_path, repo, "push", "0" * 40, platform_head) == "full=true\n"
    assert _run_matrix_scope(tmp_path, repo, "push", "not-a-commit", platform_head) == "full=true\n"
    assert _run_matrix_scope(tmp_path, repo, "schedule", "", platform_head) == "full=true\n"
    assert (
        _run_matrix_scope(tmp_path, repo, "workflow_dispatch", "", platform_head) == "full=true\n"
    )
