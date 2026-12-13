"""The ``dep_test`` staging branch runs CI like ``main`` but never the secret-bearing review.

Dependency and refactor pull requests land on ``dep_test`` under CI only; a
promotion pull request carries them into ``main`` with the full review. Two
facts keep that lane safe and useful, and both live in workflow trigger lists:

* the CI workflows (``ci.yml``, ``integration.yml``, ``codeql.yml``,
  ``ci-matrix.yml``) list ``dep_test`` literally in their ``pull_request`` and
  ``push`` branch filters — the push runs are what give a lane pull request its
  coverage baseline;
* no ``pull_request_target`` workflow (which runs with repository secrets)
  lists ``dep_test`` or a pattern matching it. Every ``pull_request_target``
  workflow is discovered by parsing ``.github/workflows/``, so a workflow added
  later is covered without editing this module. One with no branch filter at
  all must be in ``_UNFILTERED_ALLOWED`` with the reason it is safe.

The branches each list already carried are pinned as well, so adding the
staging branch never silently drops ``main`` or another base.
"""

from __future__ import annotations

import fnmatch
from typing import Any, Final

import pytest
import yaml

from tests.ci.coverage_base_branch import push_trigger_branches, workflow_push_runs_coverage_gate
from tests.ci.workflow_support import WORKFLOWS, as_list, load_workflow, workflow_on

STAGING: Final = "dep_test"

# The trigger lists the staging lane must join, with the entries each carried
# before it did. Adding ``dep_test`` must keep every one of these.
_LANE_TRIGGERS: Final[dict[tuple[str, str], frozenset[str]]] = {
    ("ci.yml", "pull_request"): frozenset(
        {"main", "pre-0.0.1", "fix/review-pipeline-hardening", "codex/audit-remediation"}
    ),
    ("ci.yml", "push"): frozenset({"main", "pre-0.0.1", "release/**"}),
    ("integration.yml", "pull_request"): frozenset(
        {"main", "pre-0.0.1", "codex/audit-remediation"}
    ),
    ("integration.yml", "push"): frozenset({"main", "pre-0.0.1", "release/**"}),
    ("codeql.yml", "pull_request"): frozenset({"main", "pre-0.0.1", "codex/audit-remediation"}),
    ("codeql.yml", "push"): frozenset({"main", "pre-0.0.1"}),
    ("ci-matrix.yml", "pull_request"): frozenset({"main"}),
    ("ci-matrix.yml", "push"): frozenset({"main"}),
}

# The review workflow's bases. ``main`` keeps its review; the staging branch never gets one.
_REVIEW_WORKFLOW: Final = "mergecraft.yml"
_REVIEW_BASES: Final = frozenset(
    {"main", "develop", "test-pre", "pre-*", "fix/review-pipeline-hardening", "test"}
)

# ``pull_request_target`` workflows with no branch filter, so they run for a
# pull request into any base, ``dep_test`` included. Each is allowed only
# because it never checks out or executes pull request code.
_UNFILTERED_ALLOWED: Final[dict[str, str]] = {
    "changelog-preview.yml": (
        "calls the SHA-pinned Craft changelog-preview reusable workflow with the "
        "workflow token only (no repository secrets); posts an advisory preview "
        "that no ruleset requires"
    ),
    "auto-close-fixed-issues.yml": (
        "runs default-branch github-script on merge; reads the PR body from the "
        "event payload and writes issues only, never checks out PR code"
    ),
    "findings-carryover.yml": (
        "runs default-branch CLI on merge with no PR checkout; a dep_test pull "
        "request has no review findings to carry over"
    ),
}

# Workflows the coverage-baseline fetch trusts as publishers
# (``scripts/ci_fetch_coverage_artifact.sh``).
_COVERAGE_PUBLISHERS: Final = ("ci.yml", "ci-cd.yml")
_COVERAGE_ARTIFACT: Final = "mergecraft-coverage-json"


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


def _branch_list(workflow: str, event: str) -> list[str]:
    block = _trigger_block(load_workflow(workflow), event)
    assert block is not None, f"{workflow} has no {event} trigger"
    return [str(entry) for entry in as_list(block.get("branches"))]


def _pull_request_target_workflows() -> dict[str, dict[str, Any]]:
    """Every workflow under ``.github/workflows`` with a ``pull_request_target`` trigger."""
    found: dict[str, dict[str, Any]] = {}
    paths = sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")])
    for path in paths:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict):
            continue
        block = _trigger_block(doc, "pull_request_target")
        if block is not None:
            found[path.name] = block
    return found


def _matches(branch: str, pattern: str) -> bool:
    """Whether a branch-filter entry selects ``branch``.

    ``fnmatch`` is looser than GitHub's filter syntax (its ``*`` also crosses
    ``/``), so the guard errs towards reporting a match. ``!``-prefixed
    entries are exclusions and select nothing.
    """
    return not pattern.startswith("!") and fnmatch.fnmatchcase(branch, pattern)


def _has_branch_filter(block: dict[str, Any]) -> bool:
    """Whether a trigger filters by branch at all (``branches`` or ``branches-ignore``)."""
    return "branches" in block or "branches-ignore" in block


def staging_exposure(name: str, block: dict[str, Any]) -> str | None:
    """Explain how a ``pull_request_target`` trigger would run for ``dep_test``, or ``None``."""
    branches = [str(entry) for entry in as_list(block.get("branches"))]
    ignored = [str(entry) for entry in as_list(block.get("branches-ignore"))]
    if "branches" in block:
        hits = [entry for entry in branches if _matches(STAGING, entry)]
        if hits:
            return f"{name}: pull_request_target branches {hits} select {STAGING!r}"
        return None
    if "branches-ignore" in block:
        if any(_matches(STAGING, entry) for entry in ignored):
            return None
        return f"{name}: pull_request_target branches-ignore {ignored} does not exclude {STAGING!r}"
    return f"{name}: pull_request_target has no branch filter, so it runs for {STAGING!r}"


# --- CI runs for the staging branch -----------------------------------------------------


@pytest.mark.parametrize(("workflow", "event"), sorted(_LANE_TRIGGERS))
def test_staging_branch_is_a_literal_entry_of_each_ci_trigger(workflow: str, event: str) -> None:
    """``dep_test`` appears verbatim, not through a pattern, in each CI branch list."""
    branches = _branch_list(workflow, event)
    assert STAGING in branches, f"{workflow}: on.{event}.branches {branches} lacks {STAGING!r}"


def test_a_push_to_the_staging_branch_publishes_a_coverage_baseline() -> None:
    """A lane PR's coverage delta needs a successful push run of ``dep_test`` with the artifact.

    The baseline fetch only trusts ``ci.yml`` / ``ci-cd.yml`` push runs of the
    base branch, so one of them must trigger on a ``dep_test`` push, run the
    coverage gate, and upload the artifact without a branch-specific condition.
    """
    publishers: list[str] = []
    for name in _COVERAGE_PUBLISHERS:
        doc = load_workflow(name)
        if STAGING not in push_trigger_branches(doc) or not workflow_push_runs_coverage_gate(doc):
            continue
        uploads = [
            step
            for job_def in (doc.get("jobs") or {}).values()
            if isinstance(job_def, dict)
            for step in job_def.get("steps") or []
            if isinstance(step, dict)
            and str(step.get("uses", "")).startswith("actions/upload-artifact@")
            and (step.get("with") or {}).get("name") == _COVERAGE_ARTIFACT
            and "refs/heads/" not in str(step.get("if", ""))
        ]
        if uploads:
            publishers.append(name)
    assert publishers, (
        f"no workflow in {_COVERAGE_PUBLISHERS} publishes {_COVERAGE_ARTIFACT!r} "
        f"on a push to {STAGING!r}"
    )


@pytest.mark.parametrize(("workflow", "event"), sorted(_LANE_TRIGGERS))
def test_each_ci_trigger_keeps_the_branches_it_already_had(workflow: str, event: str) -> None:
    """Adding the staging branch never drops ``main`` or another existing base."""
    branches = set(_branch_list(workflow, event))
    missing = sorted(_LANE_TRIGGERS[workflow, event] - branches)
    assert not missing, f"{workflow}: on.{event}.branches lost {missing}"


@pytest.mark.parametrize(("workflow", "event"), sorted(_LANE_TRIGGERS))
def test_no_ci_trigger_is_widened_to_every_branch(workflow: str, event: str) -> None:
    """Branch filters stay explicit lists; a catch-all entry is never the way to add a base."""
    branches = _branch_list(workflow, event)
    catch_all = [entry for entry in branches if fnmatch.fnmatchcase("any/new-branch", entry)]
    assert branches, f"{workflow}: on.{event} lost its branch filter"
    assert not catch_all, f"{workflow}: on.{event}.branches has catch-all entries {catch_all}"


# --- The secret-bearing review never runs for the staging branch -----------------------


def test_pull_request_target_discovery_finds_the_review_workflow() -> None:
    """The guard below is not vacuous: discovery sees the review workflow and every exemption."""
    found = _pull_request_target_workflows()
    assert _REVIEW_WORKFLOW in found
    assert set(_UNFILTERED_ALLOWED) <= set(found), (
        f"allow-listed workflows no longer use pull_request_target: "
        f"{sorted(set(_UNFILTERED_ALLOWED) - set(found))}"
    )


def test_no_pull_request_target_workflow_runs_for_the_staging_branch() -> None:
    """No ``pull_request_target`` workflow selects ``dep_test`` unless it is allow-listed.

    Filtered workflows must not list ``dep_test`` or a pattern matching it; an
    unfiltered one must be in ``_UNFILTERED_ALLOWED`` with its reason.
    """
    offenders = [
        exposure
        for name, block in _pull_request_target_workflows().items()
        if (exposure := staging_exposure(name, block)) is not None
        and not (not _has_branch_filter(block) and name in _UNFILTERED_ALLOWED)
    ]
    assert not offenders, "pull_request_target workflows that would run for dep_test:\n" + (
        "\n".join(offenders)
    )


def test_allow_listed_pull_request_target_workflows_are_still_unfiltered() -> None:
    """An exemption is dropped once the workflow gains a branch filter, so none goes stale."""
    found = _pull_request_target_workflows()
    stale = sorted(
        name for name in _UNFILTERED_ALLOWED if name in found and _has_branch_filter(found[name])
    )
    assert not stale, f"allow-list entries now filtered by branch, remove them: {stale}"


def test_the_review_workflow_keeps_its_bases_and_excludes_the_staging_branch() -> None:
    """``main`` keeps its review, and ``dep_test`` stays out of the review trigger."""
    branches = _branch_list(_REVIEW_WORKFLOW, "pull_request_target")
    missing = sorted(_REVIEW_BASES - set(branches))
    assert not missing, f"{_REVIEW_WORKFLOW}: pull_request_target lost bases {missing}"
    assert staging_exposure(_REVIEW_WORKFLOW, {"branches": branches}) is None


_NO_FILTER: Final = "probe.yml: pull_request_target has no branch filter, so it runs for 'dep_test'"


@pytest.mark.parametrize(
    ("block", "expected"),
    [
        ({"branches": ["main", "pre-*"]}, None),
        (
            {"branches": ["main", "dep_test"]},
            "probe.yml: pull_request_target branches ['dep_test'] select 'dep_test'",
        ),
        (
            {"branches": ["main", "dep_*"]},
            "probe.yml: pull_request_target branches ['dep_*'] select 'dep_test'",
        ),
        ({"branches": ["**"]}, "probe.yml: pull_request_target branches ['**'] select 'dep_test'"),
        ({"branches": ["main", "!dep_test"]}, None),
        ({"branches-ignore": ["dep_test"]}, None),
        (
            {"branches-ignore": ["main"]},
            "probe.yml: pull_request_target branches-ignore ['main'] does not exclude 'dep_test'",
        ),
        ({"types": ["closed"]}, _NO_FILTER),
        ({}, _NO_FILTER),
    ],
)
def test_staging_exposure_reports_each_way_a_trigger_selects_the_staging_branch(
    block: dict[str, Any], expected: str | None
) -> None:
    """The guard names the file and the entry for a literal, a pattern, or a missing filter."""
    assert staging_exposure("probe.yml", block) == expected


def test_staging_exposure_flags_dep_test_added_to_the_real_review_workflow() -> None:
    """Adding ``dep_test`` to ``mergecraft.yml``'s trigger is caught with the file named."""
    text = (WORKFLOWS / _REVIEW_WORKFLOW).read_text(encoding="utf-8")
    mutated = text.replace("branches: [main, develop,", "branches: [main, dep_test, develop,", 1)
    assert mutated != text, "the review trigger line moved; update the mutation anchor"
    block = _trigger_block(yaml.safe_load(mutated), "pull_request_target")
    assert block is not None
    assert staging_exposure(_REVIEW_WORKFLOW, block) == (
        "mergecraft.yml: pull_request_target branches ['dep_test'] select 'dep_test'"
    )
