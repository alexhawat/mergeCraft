"""A pull request into ``test`` runs lint, type check and the unit suite once.

The promotion pull request into ``main`` keeps the full ``ci.yml`` matrix. The
``test`` tier is one job on one interpreter, in a workflow of its own so that
``ci.yml``'s job names, which are required contexts on ``main``, cannot change
with it.
"""

from __future__ import annotations

import re
from typing import Any, Final

import pytest

from tests.ci.workflow_support import WORKFLOWS, as_list, load_workflow, workflow_on

TIER_WORKFLOW: Final = "ci-test.yml"
TIER_JOB_NAME: Final = "Verify (test tier)"
_SHA_PINNED: Final = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")

# ``ci.yml``'s job display names. Several are required contexts on ``main``;
# adding the ``test`` tier must leave every one of them as it is.
_CI_JOB_NAMES: Final = frozenset(
    {
        "Verify (rules py3.14)",
        "Verify changed deployment candidates",
        "Verify (toolchain py${{ matrix.python }})",
        "Verify (tests py${{ matrix.python }} ${{ matrix.group }}/2)",
        "Changed tests (py3.11, fast feedback)",
        "Verify (coverage gate py3.14)",
        "Required integration (py${{ matrix.python }})",
        "Privileged boundary proofs",
        "Build slim image (shared)",
        "Static checks (py${{ matrix.python }})",
        "Verify (static + build py${{ matrix.python }})",
        "Verify (security audit py${{ matrix.python }})",
        "Verify (root container privilege py3.14)",
        "Mutation (approval gate py3.14)",
        "Verify (mutation advisory py3.14)",
        "Eval gate (structural replay, not live detection)",
        "Eval rescore delta (advisory, reviewer surface)",
        "Shadow fixture replay (advisory, keyless)",
    }
)


def _tier() -> dict[str, Any]:
    path = WORKFLOWS / TIER_WORKFLOW
    assert path.is_file(), f"{TIER_WORKFLOW} does not exist"
    return load_workflow(TIER_WORKFLOW)


def _tier_job(doc: dict[str, Any]) -> dict[str, Any]:
    jobs = doc.get("jobs") or {}
    named = [spec for spec in jobs.values() if spec.get("name") == TIER_JOB_NAME]
    assert len(named) == 1, f"expected one {TIER_JOB_NAME!r} job: {list(jobs)}"
    return named[0]


def _steps(job_spec: dict[str, Any]) -> list[dict[str, Any]]:
    return [step for step in job_spec.get("steps") or [] if isinstance(step, dict)]


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_the_tier_runs_for_pull_requests_into_test_only() -> None:
    on_block = workflow_on(_tier())
    assert isinstance(on_block, dict)
    assert set(on_block) == {"pull_request"}, f"unexpected triggers: {sorted(on_block)}"
    assert as_list(on_block["pull_request"].get("branches")) == ["test"]


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_the_tier_reads_contents_only_and_holds_no_secret() -> None:
    doc = _tier()
    assert doc.get("permissions") == {"contents": "read"}
    widened = {
        name: spec["permissions"]
        for name, spec in (doc.get("jobs") or {}).items()
        if spec.get("permissions") not in (None, {"contents": "read"})
    }
    assert widened == {}, f"jobs that widen permissions: {widened}"
    text = (WORKFLOWS / TIER_WORKFLOW).read_text(encoding="utf-8")
    assert "secrets." not in text


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_a_new_push_cancels_the_superseded_run() -> None:
    concurrency = _tier().get("concurrency")
    assert isinstance(concurrency, dict), f"no concurrency block: {concurrency!r}"
    assert "github.ref" in str(concurrency.get("group")), concurrency
    assert concurrency.get("cancel-in-progress") is True


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_the_tier_runs_lint_typecheck_and_the_unit_suite_once() -> None:
    steps = _steps(_tier_job(_tier()))
    runs = "\n".join(str(step.get("run", "")) for step in steps)
    for target in ("make lint", "make typecheck", "make test"):
        assert runs.count(target) == 1, f"{target!r} runs {runs.count(target)} times:\n{runs}"
    assert "strategy" not in _tier_job(_tier()), "the tier is one job, not a matrix"
    uses = [str(step["uses"]) for step in steps if "uses" in step]
    assert "./.github/actions/bootstrap" in uses
    unpinned = [ref for ref in uses if not ref.startswith("./") and not _SHA_PINNED.match(ref)]
    assert unpinned == [], f"actions not pinned by SHA: {unpinned}"


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_the_tier_skips_documentation_only_changes_as_ci_does() -> None:
    """The ``ci.yml`` classifier decides, and the job still reports when it skips."""
    doc = _tier()
    jobs = doc.get("jobs") or {}
    callers = [spec for spec in jobs.values() if "uses" in spec]
    assert [spec["uses"] for spec in callers] == ["./.github/workflows/classify-pr.yml"]
    assert callers[0].get("with") == {"classify-code": True}
    tier = _tier_job(doc)
    assert "if" not in tier, "a skipped job leaves its check unreported"
    work = [step for step in _steps(tier) if "run" in step and "make " in str(step["run"])]
    assert work, "no make step"
    unguarded = [
        step
        for step in work
        if "needs.changes.outputs.code == 'true'" not in str(step.get("if", ""))
    ]
    assert unguarded == [], f"make steps that run on documentation-only changes: {unguarded}"


def test_ci_yml_job_names_are_unchanged() -> None:
    names = {
        str(spec.get("name"))
        for spec in (load_workflow("ci.yml").get("jobs") or {}).values()
        if spec.get("name")
    }
    assert names == _CI_JOB_NAMES
