"""A push to ``main`` repeats no check the promotion already passed for the same tree."""

from __future__ import annotations

import importlib
import io
import json
import os
import subprocess
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import pytest

from tests.ci.workflow_support import REPO_ROOT, as_list, job, load_workflow

_REPO: Final = "alexhawat/mergeCraft"
_TREE: Final = "1" * 40
_MUTATION: Final = "Mutation (approval gate py3.14)"
_NOT_NEEDED: Final = "Skipped (no approval-gate surface touched)"
_LEGS: Final = {
    "static_311": ("Static checks (py3.11)", "Static, typecheck, build tier"),
    "static_314": ("Static checks (py3.14)", "Static, typecheck, build tier"),
    "integration_311": ("Required integration (py3.11)", "Keyless integration acceptance"),
    "integration_314": ("Required integration (py3.14)", "Keyless integration acceptance"),
}


def _module(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.syspath_prepend(str(REPO_ROOT / "scripts"))
    return importlib.import_module("ci_tree_reuse")


def _job(name: str, steps: dict[str, str], conclusion: str = "success") -> dict[str, Any]:
    return {
        "name": name,
        "conclusion": conclusion,
        "steps": [{"name": step, "conclusion": result} for step, result in steps.items()],
    }


def _reusable(monkeypatch: pytest.MonkeyPatch, *jobs: dict[str, Any]) -> set[str]:
    found: set[str] = _module(monkeypatch).reusable_jobs(list(jobs), datetime.now(UTC))
    return found


def test_a_mutation_run_that_was_not_needed_is_a_verdict(monkeypatch: pytest.MonkeyPatch) -> None:
    steps = {_NOT_NEEDED: "success", "Approval-gate mutation run": "skipped"}
    assert _reusable(monkeypatch, _job(_MUTATION, steps)) == {"mutation"}


@pytest.mark.parametrize(
    "candidate",
    [
        _job(_MUTATION, {_NOT_NEEDED: "skipped", "Approval-gate mutation run": "skipped"}),
        _job(_MUTATION, {"Approval-gate mutation run": "skipped"}),
        _job(_MUTATION, {_NOT_NEEDED: "success"}),
        _job(_MUTATION, {_NOT_NEEDED: "success", "Approval-gate mutation run": "failure"}),
        _job(
            _MUTATION,
            {_NOT_NEEDED: "success", "Approval-gate mutation run": "skipped"},
            "failure",
        ),
    ],
    ids=["no-verdict", "no-notice", "no-work-step", "failed-work", "failed-job"],
)
def test_an_incomplete_mutation_job_is_no_verdict(
    monkeypatch: pytest.MonkeyPatch, candidate: dict[str, Any]
) -> None:
    assert _reusable(monkeypatch, candidate) == set()


@pytest.mark.parametrize("key", sorted(_LEGS))
def test_a_static_or_integration_leg_is_reusable_only_when_its_work_ran(
    monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    name, work = _LEGS[key]
    assert _reusable(monkeypatch, _job(name, {work: "success"})) == {key}
    assert _reusable(monkeypatch, _job(name, {work: "skipped"})) == set()
    assert _reusable(monkeypatch, _job(name, {work: "success"}, "failure")) == set()


@pytest.mark.parametrize("output", ["static", "integration"])
def test_both_interpreter_legs_are_needed_for_reuse(output: str) -> None:
    outputs = job(load_workflow("ci.yml"), "verify-rules")["outputs"]
    promotion = "steps.promotion.outputs"
    assert outputs.get(output) == (
        f"${{{{ {promotion}.{output}_311 == 'true' && {promotion}.{output}_314 == 'true' }}}}"
    )


def test_the_job_and_step_names_match_the_workflow(monkeypatch: pytest.MonkeyPatch) -> None:
    jobs = load_workflow("ci.yml")["jobs"]
    legs = {
        (str(spec.get("name")).replace("${{ matrix.python }}", python), step.get("name"))
        for spec in jobs.values()
        for step in spec.get("steps") or []
        for python in ("3.11", "3.14")
    }
    module = _module(monkeypatch)
    known = {key: pair for key, pair in module.JOB_STEPS.items() if " / " not in pair[0]}
    assert {key: pair for key, pair in known.items() if pair not in legs} == {}
    assert set(_LEGS) <= set(known)
    assert (_MUTATION, _NOT_NEEDED) in legs


@pytest.mark.parametrize("job_id", ["static-checks", "deterministic-integration"])
def test_a_reused_job_skips_work_via_tree_reuse(job_id: str) -> None:
    spec = job(load_workflow("ci.yml"), job_id)
    text = json.dumps(spec)
    assert "scripts/ci_tree_reuse.py" in text
    assert "verify-rules.outputs" not in str(spec.get("if", ""))


@pytest.mark.parametrize("job_id", ["security", "privilege-root"])
def test_the_audit_and_the_root_proofs_are_not_reused(job_id: str) -> None:
    assert "verify-rules.outputs" not in json.dumps(job(load_workflow("ci.yml"), job_id))


_REUSED: Final = {"static-checks": "static", "deterministic-integration": "integration"}


def _gate(event: str, job_name: str, job_result: str, outputs: dict[str, str]) -> int:
    spec = job(load_workflow("ci.yml"), "static")
    results: dict[str, Any] = {name: {"result": "success"} for name in as_list(spec["needs"])}
    results["changes"]["outputs"] = {"code": "true", "image_only": "false"}
    results["verify-rules"]["outputs"] = outputs
    results[job_name]["result"] = job_result
    return subprocess.run(
        ["bash", "-ec", spec["steps"][0]["run"]],
        env={
            "PATH": os.environ["PATH"],
            "REQUIRED_JOB_RESULTS": json.dumps(results),
            "EVENT_NAME": event,
        },
        check=False,
        capture_output=True,
    ).returncode


@pytest.mark.parametrize("job_id", sorted(_REUSED))
def test_the_final_gate_accepts_a_skip_only_with_the_promotion_result(job_id: str) -> None:
    output = _REUSED[job_id]
    assert _gate("push", job_id, "skipped", {output: "true"}) == 0
    assert _gate("push", job_id, "success", {output: "true"}) == 0
    assert _gate("push", job_id, "skipped", {output: "false"}) == 1
    assert _gate("push", job_id, "skipped", {}) == 1
    assert _gate("pull_request", job_id, "skipped", {output: "true"}) == 1
    assert _gate("merge_group", job_id, "skipped", {output: "true"}) == 1


def test_the_final_gate_accepts_no_other_skip_on_a_push() -> None:
    everything = {"static": "true", "integration": "true", "mutation": "true", "slim": "true"}
    needs = as_list(job(load_workflow("ci.yml"), "static")["needs"])
    accepted = {name for name in needs if _gate("push", name, "skipped", everything) == 0}
    assert accepted <= set(_REUSED)


def test_static_checks_code_steps_skip_when_tree_is_reused() -> None:
    spec = job(load_workflow("ci.yml"), "static-checks")
    work = [
        step
        for step in spec["steps"]
        if str(step.get("run", "")).startswith("make ")
        and step.get("name") not in {"Docs-check (docs-only PRs)", "Hygiene check (docs-only PRs)"}
    ]
    assert work, "static-checks must run make targets for code PRs"
    unguarded = [
        step.get("name")
        for step in work
        if "steps.tree_reuse.outputs.reuse != 'true'" not in str(step.get("if", ""))
    ]
    assert unguarded == []


def _lookup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runs: list[dict[str, Any]]
) -> tuple[dict[str, str], str]:
    """Run the ``--jobs`` lookup and return its outputs and its summary text."""
    summary = tmp_path / "summary.md"
    summary.touch()
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as handle:
        proof = {"tree": _TREE, "unit": "success", "coverage": "success"}
        handle.writestr("ci-tree-proof.json", json.dumps(proof))
    jobs = [_job(name, {work: "success"}) for name, work in _LEGS.values()]

    def fetch_json(path: str) -> Any:
        if "/artifacts" in path:
            names = ("ci-tree-proof", "mergecraft-coverage-json")
            return {"artifacts": [{"id": 1, "name": n, "expired": False} for n in names]}
        if "/jobs" in path:
            return {"total_count": len(jobs), "jobs": jobs}
        return {"workflow_runs": runs}

    output = tmp_path / "output"
    arguments = ["--jobs", "--tree", _TREE, "--repo", _REPO, "--output", str(output)]
    assert (
        _module(monkeypatch).main(
            arguments, fetch_json=fetch_json, fetch_bytes=lambda _path: archive.getvalue()
        )
        == 0
    )
    lines = output.read_text(encoding="utf-8").splitlines()
    return dict(line.split("=", 1) for line in lines), summary.read_text(encoding="utf-8")


_PROMOTION: Final[dict[str, Any]] = {
    "id": 42,
    "event": "pull_request",
    "status": "completed",
    "conclusion": "success",
    "head_branch": "test",
    "path": ".github/workflows/ci.yml",
    "head_repository": {"full_name": _REPO},
    "repository": {"full_name": _REPO},
}


def test_the_summary_names_the_run_and_the_reused_jobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outputs, summary = _lookup(tmp_path, monkeypatch, [_PROMOTION])
    assert {key: outputs.get(key) for key in _LEGS} == dict.fromkeys(_LEGS, "true")
    assert "42" in summary
    assert "static_311" in summary


def test_the_summary_says_why_everything_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outputs, summary = _lookup(tmp_path, monkeypatch, [])
    assert outputs["reuse"] == "false"
    assert set(outputs) == {"reuse", "source_run_id", "reason"}
    assert outputs["reason"] in summary
    assert "every job runs" in summary
