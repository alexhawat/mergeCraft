"""Dependabot's version updates open against the ``dep_test`` staging branch.

Dependency pull requests land on ``dep_test`` under CI only, and reach ``main``
through a promotion pull request that carries the full review. Three facts in
``.github/dependabot.yml`` and ``ci.yml`` keep that lane working:

* every ``updates`` entry sets ``target-branch: dep_test``, so no ecosystem
  quietly keeps opening version updates against ``main``;
* the set of ecosystems and directories is pinned, so adding one forces a
  decision about where its updates go;
* every branch Dependabot targets is a base ``ci.yml`` runs for on
  ``pull_request``, so a lane pull request is never merged without CI.
"""

from __future__ import annotations

from typing import Any, Final

import pytest
import yaml

from tests.ci.workflow_support import REPO_ROOT, as_list, load_workflow, workflow_on

STAGING: Final = "dep_test"
_DEPENDABOT: Final = REPO_ROOT / ".github" / "dependabot.yml"

# Every ecosystem and directory Dependabot watches. A new entry must decide its
# target branch; extend this set in the same change that adds it.
_KNOWN_SOURCES: Final = frozenset(
    {
        ("uv", "/"),
        ("github-actions", "/"),
        ("github-actions", "/.github/actions/bootstrap"),
        ("github-actions", "/get-installation-token"),
        ("docker", "/docker"),
        ("npm", "/docker/agent-clis"),
    }
)
_KNOWN_ENTRY_COUNT: Final = 4


def _updates() -> list[dict[str, Any]]:
    config = yaml.safe_load(_DEPENDABOT.read_text(encoding="utf-8"))
    assert isinstance(config, dict), "dependabot.yml did not parse as a mapping"
    updates = config.get("updates")
    assert isinstance(updates, list), "dependabot.yml has no updates list"
    assert updates, "dependabot.yml declares no updates"
    return [entry for entry in updates if isinstance(entry, dict)]


def _entry_label(entry: dict[str, Any]) -> str:
    directories = as_list(entry.get("directory")) + as_list(entry.get("directories"))
    return f"{entry.get('package-ecosystem')} {directories}"


def _ci_pull_request_branches() -> list[str]:
    on_block = workflow_on(load_workflow("ci.yml"))
    assert isinstance(on_block, dict), "ci.yml has no mapping on: block"
    pull_request = on_block.get("pull_request")
    assert isinstance(pull_request, dict), "ci.yml has no pull_request trigger with a filter"
    return [str(branch) for branch in as_list(pull_request.get("branches"))]


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_every_update_entry_targets_the_staging_branch() -> None:
    """Each ecosystem's version updates open against ``dep_test``, not ``main``."""
    wrong = {
        _entry_label(entry): entry.get("target-branch")
        for entry in _updates()
        if entry.get("target-branch") != STAGING
    }
    assert not wrong, f"dependabot.yml entries not targeting {STAGING!r}: {wrong}"


def test_the_watched_ecosystems_and_directories_are_the_known_set() -> None:
    """Adding or dropping an ecosystem or directory is a deliberate, reviewed change."""
    updates = _updates()
    sources = {
        (str(entry.get("package-ecosystem")), str(directory))
        for entry in updates
        for directory in as_list(entry.get("directory")) + as_list(entry.get("directories"))
    }
    assert sources == _KNOWN_SOURCES, (
        f"dependabot.yml sources changed: added {sorted(sources - _KNOWN_SOURCES)}, "
        f"removed {sorted(_KNOWN_SOURCES - sources)}; decide the new entry's target-branch"
    )
    assert len(updates) == _KNOWN_ENTRY_COUNT, (
        f"dependabot.yml has {len(updates)} update entries, expected {_KNOWN_ENTRY_COUNT}"
    )


def test_ci_runs_for_every_branch_dependabot_targets() -> None:
    """``ci.yml`` lists ``dep_test`` and every Dependabot target in its pull_request bases."""
    branches = _ci_pull_request_branches()
    assert STAGING in branches, f"ci.yml on.pull_request.branches {branches} lacks {STAGING!r}"
    targets = {str(entry.get("target-branch", "main")) for entry in _updates()}
    uncovered = sorted(targets - set(branches))
    assert not uncovered, f"Dependabot targets {uncovered} get no CI run on pull_request"
