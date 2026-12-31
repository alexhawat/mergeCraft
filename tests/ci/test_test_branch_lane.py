"""The ``test`` integration branch: review and one CI tier on the way in, the only way into ``main``.

Every change lands on ``test`` first and reaches ``main`` through a promotion
pull request whose head is ``test``. Three facts hold that lane together, and
each lives in a workflow trigger or in the committed ruleset expectation:

* a pull request into ``test`` gets the mergeCraft review and one CI tier
  (``ci-test.yml``: lint, type check, unit suite): the review workflow lists
  ``test``, and no other ``pull_request`` trigger and no ``push`` trigger
  selects it. Workflows are discovered by parsing ``.github/workflows/``, so
  one added later is covered without editing this module;
* ``merge-source.yml`` fails a pull request into ``main`` whose head is not
  ``test`` in this repository, and it cannot be skipped or edited by the pull
  request it judges;
* ``require-ci-on-main`` requires that check, and ``protect-test`` requires the
  review and the CI tier (``Verify (test tier)``), both from GitHub Actions, and
  nothing else.
"""

from __future__ import annotations

import fnmatch
import json
import os
import subprocess
from pathlib import Path
from typing import Any, Final

import pytest
from scripts.workflow_yaml import load_workflow_file

from tests.ci.workflow_support import REPO_ROOT, WORKFLOWS, as_list, job, load_workflow, workflow_on

INTEGRATION: Final = "test"
REVIEW_WORKFLOW: Final = "mergecraft.yml"
GUARD_WORKFLOW: Final = "merge-source.yml"
GUARD_CONTEXT: Final = "Merge source (test only)"
# The one CI workflow that runs for a pull request into ``test``
# (``tests/ci/test_ci_test_tier.py`` pins what it runs).
TEST_TIER_WORKFLOW: Final = "ci-test.yml"
REVIEW_CONTEXT: Final = "mergecraft review"
TEST_TIER_CONTEXT: Final = "Verify (test tier)"
_GITHUB_ACTIONS_APP: Final = 15368
_REPOSITORY: Final = "alexhawat/mergeCraft"

# ``pull_request`` workflows that start for a pull request into ``test``. Each
# is allowed only because it runs after the pull request is closed and does no
# CI work for it.
_PULL_REQUEST_ALLOWED: Final[dict[str, str]] = {
    "bump-action-pin.yml": (
        "fires on close only, and its one job is skipped unless the merged head "
        "branch is a chore/action-manifest-* branch this workflow created"
    ),
}

# ``pull_request_target`` workflows that start for a pull request into ``test``
# besides the review itself, with how each stays out of the way.
_POST_MERGE: Final = frozenset({"auto-close-fixed-issues.yml", "findings-carryover.yml"})
_SKIPPED_BY_JOB_CONDITION: Final = frozenset({"changelog-preview.yml"})
_BASE_IS_NOT_TEST: Final = "github.event.pull_request.base.ref != 'test'"


def _trigger_block(doc: dict[str, Any], event: str) -> dict[str, Any] | None:
    """Return ``on.<event>`` as a mapping; ``{}`` for a bare trigger, ``None`` when absent."""
    on_block = workflow_on(doc)
    if isinstance(on_block, str):
        return {} if on_block == event else None
    if isinstance(on_block, list):
        return {} if event in on_block else None
    if not isinstance(on_block, dict) or event not in on_block:
        return None
    block = on_block[event]
    return block if isinstance(block, dict) else {}


def _required_workflow(path: Path) -> dict[str, Any]:
    doc = load_workflow_file(path)
    assert doc is not None, path
    assert doc["jobs"], path
    return doc


def _workflows_with(event: str) -> dict[str, dict[str, Any]]:
    """Every workflow under ``.github/workflows`` with an ``on.<event>`` trigger."""
    found: dict[str, dict[str, Any]] = {}
    for path in sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")]):
        doc = _required_workflow(path)
        block = _trigger_block(doc, event)
        if block is not None:
            found[path.name] = block
    return found


def selects_branch(block: dict[str, Any], branch: str) -> bool:
    """Whether a trigger block's branch filter lets an event for ``branch`` through.

    ``fnmatch`` is looser than GitHub's filter syntax (its ``*`` also crosses
    ``/``), so this errs towards reporting a match. A later ``!pattern``
    removes an earlier match, as GitHub applies the list in order.
    """
    if "branches" in block:
        selected = False
        for entry in (str(item) for item in as_list(block.get("branches"))):
            if entry.startswith("!"):
                if fnmatch.fnmatchcase(branch, entry[1:]):
                    selected = False
            elif fnmatch.fnmatchcase(branch, entry):
                selected = True
        return selected
    if "branches-ignore" in block:
        ignored = [str(item) for item in as_list(block.get("branches-ignore"))]
        return not any(fnmatch.fnmatchcase(branch, entry) for entry in ignored)
    return True


def push_selects_branch(block: dict[str, Any], branch: str) -> bool:
    """Whether a ``push`` trigger runs for a push to ``branch``.

    A ``push`` trigger filtered by ``tags`` alone runs for tag pushes only.
    """
    has_branch_filter = "branches" in block or "branches-ignore" in block
    if not has_branch_filter and ("tags" in block or "tags-ignore" in block):
        return False
    return selects_branch(block, branch)


def _expected_rulesets() -> dict[str, Any]:
    path = REPO_ROOT / ".github" / "rulesets.expected.json"
    loaded = json.loads(path.read_text(encoding="utf-8"))["rulesets"]
    assert isinstance(loaded, dict)
    return loaded


def _required_checks(ruleset: dict[str, Any]) -> dict[str, Any]:
    """Map each required context of a ruleset to its ``integration_id`` (``None`` if unset)."""
    rule = ruleset["rules"]["required_status_checks"]
    return {
        check["context"]: check.get("integration_id") for check in rule["required_status_checks"]
    }


# --- Automation opens its pull requests against test --------------------------------------


def test_no_workflow_opens_a_pull_request_against_main() -> None:
    """A workflow-opened pull request into ``main`` fails the guard and can never merge.

    The release merge-back and both action-pin stages open theirs against
    ``test``; the commits reach ``main`` with the next promotion.
    """
    offenders: list[str] = []
    openers: list[str] = []
    for path in sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")]):
        doc = _required_workflow(path)
        for name, body in (doc.get("jobs") or {}).items():
            for step in (body.get("steps") or []) if isinstance(body, dict) else []:
                run = str(step.get("run", "")) if isinstance(step, dict) else ""
                if "gh pr create" not in run:
                    continue
                openers.append(path.name)
                landing = {**(doc.get("env") or {}), **(step.get("env") or {})}.get(
                    "LANDING_BRANCH"
                )
                creates = [line for line in run.splitlines() if "gh pr create" in line]
                if landing != INTEGRATION or any(
                    '--base "$LANDING_BRANCH"' not in line for line in creates
                ):
                    offenders.append(f"{path.name}:{name}")
    assert sorted(set(openers)) == ["bump-action-pin.yml", "release.yml"]
    assert offenders == [], f"workflows that open a pull request against another base: {offenders}"


# --- A pull request into test gets the review and the test tier ---------------------------


def test_the_review_workflow_lists_the_integration_branch_literally() -> None:
    """``test`` is a verbatim entry of the review trigger, not matched by a pattern."""
    block = _trigger_block(load_workflow(REVIEW_WORKFLOW), "pull_request_target")
    assert block is not None, f"{REVIEW_WORKFLOW} lost its pull_request_target trigger"
    branches = [str(entry) for entry in as_list(block.get("branches"))]
    assert INTEGRATION in branches, f"{REVIEW_WORKFLOW}: review bases {branches} lack 'test'"
    assert "main" in branches, f"{REVIEW_WORKFLOW}: the promotion into main lost its review"


def test_only_the_test_tier_runs_ci_for_the_integration_branch() -> None:
    """Besides the tier, no ``pull_request`` trigger selects ``test`` unless allow-listed."""
    selecting = {
        name
        for name, block in _workflows_with("pull_request").items()
        if selects_branch(block, INTEGRATION)
    }
    assert TEST_TIER_WORKFLOW in selecting, f"{TEST_TIER_WORKFLOW} no longer runs for 'test'"
    # The path-filtered, non-required dependency floor job also runs on test and main.
    offenders = sorted(
        selecting - {TEST_TIER_WORKFLOW, "deps-lowest.yml"} - set(_PULL_REQUEST_ALLOWED)
    )
    assert offenders == [], (
        "pull_request workflows that would run for a pull request into 'test' "
        f"(add `branches-ignore: [test]` or an explicit branch list): {offenders}"
    )


def test_allow_listed_pull_request_workflows_only_run_on_close() -> None:
    """An allow-listed ``pull_request`` workflow still fires on ``closed`` and nothing else."""
    found = _workflows_with("pull_request")
    types = {
        name: [str(entry) for entry in as_list(found.get(name, {}).get("types"))]
        for name in _PULL_REQUEST_ALLOWED
    }
    assert types == {name: ["closed"] for name in _PULL_REQUEST_ALLOWED}, (
        f"allow-listed pull_request workflows must fire on close only: {types}"
    )


def test_no_workflow_runs_for_a_push_to_the_integration_branch() -> None:
    """A merge into ``test`` is a push to it, and no ``push`` trigger selects that."""
    offenders = sorted(
        name
        for name, block in _workflows_with("push").items()
        if push_selects_branch(block, INTEGRATION)
    )
    assert offenders == [], f"push workflows that would run for a push to 'test': {offenders}"


def test_only_the_review_runs_before_merge_for_the_integration_branch() -> None:
    """Besides the review, a ``pull_request_target`` workflow runs post-merge or skips its jobs."""
    selecting = {
        name
        for name, block in _workflows_with("pull_request_target").items()
        if selects_branch(block, INTEGRATION)
    }
    assert REVIEW_WORKFLOW in selecting
    unexpected = sorted(selecting - {REVIEW_WORKFLOW} - _POST_MERGE - _SKIPPED_BY_JOB_CONDITION)
    assert unexpected == [], (
        f"pull_request_target workflows that would run for a pull request into 'test': {unexpected}"
    )


def test_post_merge_workflows_fire_on_close_only() -> None:
    """The unfiltered ``pull_request_target`` workflows left running do so after the merge."""
    found = _workflows_with("pull_request_target")
    types = {
        name: [str(entry) for entry in as_list(found.get(name, {}).get("types"))]
        for name in sorted(_POST_MERGE)
    }
    assert types == {name: ["closed"] for name in sorted(_POST_MERGE)}, (
        f"post-merge workflows now run before merge: {types}"
    )


def test_job_skipped_workflows_guard_every_job_on_the_base() -> None:
    """A workflow that still starts for ``test`` skips each of its jobs for that base."""
    conditions = {
        f"{name}:{job_id}": _BASE_IS_NOT_TEST in str((spec or {}).get("if", ""))
        for name in sorted(_SKIPPED_BY_JOB_CONDITION)
        for job_id, spec in (load_workflow(name).get("jobs") or {}).items()
    }
    assert conditions == {"changelog-preview.yml:changelog-preview": True}, (
        f"jobs that run for a pull request into 'test' (False = unguarded): {conditions}"
    )


def test_the_review_does_not_wait_for_ci_that_never_starts() -> None:
    """For a ``test`` base the CI wait gives up on the first poll when no Verify run exists."""
    wait_job = job(load_workflow(REVIEW_WORKFLOW), "wait-for-ci")
    budgets = [
        str((step.get("env") or {}).get("APPEAR_BUDGET_SECONDS"))
        for step in wait_job["steps"]
        if isinstance(step, dict) and "APPEAR_BUDGET_SECONDS" in (step.get("env") or {})
    ]
    assert budgets == ["${{ github.event.pull_request.base.ref == 'test' && '0' || '300' }}"], (
        f"wait-for-ci appear budget changed: {budgets}"
    )


@pytest.mark.parametrize(
    ("block", "expected"),
    [
        ({"branches": ["main", "pre-0.0.1"]}, False),
        ({"branches": ["main", "test"]}, True),
        ({"branches": ["main", "te*"]}, True),
        ({"branches": ["**"]}, True),
        ({"branches": ["**", "!test"]}, False),
        ({"branches-ignore": ["test"]}, False),
        ({"branches-ignore": ["main"]}, True),
        ({"paths": ["src/**"]}, True),
        ({}, True),
    ],
)
def test_selects_branch_reads_each_filter_form(block: dict[str, Any], expected: bool) -> None:
    """A literal, a pattern, a negation, an ignore list and a missing filter are all read."""
    assert selects_branch(block, INTEGRATION) is expected


@pytest.mark.parametrize(
    ("block", "expected"),
    [
        ({"tags": ["v*"]}, False),
        ({"branches": ["main"], "tags": ["v*"]}, False),
        ({"branches": ["test"], "tags": ["v*"]}, True),
        ({"paths": ["src/**"]}, True),
        ({}, True),
    ],
)
def test_push_selects_branch_treats_a_tags_only_filter_as_tag_pushes(
    block: dict[str, Any], expected: bool
) -> None:
    """A ``push`` trigger with only ``tags`` never runs for a branch push."""
    assert push_selects_branch(block, INTEGRATION) is expected


# --- Only test merges into main -----------------------------------------------------------


def test_the_guard_runs_for_every_pull_request_into_main_from_the_default_branch() -> None:
    """``pull_request_target`` on ``main`` only, including the base-change event."""
    doc = load_workflow(GUARD_WORKFLOW)
    on_block = workflow_on(doc)
    assert isinstance(on_block, dict)
    assert set(on_block) == {"pull_request_target"}, (
        f"{GUARD_WORKFLOW} must not gain a trigger a pull request can redefine: {sorted(on_block)}"
    )
    block = on_block["pull_request_target"]
    assert as_list(block.get("branches")) == ["main"]
    types = set(as_list(block.get("types")))
    assert {"opened", "reopened", "synchronize", "edited"} <= types, (
        f"{GUARD_WORKFLOW}: types {sorted(types)} miss an event; 'edited' is the base change"
    )


def test_the_guard_job_holds_nothing_and_cannot_be_skipped() -> None:
    """No permission, no secret, no checkout, and no condition that would skip the check."""
    doc = load_workflow(GUARD_WORKFLOW)
    assert doc.get("permissions") == {}, "the guard needs no token scope"
    jobs = doc.get("jobs") or {}
    assert [str(spec.get("name")) for spec in jobs.values()] == [GUARD_CONTEXT]
    (spec,) = jobs.values()
    assert "if" not in spec, "a skipped job reports success to a required check"
    assert "permissions" not in spec
    steps = spec["steps"]
    assert steps
    assert all("if" not in step and "uses" not in step for step in steps), (
        "the guard runs one unconditional script and never checks out code"
    )
    text = (WORKFLOWS / GUARD_WORKFLOW).read_text(encoding="utf-8")
    assert "secrets." not in text


def _guard_step() -> dict[str, Any]:
    (spec,) = (load_workflow(GUARD_WORKFLOW).get("jobs") or {}).values()
    (step,) = spec["steps"]
    assert isinstance(step, dict)
    return step


def test_the_guard_passes_pull_request_text_through_env_only() -> None:
    """The head branch name is attacker-chosen, so the script never interpolates it."""
    step = _guard_step()
    env = step["env"]
    assert env["HEAD_REF"] == "${{ github.event.pull_request.head.ref }}"
    assert env["HEAD_REPO"] == "${{ github.event.pull_request.head.repo.full_name }}"
    assert env["BASE_REPO"] == "${{ github.repository }}"
    assert env["ALLOWED_HEAD"] == INTEGRATION
    assert "${{" not in step["run"]


@pytest.mark.parametrize(
    ("head_ref", "head_repo"),
    [
        ("feature/x", _REPOSITORY),
        ("dep_test", _REPOSITORY),
        ("main", _REPOSITORY),
        ("test", "someone/mergeCraft"),
        ("test", ""),
        ("test-pre", _REPOSITORY),
        ("test; exit 0", _REPOSITORY),
        ("$(exit 0)", _REPOSITORY),
    ],
)
def test_the_guard_script_fails_any_other_head(
    tmp_path: Path, head_ref: str, head_repo: str
) -> None:
    """Run the step's own script: another branch, a fork or a hostile name exits 1."""
    summary = tmp_path / "summary.md"
    result = _run_guard(head_ref, head_repo, summary)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "::error title=Merge source::Only alexhawat/mergeCraft:test may merge into main" in (
        result.stdout
    )
    assert "Change its base branch to `test`" in summary.read_text(encoding="utf-8")


def test_the_guard_script_passes_for_test_in_this_repository(tmp_path: Path) -> None:
    """Run the step's own script: ``<this repo>:test`` exits 0 and writes no summary."""
    summary = tmp_path / "summary.md"
    result = _run_guard(INTEGRATION, _REPOSITORY, summary)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "may merge into main" in result.stdout
    assert not summary.exists()


def _run_guard(head_ref: str, head_repo: str, summary: Path) -> subprocess.CompletedProcess[str]:
    """Run the guard step's script with the env GitHub would give it."""
    env = {
        "PATH": os.environ["PATH"],
        "HEAD_REF": head_ref,
        "HEAD_REPO": head_repo,
        "BASE_REPO": _REPOSITORY,
        "ALLOWED_HEAD": INTEGRATION,
        "GITHUB_STEP_SUMMARY": str(summary),
    }
    return subprocess.run(
        ["bash", "-c", _guard_step()["run"]],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


# --- The rulesets require it --------------------------------------------------------------


def test_main_requires_the_merge_source_check_from_github_actions() -> None:
    """``require-ci-on-main`` requires the guard, pinned to the GitHub Actions app."""
    checks = _required_checks(_expected_rulesets()["require-ci-on-main"])
    assert checks.get(GUARD_CONTEXT) == _GITHUB_ACTIONS_APP, (
        f"require-ci-on-main does not require {GUARD_CONTEXT!r} from GitHub Actions: {checks}"
    )
    assert checks.get(REVIEW_CONTEXT) == _GITHUB_ACTIONS_APP


def test_the_integration_branch_requires_the_review_and_the_test_tier() -> None:
    """``protect-test`` covers ``test`` only and requires the review and the CI tier."""
    ruleset = _expected_rulesets()["protect-test"]
    assert ruleset["enforcement"] == "active"
    assert ruleset["ref_name"] == {"exclude": [], "include": ["refs/heads/test"]}
    rules = ruleset["rules"]
    assert {"deletion", "non_fast_forward", "pull_request", "required_status_checks"} == set(rules)
    # Both checks are bound to the GitHub Actions app, so a commit status of the
    # same name posted by anything else does not satisfy them.
    assert _required_checks(ruleset) == {
        REVIEW_CONTEXT: _GITHUB_ACTIONS_APP,
        TEST_TIER_CONTEXT: _GITHUB_ACTIONS_APP,
    }
    tier_names = [
        spec.get("name") for spec in (load_workflow(TEST_TIER_WORKFLOW).get("jobs") or {}).values()
    ]
    assert TEST_TIER_CONTEXT in tier_names, f"{TEST_TIER_WORKFLOW} no longer emits the context"
    assert rules["pull_request"]["required_approving_review_count"] == 0
    assert rules["pull_request"]["allowed_merge_methods"] == ["merge"]
    # A pull request into test is reviewed once; it is not re-reviewed each time
    # another one merges, so the up-to-date policy stays off.
    assert rules["required_status_checks"]["strict_required_status_checks_policy"] is False
