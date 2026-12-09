"""``catalog-pins-check`` must never become a required pull-request gate.

The catalog's copies of the typos, vulture and bandit versions lag ``uv.lock``
for as long as a Dependabot bump is in flight. If the check that compares them
ran in ``make lint``, ``ci-static``, ``make ci`` or any job a ruleset requires,
every lock-only Dependabot pull request would fail again until hand-edited,
which is the problem it was built to remove. It runs only from
``catalog-pins.yml`` on ``main``. These tests walk the Make targets the gate
tiers and the workflows reach, and the required contexts in
``.github/rulesets.expected.json``, so wiring it in anywhere fails here.
"""

from __future__ import annotations

import json
import re
from typing import Any, Final

from tests.ci.workflow_support import REPO_ROOT, WORKFLOWS, load_workflow, read_text, workflow_on

_CHECK: Final = "catalog-pins-check"
_GENERATOR_TARGETS: Final = frozenset({"catalog-pins", _CHECK})
_SCRIPT: Final = "sync_catalog_pins"
_OWN_WORKFLOW: Final = "catalog-pins.yml"
_GATE_ROOTS: Final = ("lint", "ci-static", "ci", "ci-resume", "ci-steps")
_TARGET_HEADER: Final = re.compile(r"^([A-Za-z0-9_.-]+):(?!=)([^\n]*)$")
_MAKE_CALL: Final = re.compile(r"(?:\$\(MAKE\)|\bmake)\s+(?:-[A-Za-z]+\s+)*([a-z0-9][a-z0-9-]*)")


def _makefile() -> tuple[dict[str, tuple[list[str], str]], dict[str, str]]:
    """``{target: (prerequisites, recipe)}`` and ``{variable: value}`` from the Makefile."""
    targets: dict[str, tuple[list[str], str]] = {}
    variables: dict[str, str] = {}
    current: str | None = None
    for line in read_text("Makefile").splitlines():
        if line.startswith("\t") and current is not None:
            prereqs, recipe = targets[current]
            targets[current] = (prereqs, recipe + line + "\n")
            continue
        current = None
        assignment = re.match(r"^([A-Z_][A-Z0-9_]*)\s*[:?]?=\s*(.*)$", line)
        if assignment:
            variables[assignment.group(1)] = assignment.group(2)
            continue
        header = _TARGET_HEADER.match(line)
        if header and not header.group(1).startswith("."):
            name = header.group(1)
            targets[name] = (header.group(2).split("##", 1)[0].split(), "")
            current = name
    return targets, variables


def _expand(text: str, variables: dict[str, str]) -> str:
    return re.sub(r"\$\(([A-Z_][A-Z0-9_]*)\)", lambda m: variables.get(m.group(1), ""), text)


def _workflow_make_targets() -> set[str]:
    """Every ``make <target>`` a workflow other than ``catalog-pins.yml`` runs."""
    called: set[str] = set()
    for path in sorted(WORKFLOWS.glob("*.yml")):
        if path.name == _OWN_WORKFLOW:
            continue
        called.update(_MAKE_CALL.findall(path.read_text(encoding="utf-8")))
    return called


def _reachable(roots: set[str]) -> dict[str, str]:
    """``{target: expanded recipe}`` for every target the roots can run."""
    targets, variables = _makefile()
    seen: dict[str, str] = {}
    pending = [root for root in roots if root in targets]
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        prereqs, recipe = targets[name]
        expanded = _expand(recipe, variables)
        seen[name] = expanded
        # Match on the raw recipe too: expansion drops `$(MAKE)` itself.
        nested = set(prereqs) | set(_MAKE_CALL.findall(recipe + expanded))
        if "ci_resume.sh" in recipe:
            # ci-resume runs `make <step>` for each word of `make ci-steps`.
            nested |= set(variables.get("CI_STEPS", "").split())
        pending.extend(step for step in nested if step in targets and step not in seen)
    return seen


def _required_contexts() -> set[str]:
    def walk(node: Any) -> set[str]:
        if isinstance(node, dict):
            found = {str(node["context"])} if "context" in node else set()
            for value in node.values():
                found |= walk(value)
            return found
        if isinstance(node, list):
            return set().union(*(walk(item) for item in node)) if node else set()
        return set()

    return walk(json.loads((REPO_ROOT / ".github" / "rulesets.expected.json").read_text()))


def test_no_gate_tier_or_workflow_make_target_reaches_the_check() -> None:
    reachable = _reachable(set(_GATE_ROOTS) | _workflow_make_targets())

    assert {"lint", "ci-static", "ci"} <= set(reachable), "the gate tiers must be parsed"
    assert not (_GENERATOR_TARGETS & set(reachable)), (
        f"{sorted(_GENERATOR_TARGETS & set(reachable))} reached from the gate tiers or a workflow"
    )
    calling = sorted(name for name, recipe in reachable.items() if _SCRIPT in recipe)
    assert not calling, f"{calling} run scripts/{_SCRIPT}.py inside a gate"


def test_only_the_catalog_pins_workflow_runs_the_check() -> None:
    callers = sorted(
        path.name
        for path in WORKFLOWS.glob("*.yml")
        if path.name != _OWN_WORKFLOW
        and (_CHECK in (text := path.read_text(encoding="utf-8")) or _SCRIPT in text)
    )

    assert not callers, f"{callers} run the catalog pin check; it must stay off required jobs"


def test_the_catalog_pins_workflow_reports_no_required_context() -> None:
    doc = load_workflow(_OWN_WORKFLOW)
    on_block = workflow_on(doc)
    assert isinstance(on_block, dict), on_block
    names = {str(doc.get("name", ""))}
    for job_id, job in doc["jobs"].items():
        names |= {str(job_id), str(job.get("name", job_id))}
    required = _required_contexts()

    assert required, "rulesets.expected.json lists no required status contexts"
    assert not (names & required), f"{sorted(names & required)} is a required context"
    assert set(on_block) == {"push", "schedule", "workflow_dispatch"}, on_block
    assert on_block["push"] == {"branches": ["main"]}
