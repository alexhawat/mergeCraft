"""A pull request audits the dependencies it changes; the sweep owns freshness.

`pip-audit` against the live advisory database used to be a required check on
every pull request, so an advisory published for an unchanged lockfile turned a
green pull request red. These tests pin the replacement: a diff classifier read
from the base blob decides whether the dependency audit runs on a pull request,
the daily sweep gains `npm audit`, and neither path weakens the audit on push.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.ci.workflow_support import (
    REPO_ROOT,
    job,
    load_workflow,
    read_text,
    workflow_on,
    workflow_run_scripts,
)

_CLASSIFIER = REPO_ROOT / "scripts" / "ci_pr_touches_dependencies.py"

DEPENDENCY_PATHS = (
    "uv.lock",
    "pyproject.toml",
    "docker/agent-clis/package.json",
    "docker/agent-clis/package-lock.json",
    "scripts/package.json",
    "scripts/package-lock.json",
    ".github/scanner-waivers.toml",
    "Makefile",
    ".github/workflows/ci.yml",
    "scripts/ci_pr_touches_dependencies.py",
)

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=repo,
        env={**os.environ, **_GIT_ENV},
        check=True,
        capture_output=True,
        text=True,
    )


def _init_repo(tmp_path: Path, files: dict[str, str]) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "commit.gpgsign", "false")
    for name, content in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    return repo


def _commit(repo: Path, files: dict[str, str]) -> None:
    for name, content in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "change")


def _classifier(repo: Path, tmp_path: Path, *, base: str = "main") -> bool:
    assert _CLASSIFIER.is_file(), f"{_CLASSIFIER.relative_to(REPO_ROOT)} is missing"
    output = tmp_path / f"output-{base.replace('/', '-')}"
    result = subprocess.run(
        [sys.executable, "-I", str(_CLASSIFIER), "--event", "pull_request", "--base", base],
        cwd=repo,
        env={**os.environ, "GITHUB_OUTPUT": str(output)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    printed = result.stdout.strip().splitlines()[-1]
    assert printed in {"deps=true", "deps=false"}, printed
    written = output.read_text(encoding="utf-8")
    assert f"{printed}\n" in written, "the classifier writes its answer to $GITHUB_OUTPUT"
    return printed == "deps=true"


@pytest.mark.xfail(reason="green after W3", strict=True)
@pytest.mark.parametrize("changed", DEPENDENCY_PATHS)
def test_a_dependency_file_change_requests_the_audit(tmp_path: Path, changed: str) -> None:
    repo = _init_repo(tmp_path, {changed: "base\n"})
    _git(repo, "checkout", "-q", "-b", "feature")
    _commit(repo, {changed: "head\n"})
    assert _classifier(repo, tmp_path) is True


@pytest.mark.xfail(reason="green after W3", strict=True)
@pytest.mark.parametrize("changed", ["src/mergecraft/x.py", "docs/a.md"])
def test_code_and_docs_changes_do_not_request_the_audit(tmp_path: Path, changed: str) -> None:
    repo = _init_repo(tmp_path, {changed: "base\n"})
    _git(repo, "checkout", "-q", "-b", "feature")
    _commit(repo, {changed: "head\n"})
    assert _classifier(repo, tmp_path) is False


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_an_unknown_base_fails_open(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path, {"src/mergecraft/x.py": "base\n"})
    _git(repo, "checkout", "-q", "-b", "feature")
    _commit(repo, {"src/mergecraft/x.py": "head\n"})
    assert _classifier(repo, tmp_path, base="no-such-base") is True


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_a_rename_into_a_dependency_file_requests_the_audit(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path, {"old-deps.txt": "same bytes\n"})
    _git(repo, "checkout", "-q", "-b", "feature")
    _git(repo, "mv", "old-deps.txt", "uv.lock")
    _git(repo, "commit", "-q", "-m", "rename")
    assert _classifier(repo, tmp_path) is True


# ---------------------------------------------------------------------------
# ci.yml — the required security job keeps its name and always runs its scans
# ---------------------------------------------------------------------------


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_the_required_security_job_scopes_only_the_dependency_audit() -> None:
    security = job(load_workflow("ci.yml"), "security")
    assert security["name"] == "Verify (security audit py${{ matrix.python }})"
    steps = [step for step in security["steps"] if isinstance(step, dict)]

    scoped = [
        step
        for step in steps
        if "make security-deps" in str(step.get("run", ""))
        or "make npm-audit" in str(step.get("run", ""))
    ]
    assert scoped, "the dependency audit steps must exist"
    unscoped_conditions = [
        step
        for step in scoped
        if "steps.deps.outputs.deps == 'true'" not in str(step.get("if", ""))
        or "github.event_name != 'pull_request'" not in str(step.get("if", ""))
    ]
    assert unscoped_conditions == []

    untouched = [
        step
        for step in steps
        if any(
            marker in str(step.get("name", "")).lower()
            for marker in ("bandit", "semgrep", "trufflehog", "waiver")
        )
    ]
    assert untouched, "the always-on scans must still be present"
    scoped_scans = [step for step in untouched if "steps.deps" in str(step.get("if", ""))]
    assert scoped_scans == []

    classifiers = [
        step for step in steps if "ci_pr_touches_dependencies.py" in str(step.get("run", ""))
    ]
    assert len(classifiers) == 1
    assert 'git show "$BASE_SHA:scripts/ci_pr_touches_dependencies.py"' in str(
        classifiers[0]["run"]
    ), "a pull request must classify itself with the base blob's copy"


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_make_security_expands_to_bandit_and_the_dependency_audit() -> None:
    makefile = read_text("Makefile")
    assert "security: security-bandit security-deps" in makefile
    result = subprocess.run(
        ["make", "-n", "security"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert "bandit" in result.stdout
    assert "pip-audit" in result.stdout


# ---------------------------------------------------------------------------
# The scheduled sweep gains npm, and reports its findings
# ---------------------------------------------------------------------------


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_the_sweep_audits_npm_and_feeds_the_report() -> None:
    doc = load_workflow("security-sweep.yml")
    scripts = "\n".join(workflow_run_scripts(doc))
    assert "npm audit" in scripts, "the sweep must produce an npm audit report"
    assert "--npm-audit" in scripts, "the report must read the npm audit result"
    header = read_text(".github/workflows/security-sweep.yml")
    assert "stay required and unchanged" not in header, (
        "the header must describe the scoped pull-request audit"
    )


def _write_report_inputs(tmp_path: Path) -> tuple[Path, Path]:
    pip_audit = tmp_path / "pip-audit.json"
    pip_audit.write_text(json.dumps({"dependencies": []}), encoding="utf-8")
    bandit = tmp_path / "bandit.json"
    bandit.write_text(json.dumps({"results": []}), encoding="utf-8")
    return pip_audit, bandit


def _npm_report(tmp_path: Path) -> Path:
    report = {
        "auditReportVersion": 2,
        "vulnerabilities": {
            "left-pad": {
                "name": "left-pad",
                "severity": "high",
                "via": [
                    {
                        "source": 1,
                        "name": "left-pad",
                        "title": "Prototype pollution",
                        "url": "https://github.com/advisories/GHSA-aaaa-bbbb-cccc",
                        "severity": "high",
                    }
                ],
                "range": "<1.3.0",
                "nodes": ["node_modules/left-pad"],
                "fixAvailable": True,
            }
        },
        "metadata": {},
    }
    path = tmp_path / "npm-audit.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    return path


def _run_report(tmp_path: Path, *, npm_audit: Path) -> dict[str, str]:
    pip_audit, bandit = _write_report_inputs(tmp_path)
    output = tmp_path / "github-output"
    body = tmp_path / "body.md"
    result = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "security_sweep_report.py"),
            "--pip-audit",
            str(pip_audit),
            "--bandit",
            str(bandit),
            "--lockcheck",
            "pass",
            "--npm-audit",
            str(npm_audit),
            "--run-url",
            "https://github.com/owner/repo/actions/runs/1",
            "--body-out",
            str(body),
        ],
        env={**os.environ, "GITHUB_OUTPUT": str(output)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    values: dict[str, str] = {}
    for line in output.read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        values[key] = value
    values["body"] = body.read_text(encoding="utf-8") if body.is_file() else ""
    return values


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_an_npm_advisory_reaches_the_tracking_issue_body(tmp_path: Path) -> None:
    values = _run_report(tmp_path, npm_audit=_npm_report(tmp_path))
    assert values["status"] == "findings"
    assert "GHSA-aaaa-bbbb-cccc" in values["body"]
    assert "left-pad" in values["body"]
    assert "npm audit" in values["body"]


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_a_missing_npm_report_makes_the_sweep_incomplete(tmp_path: Path) -> None:
    values = _run_report(tmp_path, npm_audit=tmp_path / "absent.json")
    assert values["status"] == "incomplete"


def test_sweep_never_runs_on_pull_request() -> None:
    on_block = workflow_on(load_workflow("security-sweep.yml"))
    assert isinstance(on_block, dict)
    assert "pull_request" not in on_block
    assert "pull_request_target" not in on_block


def test_push_runs_full_audit() -> None:
    """A push has no diff to scope against, so both audits always run."""
    security = job(load_workflow("ci.yml"), "security")
    audit_steps: list[dict[str, Any]] = [
        step
        for step in security["steps"]
        if isinstance(step, dict)
        and (
            "make security-deps" in str(step.get("run", ""))
            or "make npm-audit" in str(step.get("run", ""))
        )
    ]
    assert audit_steps, "the dependency audit steps must exist"
    push_blocked = [
        step
        for step in audit_steps
        if "github.event_name != 'pull_request'" not in str(step.get("if", ""))
    ]
    assert push_blocked == []
