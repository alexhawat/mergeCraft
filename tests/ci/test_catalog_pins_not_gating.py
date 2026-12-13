"""``catalog-pins-check`` must never become a required pull-request gate.

The catalog's copies of the typos, vulture and bandit versions lag ``uv.lock``
for as long as a Dependabot bump is in flight. If the check that compares them
ran in ``make lint``, ``ci-static``, ``make ci`` or any job a ruleset requires,
every lock-only Dependabot pull request would fail again until hand-edited,
which is the problem it was built to remove. It runs only from
``catalog-pins.yml`` on ``main``.

Two layers keep it there:

* **make itself.** ``make -n`` (a dry run) of every gate target, every
  ``CI_STEPS`` word and every target a workflow or composite action invokes
  must not mention the script. make resolves variables, includes,
  continuation lines, pattern rules and recursive ``$(MAKE)`` calls on its own.
  ``-n`` still executes a recipe line that contains ``$(MAKE)``; in this
  Makefile those lines either run a sub-make (which inherits ``-n``) or chain
  ``$(UV)`` commands, so the dry run passes ``UV=:`` and runs with no
  coverage-shard variables, making every such line a no-op.
* **a static walk** of the Makefile, the workflows and ``.github/actions``, as a
  second line of defence that does not depend on make's output format.

The required contexts in ``.github/rulesets.expected.json`` are also checked
against the names ``catalog-pins.yml`` reports.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
from typing import TYPE_CHECKING, Any, Final

from tests.ci.workflow_support import REPO_ROOT, WORKFLOWS, load_workflow, read_text, workflow_on

if TYPE_CHECKING:
    from pathlib import Path

_CHECK: Final = "catalog-pins-check"
_GENERATOR_TARGETS: Final = frozenset({"catalog-pins", _CHECK})
_SCRIPT: Final = "sync_catalog_pins"
_OWN_WORKFLOW: Final = "catalog-pins.yml"
_ACTIONS: Final = REPO_ROOT / ".github" / "actions"
_GATE_ROOTS: Final = ("lint", "ci-static", "ci", "ci-resume", "ci-steps")
_TARGET_HEADER: Final = re.compile(r"^([A-Za-z0-9_.%-]+):(?!=)(.*)$")
_MAKE_WORD: Final = re.compile(r"(?:\$\(MAKE\)|\$\{MAKE\}|(?<![\w./-])make)(?=\s)")
# Options of make that consume the next word as their argument.
_MAKE_ARG_OPTIONS: Final = frozenset({"-C", "-f", "-I", "-o", "-W", "--directory", "--file"})
_SHARD_VARIABLES: Final = (
    "MERGECRAFT_TEST_SPLITS",
    "MERGECRAFT_TEST_GROUP",
    "MERGECRAFT_COVERAGE_RUN_DIR",
    "MAKEFLAGS",
    "MAKELEVEL",
    "MFLAGS",
)


# --- sources other than the Makefile ------------------------------------------


def _automation_files() -> list[Path]:
    """Every workflow except ``catalog-pins.yml``, plus every composite action."""
    files = [path for path in sorted(WORKFLOWS.glob("*.y*ml")) if path.name != _OWN_WORKFLOW]
    files += sorted(_ACTIONS.rglob("*.y*ml"))
    return files


def _make_targets_in(text: str) -> set[str]:
    """Target names a ``make`` / ``$(MAKE)`` command line in *text* asks for."""
    targets: set[str] = set()
    for line in text.replace("\\\n", " ").splitlines():
        for match in _MAKE_WORD.finditer(line):
            rest = re.split(r"&&|\|\||;|\||\)", line[match.end() :], maxsplit=1)[0]
            try:
                words = shlex.split(rest)
            except ValueError:
                words = rest.split()
            skip = False
            for word in words:
                if skip:
                    skip = False
                    continue
                if word in _MAKE_ARG_OPTIONS:
                    skip = True
                    continue
                if word.startswith("-") or "=" in word:
                    continue
                if re.fullmatch(r"[a-z0-9][a-z0-9-]*", word):
                    targets.add(word)
    return targets


def _automation_make_targets() -> set[str]:
    called: set[str] = set()
    for path in _automation_files():
        called |= _make_targets_in(path.read_text(encoding="utf-8"))
    return called


# --- layer 1: ask make ---------------------------------------------------------


def _make_env() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if key not in _SHARD_VARIABLES}


def _make(*args: str, cwd: Path = REPO_ROOT) -> subprocess.CompletedProcess[str]:
    make = shutil.which("make")
    assert make is not None, "make must be on PATH"
    return subprocess.run(
        [make, "--no-print-directory", *args],
        cwd=cwd,
        env=_make_env(),
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


def _known_targets(cwd: Path = REPO_ROOT) -> set[str]:
    """Targets make knows after includes and variable expansion (its own database)."""
    database = _make("-pqrR", "-f", "Makefile", "__no_such_goal__", cwd=cwd).stdout
    return {
        match.group(1) for match in re.finditer(r"^([A-Za-z0-9_.-]+):(?!=)", database, re.MULTILINE)
    }


def _dry_run_roots(cwd: Path = REPO_ROOT) -> list[str]:
    steps = _make("-s", "ci-steps", cwd=cwd)
    assert steps.returncode == 0, steps.stderr
    known = _known_targets(cwd)
    wanted = set(_GATE_ROOTS) | set(steps.stdout.split()) | _automation_make_targets()
    return sorted(wanted & known)


def test_make_dry_runs_of_the_gates_never_reach_the_check() -> None:
    roots = _dry_run_roots()
    assert {"lint", "ci-static", "ci", "coverage-gate", "test"} <= set(roots), roots

    completed = _make("-n", "UV=:", *roots)

    assert completed.returncode == 0, completed.stderr[-2000:]
    assert "ruff check" in completed.stdout, "the dry run must print the gate recipes"
    leaks = [line for line in completed.stdout.splitlines() if _SCRIPT in line]
    assert not leaks, f"a gate or workflow target runs the catalog pin check: {leaks}"


# --- layer 2: static walk ------------------------------------------------------


def _makefile() -> tuple[dict[str, tuple[list[str], str]], dict[str, str]]:
    """``{target: (prerequisites, recipe)}`` and ``{variable: value}`` from the Makefile."""
    targets: dict[str, tuple[list[str], str]] = {}
    variables: dict[str, str] = {}
    current: str | None = None
    lines = read_text("Makefile").splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        if line.startswith("\t") and current is not None:
            prereqs, recipe = targets[current]
            targets[current] = (prereqs, recipe + line + "\n")
            continue
        while line.endswith("\\") and index < len(lines):
            line = line[:-1] + " " + lines[index].strip()
            index += 1
        current = None
        assignment = re.match(r"^([A-Z_][A-Z0-9_]*)\s*[:?+]?=\s*(.*)$", line)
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
    for _ in range(5):
        text = re.sub(
            r"\$\(([A-Z_][A-Z0-9_]*)\)", lambda m: variables.get(m.group(1), m.group(0)), text
        )
    return text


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
        nested = set(_expand(" ".join(prereqs), variables).split())
        nested |= _make_targets_in(recipe)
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


def test_no_gate_tier_or_automation_make_target_reaches_the_check() -> None:
    reachable = _reachable(set(_GATE_ROOTS) | _automation_make_targets())

    assert {"lint", "ci-static", "ci"} <= set(reachable), "the gate tiers must be parsed"
    assert not (_GENERATOR_TARGETS & set(reachable)), (
        f"{sorted(_GENERATOR_TARGETS & set(reachable))} reached from the gate tiers or a workflow"
    )
    calling = sorted(name for name, recipe in reachable.items() if _SCRIPT in recipe)
    assert not calling, f"{calling} run scripts/{_SCRIPT}.py inside a gate"


def test_only_the_catalog_pins_workflow_runs_the_check() -> None:
    callers = sorted(
        str(path.relative_to(REPO_ROOT))
        for path in _automation_files()
        if _CHECK in (text := path.read_text(encoding="utf-8")) or _SCRIPT in text
    )

    assert any(path.parent == _ACTIONS / "bootstrap" for path in _automation_files())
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


def test_make_command_lines_are_parsed_with_their_options() -> None:
    """The static walk must see a target behind long options, ``-C`` and assignments."""
    text = (
        "\t$(MAKE) --no-print-directory catalog-pins-check\n"
        "\t$(MAKE) -C . -s UV=x lint\n"
        "  run: make lockcheck && make -k typecheck\n"
        "\t$(UV) run python scripts/remake.py tool\n"
    )

    assert _make_targets_in(text) == {"catalog-pins-check", "lint", "lockcheck", "typecheck"}
