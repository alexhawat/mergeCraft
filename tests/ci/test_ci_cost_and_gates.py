"""W3.4-1 / W0.4-3 — CI runs each expensive step once, and the scanners can block.

These read the real workflow files: the contracts are about what the required
checks do, not about a hand-built job.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.ci.workflow_support import (
    REPO_ROOT,
    as_list,
    job,
    load_workflow,
    read_text,
    workflow_on,
    workflow_run_scripts,
)

_ACTIONLINT_TEMPLATE = (
    REPO_ROOT / "src" / "mergecraft" / "analyzers" / "catalog" / "actionlint-sarif-template.txt"
)
_REQUIRED = {
    line.strip()
    for line in read_text("scripts/ci_required_verify_checks.txt").splitlines()
    if line.strip() and not line.startswith("#")
}


def _steps(workflow: str, name: str) -> list[dict[str, Any]]:
    return list(job(load_workflow(workflow), name)["steps"])


def _step(workflow: str, job_name: str, step_name: str) -> dict[str, Any]:
    return next(s for s in _steps(workflow, job_name) if s.get("name") == step_name)


def test_main_ci_runs_are_never_cancelled_so_base_coverage_gets_published() -> None:
    """A cancelled main run publishes no base coverage artifact; PRs then re-measure it."""
    group = load_workflow("ci.yml")["concurrency"]
    assert group["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"


def test_required_check_names_are_still_produced_by_ci() -> None:
    doc = load_workflow("ci.yml")
    names = {str(spec.get("name", "")) for spec in doc["jobs"].values()}
    expanded: set[str] = set()
    for key, spec in doc["jobs"].items():
        matrix = (spec.get("strategy") or {}).get("matrix") or {}
        pythons = matrix.get("python") or [None]
        groups = matrix.get("group") or [None]
        for python in pythons:
            for group in groups:
                label = str(spec.get("name", key)).replace("${{ matrix.python }}", str(python))
                expanded.add(label.replace("${{ matrix.group }}", str(group)))
    assert expanded >= _REQUIRED, _REQUIRED - expanded
    assert names


def test_py314_shards_do_not_repeat_the_suite_the_coverage_gate_runs() -> None:
    steps = _steps("ci.yml", "test")
    run_steps = [s for s in steps if s.get("run") == "make test"]
    assert len(run_steps) == 1
    assert "matrix.python != '3.14'" in run_steps[0]["if"]
    uses_steps = [step for step in steps if "uses" in step]
    assert uses_steps
    for step in uses_steps:
        assert "matrix.python != '3.14'" in step["if"], step.get("name")
    gate = [
        s for s in _steps("ci.yml", "coverage-gate") if s.get("run") == "make coverage-combine-gate"
    ]
    assert len(gate) == 1
    shards = [
        step
        for step in job(load_workflow("ci.yml"), "coverage-gate-shard")["steps"]
        if step.get("run") == "make coverage-measure"
    ]
    assert len(shards) == 1


def test_docs_only_prs_skip_coverage_shard_and_combine_downloads() -> None:
    code_guard = "needs.changes.outputs.code == 'true'"

    def must_guard(job_id: str, step: dict[str, Any]) -> bool:
        run = str(step.get("run", ""))
        uses = str(step.get("uses", ""))
        return (
            run in {"make coverage-measure", "make coverage-combine-gate"}
            or ("gh run download" in run and "coverage-gate-shard" in run)
            or uses.startswith("actions/cache")
            or (
                uses.startswith("actions/upload-artifact@")
                and str((step.get("with") or {}).get("name", "")).startswith("coverage-gate-shard")
            )
        )

    missing = [
        (job_id, step.get("name"))
        for job_id in ("coverage-gate-shard", "coverage-gate")
        for step in job(load_workflow("ci.yml"), job_id)["steps"]
        if must_guard(job_id, step) and code_guard not in str(step.get("if", ""))
    ]
    assert missing == []


def test_integration_workflow_does_not_repeat_the_keyless_integration_suite() -> None:
    """ci.yml owns both the keyless suite and the one coverage-delta check."""
    integration = load_workflow("integration.yml")
    assert "integration-pr" not in (integration.get("jobs") or {})
    integration_scripts = workflow_run_scripts(integration)
    assert [script for script in integration_scripts if script == "make test-integration"] == []
    ci = load_workflow("ci.yml")
    assert any(
        step.get("run") == "make test-integration"
        for step in job(ci, "deterministic-integration")["steps"]
    )
    assert any(
        step.get("run") == "make coverage-combine-gate"
        for step in job(ci, "coverage-gate")["steps"]
    )


def test_ci_has_no_pr_side_base_coverage_cache_seed() -> None:
    """A PR must never seed or read the base-SHA cache; ci.yml uses the artifact."""
    integration = read_text(".github/workflows/integration.yml")
    assert "actions/cache/save" not in integration
    assert "actions/cache/restore" not in integration
    assert "MERGECRAFT_COVERAGE_ARTIFACT_EVENT" not in integration
    ci = read_text(".github/workflows/ci.yml")
    assert "MERGECRAFT_COVERAGE_ARTIFACT_EVENT: push" in ci
    assert "MERGECRAFT_COVERAGE_ARTIFACT_STATUS: any" in ci


def test_slim_image_is_built_once_and_reused() -> None:
    doc = load_workflow("ci.yml")
    builders = [
        name
        for name, spec in doc["jobs"].items()
        if any("docker/build-push-action" in str(s.get("uses", "")) for s in spec.get("steps", []))
    ]
    assert builders == ["slim-image"]
    for consumer in ("privilege-root", "image-scan-slim", "action-e2e"):
        assert "slim-image" in as_list(doc["jobs"][consumer]["needs"])
    assert job(doc, "action-e2e")["with"]["image-artifact"] == "mergecraft-slim-image"
    assert job(doc, "image-scan-slim")["with"]["slim-artifact"] == "mergecraft-slim-image"
    tags = _step("ci.yml", "slim-image", "Build slim image once")["with"]["tags"].split()
    assert {"mergecraft:e2e", "mergecraft:lane-a", "mergecraft:scan-slim"} <= set(tags)
    privilege = " ".join(str(s.get("run", "")) for s in _steps("ci.yml", "privilege-root"))
    assert "mergecraft:lane-a" in privilege


def test_e2e_skips_its_own_build_when_given_the_shared_image() -> None:
    steps = _steps("e2e.yml", "e2e-pr")
    build = next(s for s in steps if s.get("name") == "Build production image (PR artifact)")
    assert build["if"] == "inputs.reuse-promotion != true && (inputs.image-artifact == '')"
    load = next(s for s in steps if s.get("name") == "Load shared slim image")
    assert load["if"] == "inputs.reuse-promotion != true && (inputs.image-artifact != '')"
    assert "mergecraft-slim.tar" in load["run"]


def test_docs_only_prs_skip_image_builds_and_scans() -> None:
    doc = load_workflow("ci.yml")
    for name in (
        "slim-image",
        "image-scan-slim",
        "action-e2e",
        "privilege-root",
        "deterministic-integration",
        "eval-gate",
    ):
        condition = doc["jobs"][name]["if"]
        assert "needs.changes.outputs.code == 'true'" in condition, name
        assert "github.event_name != 'pull_request'" in condition, name
    analyzers = doc["jobs"]["image-scan-analyzers"]["if"]
    assert "needs.changes.outputs.code == 'true'" in analyzers
    assert "needs.changes.outputs.analyzers_scan == 'true'" in analyzers


def test_pull_request_image_scan_workflow_trigger_is_gone() -> None:
    """CI calls image-security.yml; a second pull_request trigger would build twice."""
    on = workflow_on(load_workflow("image-security.yml"))
    assert "pull_request" not in on
    assert {"workflow_call", "schedule", "workflow_dispatch"} <= set(on)
    assert "push" not in workflow_on(load_workflow("docker.yml"))


def test_mutation_advisory_is_nightly_only() -> None:
    condition = job(load_workflow("ci.yml"), "mutation-advisory")["if"]
    assert "pull_request" not in condition
    assert "push" not in condition
    assert "schedule" in condition


def test_required_final_gate_does_not_wait_for_image_scans() -> None:
    needs = as_list(job(load_workflow("ci.yml"), "static")["needs"])
    assert {"image-scan-slim", "image-scan-analyzers"}.isdisjoint(set(needs))
    ci = load_workflow("ci.yml")
    for name in ("image-scan-slim", "image-scan-analyzers"):
        assert job(ci, name)["uses"] == "./.github/workflows/image-security.yml"


def test_required_static_job_blocks_on_workflow_lint() -> None:
    step = _step("ci.yml", "static-checks", "Workflow lint (actionlint + zizmor, blocking)")
    assert step["run"] == "make workflow-lint"
    assert not step.get("continue-on-error", False)


@pytest.mark.parametrize(
    "step_name",
    [
        "npm audit (agent-clis lockfile)",
        "Scanner waivers are well-formed and unexpired",
        "Emit semgrep SARIF",
        "Emit trufflehog SARIF",
    ],
)
def test_required_security_job_blocks_on_each_scanner(step_name: str) -> None:
    step = _step("ci.yml", "security", step_name)
    assert not step.get("continue-on-error", False)


def test_semgrep_and_trufflehog_steps_pass_fail_on_findings() -> None:
    for name in ("Emit semgrep SARIF", "Emit trufflehog SARIF"):
        assert "--fail-on-findings" in _step("ci.yml", "security", name)["run"]
    # Evidence uploads still run after a failing scan.
    uploads = [
        step
        for step in _steps("ci.yml", "security")
        if str(step.get("name", "")).startswith("Upload semgrep")
    ]
    assert uploads
    for step in uploads:
        assert "always()" in step["if"]


def test_image_scan_fails_on_unwaived_findings_and_checks_waiver_expiry() -> None:
    steps = _steps("image-security.yml", "scan")
    names = [s.get("name") for s in steps]
    assert names.index("Reject expired scan waivers") < names.index("Scan built image")
    scan = steps[names.index("Scan built image")]
    assert str(scan["with"]["exit-code"]) == "1"
    assert not scan.get("continue-on-error", False)


def test_docs_only_guard_requires_skips_only_for_docs_only_prs() -> None:
    """The static guard: a docs-only PR may skip the image jobs, a code PR may not."""
    import json
    import subprocess

    guard = job(load_workflow("ci.yml"), "static")["steps"][0]["run"]
    needs = as_list(job(load_workflow("ci.yml"), "static")["needs"])

    def run(event: str, code: str, skipped: set[str]) -> int:
        results: dict[str, Any] = {n: {"result": "success"} for n in needs}
        for name in skipped & set(needs):
            results[name] = {"result": "skipped"}
        results["changes"] = {"result": "success", "outputs": {"code": code, "image_only": "false"}}
        return subprocess.run(
            ["bash", "-ec", guard],
            env={**os.environ, "REQUIRED_JOB_RESULTS": json.dumps(results), "EVENT_NAME": event},
            capture_output=True,
            text=True,
            check=False,
        ).returncode

    docs_skips = {
        "eval-gate",
        "privilege-root",
        "deterministic-integration",
        "action-e2e",
        "image-scan-slim",
        "image-scan-analyzers",
    }
    assert run("pull_request", "false", docs_skips) == 0
    assert run("pull_request", "true", docs_skips) == 1
    assert run("push", "false", docs_skips) == 1
    assert run("pull_request", "false", docs_skips | {"toolchain"}) == 1
    assert run("pull_request", "true", set()) == 0


def test_dockerfile_syntax_directive_is_the_first_line() -> None:
    for name in ("Dockerfile", "Dockerfile.analyzers"):
        lines = (REPO_ROOT / "docker" / name).read_text(encoding="utf-8").splitlines()
        assert lines[0].startswith("# syntax=docker/dockerfile:"), name
        assert lines[1].startswith("# SPDX-License-Identifier"), name


def test_dockerignore_is_an_allow_list_covering_every_copy_source() -> None:
    patterns = [
        line.strip()
        for line in read_text(".dockerignore").splitlines()
        if line.strip() and not line.startswith("#")
    ]
    assert patterns[0] == "*"
    allowed = {p.removeprefix("!") for p in patterns if p.startswith("!")}
    missing = [
        (name, source)
        for name in ("Dockerfile", "Dockerfile.analyzers")
        for line in (REPO_ROOT / "docker" / name).read_text(encoding="utf-8").splitlines()
        if line.startswith("COPY ") and "--from=" not in line
        for source in line.split()[1:-1]
        if not any(
            source.removeprefix("./") == a
            or source.removeprefix("./") == a.removesuffix("/**")
            or source.removeprefix("./").startswith(a.removesuffix("/**").rstrip("/") + "/")
            for a in allowed
        )
    ]
    assert not missing, f"{missing[0][0]} COPYs {missing[0][1]}, which .dockerignore drops"


def test_classifier_runs_from_the_base_blob_on_pull_requests() -> None:
    step = _step("classify-pr.yml", "changes", "Docs-only vs code paths")
    assert 'git show "$BASE_SHA:scripts/ci_pr_touches_code.py"' in step["run"]
    assert "python3 -I" in step["run"]
    assert step["env"]["BASE_SHA"] == "${{ github.event.pull_request.base.sha }}"


@pytest.mark.skipif(
    shutil.which("actionlint") is None or shutil.which("zizmor") is None,
    reason="actionlint and zizmor must be installed",
)
def test_seeded_workflow_defects_fail_workflow_lint(tmp_path: Path) -> None:
    """A syntax error (actionlint) and an expression injection (zizmor) each exit non-zero."""
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy(REPO_ROOT / "scripts" / "workflow_lint.sh", scripts / "workflow_lint.sh")
    template = tmp_path / "src/mergecraft/analyzers/catalog"
    template.mkdir(parents=True)
    shutil.copy(_ACTIONLINT_TEMPLATE, template / _ACTIONLINT_TEMPLATE.name)
    (tmp_path / ".github").mkdir()
    shutil.copy(REPO_ROOT / ".github" / "zizmor.yml", tmp_path / ".github" / "zizmor.yml")
    cache = tmp_path / "cache"
    cache.mkdir()
    for tool in ("actionlint", "zizmor"):
        (cache / tool).symlink_to(shutil.which(tool) or "")
    workflows = tmp_path / ".github" / "workflows"
    workflows.mkdir()
    env = {**os.environ, "MERGECRAFT_TOOL_CACHE": str(cache)}

    def lint() -> int:
        return subprocess.run(
            ["bash", str(scripts / "workflow_lint.sh")],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        ).returncode

    clean = (
        "name: t\non: push\npermissions: {}\njobs:\n  a:\n    runs-on: ubuntu-latest\n"
        "    steps:\n      - run: echo ok\n"
    )
    (workflows / "t.yml").write_text(clean, encoding="utf-8")
    assert lint() == 0
    (workflows / "t.yml").write_text(clean.replace("echo ok", "echo ok\n    bad: key"), "utf-8")
    assert lint() != 0
    injected = clean.replace("on: push", "on: pull_request_target").replace(
        "echo ok", "echo ${{ github.event.pull_request.title }}"
    )
    (workflows / "t.yml").write_text(injected, encoding="utf-8")
    assert lint() != 0


_PUBLISHERS = ("ci.yml", "ci-cd.yml", "integration.yml", "e2e.yml", "codeql.yml")


def _uploads_artifact(doc: dict[str, Any]) -> bool:
    return "actions/upload-artifact" in str(doc.get("jobs"))


@pytest.mark.parametrize("workflow", _PUBLISHERS)
def test_main_push_runs_of_artifact_publishers_are_never_cancelled(workflow: str) -> None:
    """A cancelled main run publishes no coverage artifact; a shared group also drops pending runs.

    Non-PR runs must sit in a group of their own (keyed on the SHA) and never cancel;
    PR runs keep one group per ref and cancel superseded pushes.
    """
    group = load_workflow(workflow)["concurrency"]
    key = group["group"]
    assert "github.sha" in key, f"{workflow}: non-PR runs must not share a concurrency group"
    cancel = group["cancel-in-progress"]
    expected_cancel = (
        False if workflow == "ci-cd.yml" else "${{ github.event_name == 'pull_request' }}"
    )
    assert cancel == expected_cancel
    assert workflow == "ci-cd.yml" or (
        "github.event_name == 'pull_request' && github.ref || github.sha" in key
    ), f"{workflow}: PR runs must share a per-ref group and fall back to the SHA"


def test_artifact_publishing_workflows_are_all_covered() -> None:
    cancelling = []
    for path in sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml")):
        doc = load_workflow(path.name)
        triggers = workflow_on(doc)
        if path.name in _PUBLISHERS or "concurrency" not in doc or "push" not in triggers:
            continue  # PR-only workflows have no main push run to cancel
        cancels = str(doc["concurrency"].get("cancel-in-progress"))
        if cancels != "False" and _uploads_artifact(doc):
            cancelling.append(path.name)
    assert cancelling == [], "uploads artifacts under a cancelling group; pin it above"


def test_commit_keyed_image_builds_are_not_cancelled_by_a_newer_merge() -> None:
    """A shared group cancelled queued builds of older merges (run 43027933983, #1363)."""
    ci_cd = load_workflow("ci-cd.yml")
    groups = [
        (name, spec["concurrency"])
        for name, spec in ci_cd["jobs"].items()
        if spec.get("concurrency") is not None
    ]
    assert groups
    for name, group in groups:
        assert group["cancel-in-progress"] is False, name
        assert "github.sha" in group["group"] or name == "promote", name


@pytest.mark.parametrize(
    ("workflow", "job_name"), [("ci.yml", "coverage-gate"), ("ci-cd.yml", "verify")]
)
def test_coverage_jobs_upload_shard_logs_on_failure(workflow: str, job_name: str) -> None:
    step = next(
        s for s in _steps(workflow, job_name) if s.get("name") == "Upload coverage shard logs"
    )
    assert step["if"] == "failure()"
    assert step["with"]["path"] == ".coverage-shards/**/group-*.log"


_MUTABLE_TAGS = (":latest", ":analyzers", ":rc", ":analyzers-rc")


def test_every_mutable_tag_writer_is_serialised_and_guarded_against_stale_commits() -> None:
    """Runs of different commits overlap now, so tags must only move forward, together."""
    ci_cd = load_workflow("ci-cd.yml")
    writers = [
        name
        for name, spec in ci_cd["jobs"].items()
        if any(
            "imagetools create" in str(step.get("run", ""))
            and any(f'{tag}"' in str(step.get("run", "")) for tag in _MUTABLE_TAGS)
            for step in spec.get("steps", [])
        )
    ]
    assert writers == ["promote"], "only promote may write a mutable tag"
    promote = job(ci_cd, "promote")
    assert promote["concurrency"] == {
        "group": "ci-cd-promote-${{ github.ref }}",
        "queue": "max",  # A late older build must leave the pending tip in the queue.
        "cancel-in-progress": False,
    }
    steps = [s for s in promote["steps"] if "imagetools create" in str(s.get("run", ""))]
    assert len(steps) == 2, "one step per channel, each retagging both images"
    for step in steps:
        assert step["env"]["GH_TOKEN"] == "${{ github.token }}"
        run = step["run"]
        assert run.count("imagetools create") == 2, "slim and analyzers move as one step"
        assert "set -euo pipefail" in run
        guard = run.index('"${tip}" != "${BUILT_SHA}"')
        assert guard < run.index("imagetools create"), "tip check precedes any retag"
        assert "Promotion skipped" in run


def _all_step_text(spec: dict[str, Any]) -> str:
    return "\n".join(
        [str(step.get("run", "")) for step in spec.get("steps") or []]
        + [str(step.get("env") or {}) for step in spec.get("steps") or []]
        + [str(step.get("with") or {}) for step in spec.get("steps") or []]
    )


def test_changed_tests_does_not_run_when_the_base_is_main() -> None:
    fast = job(load_workflow("ci.yml"), "changed-tests")
    condition = str(fast.get("if", ""))
    assert "github.event_name == 'pull_request'" in condition
    assert "github.base_ref != 'main'" in condition


def test_pull_request_run_uploads_the_tested_tree_proof() -> None:
    static = job(load_workflow("ci.yml"), "static")
    upload = next(
        step
        for step in static["steps"]
        if str(step.get("uses", "")).startswith("actions/upload-artifact@")
        and (step.get("with") or {}).get("name") == "ci-tree-proof"
    )
    assert "ci-tree-proof.json" in str(upload["with"]["path"])
    text = _all_step_text(static)
    assert 'git rev-parse "HEAD^{tree}"' in text
    assert "needs.test.result" in text
    assert "needs.coverage-gate.result" in text


def test_push_to_main_skips_the_suite_and_reuses_coverage_for_the_same_tree() -> None:
    ci = load_workflow("ci.yml")
    test_job = job(ci, "test")
    test_steps = test_job["steps"]
    test_text = _all_step_text(test_job)
    assert "scripts/ci_tree_reuse.py" in test_text
    assert "actions" in (test_job.get("permissions") or {})
    shard = next(step for step in test_steps if step.get("run") == "make test")
    assert "steps.tree_reuse.outputs.reuse != 'true'" in str(shard.get("if", ""))
    assert any(
        "steps.tree_reuse.outputs.reuse == 'true'" in str(step.get("if", ""))
        and "::notice" in str(step.get("run", ""))
        for step in test_steps
    )

    gate_job = job(ci, "coverage-gate")
    gate_steps = gate_job["steps"]
    gate_text = _all_step_text(gate_job)
    assert "scripts/ci_tree_reuse.py" in gate_text
    gate_run = next(step for step in gate_steps if step.get("run") == "make coverage-combine-gate")
    assert "steps.tree_reuse.outputs.reuse != 'true'" in str(gate_run.get("if", ""))
    assert "mergecraft-coverage-json" in gate_text
    assert "source_run_id" in gate_text
    assert any(
        "steps.tree_reuse.outputs.reuse == 'true'" in str(step.get("if", ""))
        and "::notice" in str(step.get("run", ""))
        for step in gate_steps
    )
    assert any(
        (step.get("with") or {}).get("name") == "mergecraft-coverage-json"
        for step in gate_steps
        if str(step.get("uses", "")).startswith("actions/upload-artifact@")
    )


def test_ci_cd_starts_on_ci_completion_for_a_main_push_instead_of_polling() -> None:
    doc = load_workflow("ci-cd.yml")
    triggers = workflow_on(doc)
    assert isinstance(triggers, dict)
    workflow_run = triggers.get("workflow_run")
    assert isinstance(workflow_run, dict), "ci-cd.yml needs a workflow_run trigger"
    assert as_list(workflow_run.get("workflows")) == ["CI"]
    assert "completed" in as_list(workflow_run.get("types"))
    assert workflow_run.get("branches") == ["main"]
    push = triggers.get("push") or {}
    assert "main" not in as_list(push.get("branches"))
    verify = job(doc, "verify")
    text = _all_step_text(verify) + "\n" + str(verify.get("if", ""))
    unguarded_waits = [
        step
        for step in verify["steps"]
        if "scripts/ci_wait_for_ci_run.sh" in str(step.get("run", ""))
        and "github.ref != 'refs/heads/main'" not in str(step.get("if", ""))
    ]
    assert unguarded_waits == []
    assert "workflow_run.conclusion == 'success'" in text
    assert "workflow_run.event == 'push'" in text
    assert "workflow_run.head_branch == 'main'" in text
