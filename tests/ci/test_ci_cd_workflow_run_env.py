"""ci-cd.yml workflow_run safety: reserved env names, promote guard, candidate base."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.ci.workflow_support import job, load_workflow


def _steps() -> list[tuple[str, int, dict[str, Any]]]:
    doc = load_workflow("ci-cd.yml")
    found: list[tuple[str, int, dict[str, Any]]] = []
    for job_id, spec in (doc.get("jobs") or {}).items():
        if not isinstance(spec, dict):
            continue
        for index, step in enumerate(spec.get("steps") or []):
            if isinstance(step, dict):
                found.append((str(job_id), index, step))
    return found


def _eval_step_env(step: dict[str, Any], *, built_sha: str, branch: str) -> dict[str, str]:
    env: dict[str, str] = {}
    for key, raw in (step.get("env") or {}).items():
        value = str(raw)
        value = value.replace("${{ github.token }}", "test-token")
        value = value.replace("${{ github.event.workflow_run.head_sha || github.sha }}", built_sha)
        value = value.replace("${{ github.ref_name }}", branch)
        # GitHub ignores a step assignment to a default GITHUB_*/RUNNER_* name.
        if key.startswith(("GITHUB_", "RUNNER_")):
            continue
        env[key] = value
    return env


def test_no_ci_cd_step_env_overrides_github_or_runner_defaults() -> None:
    offenders = [
        (job_id, index, step.get("name"), key)
        for job_id, index, step in _steps()
        for key in (step.get("env") or {})
        if key.startswith(("GITHUB_", "RUNNER_"))
    ]
    assert offenders == []


@pytest.mark.parametrize(
    ("step_name", "branch"),
    [
        ("Promote main digests → :latest and :analyzers", "main"),
        ("Promote pre-0.0.1 digests → :rc and :analyzers-rc", "pre-0.0.1"),
    ],
)
def test_promote_guard_skips_an_older_built_commit_when_a_newer_commit_is_the_tip(
    tmp_path: Path, step_name: str, branch: str
) -> None:
    doc = load_workflow("ci-cd.yml")
    promote = job(doc, "promote")
    step = next(
        s
        for s in promote["steps"]
        if s.get("name") == step_name and "imagetools create" in str(s.get("run", ""))
    )
    built_sha = "a" * 40
    newer_sha = "b" * 40
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker_marker = tmp_path / "docker-called"
    gh = bin_dir / "gh"
    gh.write_text(f'#!/usr/bin/env bash\nprintf "%s\\n" "{newer_sha}"\n', encoding="utf-8")
    gh.chmod(0o755)
    docker = bin_dir / "docker"
    docker.write_text(
        f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "{docker_marker}"\n',
        encoding="utf-8",
    )
    docker.chmod(0o755)
    env = {
        **os.environ,
        **{str(key): str(value) for key, value in (doc.get("env") or {}).items()},
        **_eval_step_env(step, built_sha=built_sha, branch=branch),
        # GITHUB_SHA is the default branch head on workflow_run, not the built commit.
        "GITHUB_SHA": newer_sha,
        "GITHUB_REPOSITORY": "alexhawat/mergeCraft",
        "GITHUB_REF_NAME": branch,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
    }
    result = subprocess.run(
        ["bash", "-ec", str(step["run"])],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert not docker_marker.exists(), "older built commit promoted after the tip moved"
    assert "Promotion skipped" in result.stdout
    assert built_sha in result.stdout
    assert newer_sha in result.stdout


def test_workflow_run_candidate_base_is_the_built_commits_first_parent(tmp_path: Path) -> None:
    verify = job(load_workflow("ci-cd.yml"), "verify")
    candidate = next(
        step for step in verify["steps"] if step.get("run") == "make action-candidate-check"
    )
    env = candidate.get("env") or {}
    base_expr = str(env.get("CANDIDATE_BASE", ""))
    assert "steps.candidate_base.outputs.base" in base_expr
    assert "github.event.workflow_run.head_sha" not in base_expr
    assert "github.event.before" in base_expr
    assert "github.event.workflow_run.head_sha" in str(env.get("CANDIDATE_HEAD", ""))
    resolvers = [step for step in verify["steps"] if step.get("id") == "candidate_base"]
    assert len(resolvers) == 1
    resolver = resolvers[0]
    assert "github.event_name == 'workflow_run'" in str(resolver.get("if", ""))

    repo = tmp_path / "repo"
    repo.mkdir()
    git_env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args],
            cwd=repo,
            env=git_env,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    git("init", "-q", "-b", "main")
    git("config", "commit.gpgsign", "false")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    git("checkout", "-q", "-b", "feature")
    (repo / "feature.txt").write_text("feature\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "feature")
    git("checkout", "-q", "main")
    (repo / "main.txt").write_text("main\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "main")
    git("merge", "-q", "--no-ff", "-m", "merge feature", "feature")
    head = git("rev-parse", "HEAD")
    first_parent = git("rev-parse", "HEAD^1")
    assert first_parent != head
    output = tmp_path / "github-output"
    output.write_text("", encoding="utf-8")
    result = subprocess.run(
        ["bash", "-ec", str(resolver["run"])],
        cwd=repo,
        env={**os.environ, "GITHUB_OUTPUT": str(output)},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    values = dict(
        line.split("=", 1)
        for line in output.read_text(encoding="utf-8").splitlines()
        if "=" in line
    )
    assert values == {"base": first_parent}
