"""A pull request into ``test`` runs the promotion gates before promotion.

``ci-test.yml`` has two parallel work jobs — changed-path unit tests on Python
3.14 and the static checks (lint, type check, ``evals-check`` and
``pyright-new-tests``) — and the required context ``Verify (test tier)`` is
their aggregate. A documentation-only change skips the work steps while still
reporting the required context.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from typing import Any, Final

from tests.ci.workflow_support import WORKFLOWS, as_list, job, load_workflow, workflow_on

TIER_WORKFLOW: Final = "ci-test.yml"
TIER_JOB_NAME: Final = "Verify (test tier)"
_SHA_PINNED: Final = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")
_WORK_JOBS: Final = ("changed-tests", "static")

# ``ci.yml``'s job display names. Several are required contexts on ``main``;
# adding the ``test`` tier must leave every one of them as it is.
_CI_JOB_NAMES: Final = frozenset(
    {
        "Verify (rules py3.14)",
        "Verify changed deployment candidates",
        "Verify (toolchain py${{ matrix.python }})",
        "Verify (tests py${{ matrix.python }} ${{ matrix.group }}/2)",
        "Changed tests (py3.11, fast feedback)",
        "Coverage shard (py3.14 ${{ matrix.group }}/3)",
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
    named: list[dict[str, Any]] = [
        spec for spec in jobs.values() if spec.get("name") == TIER_JOB_NAME
    ]
    assert len(named) == 1, f"expected one {TIER_JOB_NAME!r} job: {list(jobs)}"
    return named[0]


def _steps(job_spec: dict[str, Any]) -> list[dict[str, Any]]:
    return [step for step in job_spec.get("steps") or [] if isinstance(step, dict)]


def _bootstrap_python(spec: dict[str, Any]) -> str:
    step = next(s for s in _steps(spec) if s.get("uses") == "./.github/actions/bootstrap")
    return str((step.get("with") or {}).get("python-version"))


def test_the_tier_runs_for_pull_requests_into_test_only() -> None:
    on_block = workflow_on(_tier())
    assert isinstance(on_block, dict)
    assert set(on_block) == {"pull_request"}, f"unexpected triggers: {sorted(on_block)}"
    assert as_list(on_block["pull_request"].get("branches")) == ["test"]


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


def test_a_new_push_cancels_the_superseded_run() -> None:
    concurrency = _tier().get("concurrency")
    assert isinstance(concurrency, dict), f"no concurrency block: {concurrency!r}"
    assert "github.ref" in str(concurrency.get("group")), concurrency
    assert concurrency.get("cancel-in-progress") is True


def test_the_tier_keeps_the_aggregate_context_name() -> None:
    named = [
        spec for spec in (_tier().get("jobs") or {}).values() if spec.get("name") == TIER_JOB_NAME
    ]
    assert len(named) == 1


def test_the_work_jobs_carry_the_promotion_gates_and_interpreters() -> None:
    doc = _tier()
    assert set(_WORK_JOBS) <= set(doc.get("jobs") or {})
    assert _bootstrap_python(job(doc, "changed-tests")) == "3.14"
    assert _bootstrap_python(job(doc, "static")) == "3.14"
    changed = job(doc, "changed-tests")
    runs = [str(step.get("run", "")) for step in _steps(changed)]
    assert runs.count("make test") == 1
    select = next(step for step in _steps(changed) if step.get("id") == "pr_tests")
    assert "ci_select_tests.py" in str(select.get("run", ""))
    run_test = next(step for step in _steps(changed) if step.get("run") == "make test")
    assert run_test["env"]["MERGECRAFT_PYTEST_JOBS"] == "auto"
    assert run_test["env"]["MERGECRAFT_TEST_NODES"] == "${{ steps.pr_tests.outputs.nodes }}"
    setup = next(s for s in _steps(changed) if s.get("uses") == "./.github/actions/bootstrap")
    assert "tracing" in str((setup.get("env") or {}).get("MERGECRAFT_UV_EXTRAS", "")), (
        "changed-tests"
    )
    static = job(doc, "static")
    runs = "\n".join(str(step.get("run", "")) for step in _steps(static))
    for target in ("make lint", "make typecheck", "make evals-check", "make pyright-new-tests"):
        assert runs.count(target) == 1, f"{target!r} must run once in static:\n{runs}"
    type_gate = next(step for step in _steps(static) if step.get("run") == "make pyright-new-tests")
    assert (type_gate.get("env") or {}).get("MERGECRAFT_TEST_TYPE_BASE") == (
        "${{ github.event.pull_request.base.sha }}"
    )


def test_every_action_in_the_tier_is_pinned_and_every_job_is_bounded() -> None:
    jobs = _tier().get("jobs") or {}
    runnable = {job_id: spec for job_id, spec in jobs.items() if "uses" not in spec}
    bad_timeouts = [
        job_id
        for job_id, spec in runnable.items()
        if not 0 < int(spec.get("timeout-minutes", 0)) <= 45
    ]
    assert bad_timeouts == []
    unpinned = {
        job_id: [
            str(step["uses"])
            for step in _steps(spec)
            if "uses" in step
            and not str(step["uses"]).startswith("./")
            and not _SHA_PINNED.match(str(step["uses"]))
        ]
        for job_id, spec in jobs.items()
    }
    assert {job: refs for job, refs in unpinned.items() if refs} == {}


def test_verify_is_an_aggregate_over_all_work_jobs() -> None:
    spec = _tier_job(_tier())
    assert set(as_list(spec.get("needs"))) >= set(_WORK_JOBS)
    assert spec.get("if") == "always()", "a failed work job must still report the context"
    guard = next(step for step in _steps(spec) if "REQUIRED_JOB_RESULTS" in (step.get("env") or {}))
    assert guard.get("env", {}).get("EVENT_NAME") == "${{ github.event_name }}"
    assert isinstance(guard.get("run"), str)

    def run(
        results: dict[str, Any], event: str = "pull_request"
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", "-ec", str(guard["run"])],
            env={
                **os.environ,
                "REQUIRED_JOB_RESULTS": json.dumps(results),
                "EVENT_NAME": event,
            },
            capture_output=True,
            text=True,
            check=False,
        )

    def results() -> dict[str, Any]:
        return {
            "changes": {"result": "success", "outputs": {"code": "true"}},
            "changed-tests": {"result": "success"},
            "static": {"result": "success"},
        }

    assert run(results()).returncode == 0

    def broken_result(failed: str) -> subprocess.CompletedProcess[str]:
        broken = results()
        broken[failed]["result"] = "failure"
        return run(broken)

    outcomes = {failed: broken_result(failed) for failed in _WORK_JOBS}
    rejected = [
        failed
        for failed, result in outcomes.items()
        if result.returncode == 0 or failed not in result.stderr
    ]
    assert rejected == []

    docs = results()
    docs["changes"]["outputs"]["code"] = "false"
    docs["static"]["result"] = "skipped"
    assert run(docs).returncode != 0
    docs["static"]["result"] = "success"
    assert run(docs).returncode == 0
    code = results()
    code["changes"]["outputs"]["code"] = "true"
    code["static"]["result"] = "skipped"
    assert run(code).returncode != 0


def test_the_work_jobs_skip_documentation_only_changes_without_a_job_if() -> None:
    doc = _tier()
    jobs = doc.get("jobs") or {}
    callers = [spec for spec in jobs.values() if "uses" in spec]
    assert [spec["uses"] for spec in callers] == ["./.github/workflows/classify-pr.yml"]
    assert callers[0].get("with") == {"classify-code": True}
    conditioned = [job_id for job_id in _WORK_JOBS if "if" in job(doc, job_id)]
    assert conditioned == [], f"{conditioned}: a skipped work job reports no result"
    unguarded = {
        job_id: [
            step
            for step in _steps(job(doc, job_id))
            if step.get("run")
            and step.get("name") != "Verify generated documentation and docs tests"
            and "make " in str(step.get("run"))
            and "needs.changes.outputs.code == 'true'" not in str(step.get("if", ""))
        ]
        for job_id in _WORK_JOBS
    }
    assert unguarded == {job_id: [] for job_id in _WORK_JOBS}
    assert any(
        step.get("run") and "make " in str(step.get("run")) for step in _steps(job(doc, "static"))
    )
    assert _tier_job(doc).get("if") == "always()"


def test_ci_yml_job_names_are_unchanged() -> None:
    names = {
        str(spec.get("name"))
        for spec in (load_workflow("ci.yml").get("jobs") or {}).values()
        if spec.get("name")
    }
    assert names == _CI_JOB_NAMES


def test_docs_always_run_and_audit_follows_lock_change() -> None:
    steps = _steps(job(_tier(), "static"))
    docs = next(step for step in steps if "make docs-check" in str(step.get("run")))
    assert "if" not in docs
    assert "pytest tests/docs" in docs["run"]
    assert any("uv.lock" in str(step.get("run")) and step.get("id") == "lock" for step in steps)
    audit = next(step for step in steps if step.get("run") == "make security-deps")
    assert "steps.lock.outputs.changed == 'true'" in audit["if"]
