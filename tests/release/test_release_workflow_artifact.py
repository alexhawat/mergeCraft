"""The documented release workflow can produce the dist artifact (#1004).

``release.yml`` prepares and pushes the release branch with the workflow's own
``GITHUB_TOKEN``. GitHub does not start workflows from a ``GITHUB_TOKEN`` push,
so the build pipeline never runs for that branch, and ``build-dist`` was gated on
a ``push`` event, so a manual dispatch skipped it too. The publish step then had
no ``artifact-python-dist`` to publish from.

These tests pin the two halves of the fix: ``build-dist`` accepts a dispatch on a
release ref, and ``release.yml`` dispatches the CI/CD workflow on the branch it
just prepared. They parse the workflow files; they never run the release.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

import re
from typing import Any

from tests.ci.workflow_support import job, load_workflow, workflow_on

_CI_CD = "ci-cd.yml"
_RELEASE = "release.yml"


def _condition(doc: dict[str, Any], name: str) -> str:
    return " ".join(str(job(doc, name).get("if", "")).split())


def test_ci_cd_keeps_every_existing_trigger() -> None:
    triggers = workflow_on(load_workflow(_CI_CD))
    assert isinstance(triggers, dict)
    assert {"push", "workflow_dispatch"} <= set(triggers)
    assert "release/**" in triggers["push"]["branches"]
    assert "v*" in triggers["push"]["tags"]


def test_build_dist_runs_for_a_dispatch_on_a_release_ref() -> None:
    condition = _condition(load_workflow(_CI_CD), "build-dist")
    assert "github.event_name == 'workflow_dispatch'" in condition, (
        f"a dispatch must be able to build the dist; condition was {condition!r}"
    )
    assert "refs/heads/release/" in condition
    assert "refs/tags/v" in condition


def test_build_dist_still_runs_for_a_push_on_a_release_ref() -> None:
    condition = _condition(load_workflow(_CI_CD), "build-dist")
    assert "github.event_name == 'push'" in condition


def test_build_dist_does_not_run_for_a_dispatch_on_an_ordinary_branch() -> None:
    """The dist is a release artifact: ``main`` must not start producing one."""
    condition = _condition(load_workflow(_CI_CD), "build-dist")
    ref_tests = re.findall(r"startsWith\(github\.ref, '([^']+)'\)", condition)
    assert set(ref_tests) == {"refs/heads/release/", "refs/tags/v"}, ref_tests
    assert "refs/heads/main" not in condition
    assert "refs/heads/pre-0.0.1" not in condition


def test_release_workflow_dispatches_the_build_on_the_prepared_branch() -> None:
    doc = load_workflow(_RELEASE)
    dispatchers = []
    for name, value in (doc.get("jobs") or {}).items():
        if not isinstance(value, dict):
            continue
        steps = value.get("steps") or []
        blob = " ".join(str(step.get("run", "")) for step in steps if isinstance(step, dict))
        if "workflow run" in blob and "ci-cd.yml" in blob:
            dispatchers.append((name, value, blob))
    assert dispatchers, "release.yml never dispatches ci-cd.yml for the branch it prepared"
    name, value, blob = dispatchers[0]
    needs = value.get("needs")
    needed = needs if isinstance(needs, list) else [needs]
    assert "prepare" in needed, f"{name} must run after prepare so the branch exists"
    assert "needs.prepare.outputs.branch" in blob or "PREPARED_BRANCH" in blob, (
        "the dispatch must target the branch prepare produced"
    )
    assert "--ref" in blob


def test_release_dispatch_holds_only_actions_write() -> None:
    """Dispatching a workflow needs ``actions: write`` — nothing else, no secrets."""
    doc = load_workflow(_RELEASE)
    dispatchers = [
        (name, value)
        for name, value in (doc.get("jobs") or {}).items()
        if isinstance(value, dict)
        and "workflow run"
        in " ".join(
            str(step.get("run", "")) for step in value.get("steps") or [] if isinstance(step, dict)
        )
    ]
    assert dispatchers, "release.yml has no job that dispatches a workflow"
    for name, value in dispatchers:
        permissions = value.get("permissions") or {}
        assert permissions.get("actions") == "write", f"{name}: {permissions!r}"
        assert set(permissions) <= {"actions", "contents"}, (
            f"{name} dispatches a build and must not gain write scopes: {permissions!r}"
        )
        assert permissions.get("contents", "read") == "read"
        assert "secrets." not in str(value), f"{name} must not reference repository secrets"


def test_release_process_doc_names_the_dispatch_path() -> None:
    from tests.ci.workflow_support import read_text

    text = read_text("docs/release-process.md")
    assert "workflow_dispatch" in text or "dispatch" in text.lower()
    assert "artifact-python-dist" in text


def test_prepare_regenerates_agent_packages_before_reporting_the_release_sha() -> None:
    """The prepared branch must equal its own generator output.

    Craft advances ``docs/consumer-release.json``, but the committed per-harness
    packages keep the previous tag in the ``{{DOCUMENTATION_REF}}`` prose and in
    every ``blob/v<release>/`` docs link, so ``make agent-packages-check`` failed
    on the release branch alone and the publish job aborted before uploading. PR
    CI cannot see it: that file only changes during a release.
    """
    prepare = job(load_workflow(_RELEASE), "prepare")
    steps = prepare["steps"]
    generator = [step for step in steps if "gen_agent_packages.py" in str(step.get("run", ""))]
    assert generator, "prepare must regenerate the agent packages for the release tag"
    run = str(generator[0]["run"])
    assert "git push origin" in run, "the regenerated commit must reach the release branch"
    assert generator[0].get("if") == "${{ steps.craft.outputs.branch != '' }}", (
        "the step must no-op when Craft produced no branch, as dispatch-build and publish do"
    )
    assert generator[0].get("id"), "the step must publish the regenerated sha"
    assert prepare["outputs"]["sha"] == "${{ steps." + generator[0]["id"] + ".outputs.sha }}", (
        "publish waits for CI/CD on prepare's sha, so it must be the regenerated head"
    )


def test_tier_three_checks_the_dispatched_revision_and_conclusion(tmp_path: Path) -> None:
    import os
    import subprocess

    doc = load_workflow(_RELEASE)
    gate = job(doc, "tier-three")
    assert "tier-three" in job(doc, "publish")["needs"]
    assert gate["needs"] == "prepare"
    script = gate["steps"][0]["run"]
    fake = tmp_path / "gh"
    fake.write_text(
        """#!/bin/bash
case "$*" in
  "api --method POST repos/test/repo/actions/workflows/ci.yml/dispatches -f ref=release/candidate -F return_run_details=true --jq .workflow_run_id") echo 42 ;;
  "api repos/test/repo/actions/runs/42 --jq .head_sha") echo "$ACTUAL_SHA" ;;
  "run watch 42 --exit-status --interval 30") exit "$CI_EXIT" ;;
  *) exit 99 ;;
esac
"""
    )
    fake.chmod(0o755)
    env = dict(
        os.environ,
        PATH=f"{tmp_path}:{os.environ['PATH']}",
        GH_REPO="test/repo",
        RELEASE_BRANCH="release/candidate",
        RELEASE_SHA="candidate",
        GITHUB_SERVER_URL="https://github.com",
        GITHUB_STEP_SUMMARY=str(tmp_path / "summary"),
    )
    for actual_sha, ci_exit, expected in (
        ("candidate", "0", 0),
        ("moved", "0", 1),
        ("candidate", "1", 1),
    ):
        result = subprocess.run(
            ["bash", "-c", script],
            env={**env, "ACTUAL_SHA": actual_sha, "CI_EXIT": ci_exit},
            capture_output=True,
            check=False,
        )
        assert result.returncode == expected
