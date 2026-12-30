"""Push-to-main tree reuse: only a successful promotion run for the same tree, owned by this repo."""

from __future__ import annotations

import importlib
import io
import json
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

from tests.ci.workflow_support import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts" / "ci_tree_reuse.py"
REPO = "alexhawat/mergeCraft"
TREE = "1111111111111111111111111111111111111111"


def _load_module() -> Any:
    assert SCRIPT.is_file(), f"{SCRIPT.relative_to(REPO_ROOT)} is missing"
    if str(REPO_ROOT / "scripts") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
    return importlib.import_module("ci_tree_reuse")


def _run(
    tree: str,
    runs: list[dict[str, Any]],
    proofs: dict[int, bytes] | None = None,
    *,
    coverage_artifact: bool = True,
    error: Exception | None = None,
) -> tuple[int, dict[str, str], str]:
    module = _load_module()
    proofs = proofs or {}
    fetched: list[str] = []

    def fetch_json(path: str) -> Any:
        fetched.append(path)
        if error is not None:
            raise error
        if path.endswith(
            "/actions/runs?event=pull_request&status=success&branch=test&per_page=100"
        ):
            return {"workflow_runs": runs}
        for run in runs:
            run_id = int(run["id"])
            if path == f"repos/{REPO}/actions/runs/{run_id}/artifacts?per_page=100":
                artifacts = [
                    {
                        "id": run_id * 10,
                        "name": "ci-tree-proof",
                        "expired": False,
                    }
                ]
                if coverage_artifact:
                    artifacts.append(
                        {
                            "id": run_id * 100,
                            "name": "mergecraft-coverage-json",
                            "expired": False,
                        }
                    )
                return {"artifacts": artifacts}
        raise KeyError(path)

    def fetch_bytes(path: str) -> bytes:
        fetched.append(path)
        if error is not None:
            raise error
        for run in runs:
            run_id = int(run["id"])
            if path == f"repos/{REPO}/actions/artifacts/{run_id * 10}/zip":
                if run_id in proofs:
                    return proofs[run_id]
                raise KeyError(path)
        raise KeyError(path)

    output = Path.cwd() / "github-output"
    if output.exists():
        output.unlink()
    code = module.main(
        [
            "--tree",
            tree,
            "--repo",
            REPO,
            "--output",
            str(output),
        ],
        fetch_json=fetch_json,
        fetch_bytes=fetch_bytes,
    )
    lines = dict(
        line.split("=", 1)
        for line in output.read_text(encoding="utf-8").splitlines()
        if "=" in line
    )
    return code, lines, "\n".join(fetched)


def _zip_proof(payload: dict[str, Any]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("ci-tree-proof.json", json.dumps(payload))
    return buffer.getvalue()


def _run_row(**overrides: Any) -> dict[str, Any]:
    run: dict[str, Any] = {
        "id": 42,
        "event": "pull_request",
        "status": "completed",
        "conclusion": "success",
        "head_branch": "test",
        "path": ".github/workflows/ci.yml",
        "head_repository": {"full_name": REPO},
        "repository": {"full_name": REPO},
    }
    run.update(overrides)
    return run


def _proof(tree: str = TREE, **overrides: Any) -> bytes:
    payload = {"tree": tree, "unit": "success", "coverage": "success"}
    payload.update(overrides)
    return _zip_proof(payload)


def test_same_tree_successful_promotion_run_is_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    code, lines, fetched = _run(TREE, [_run_row()], {42: _proof()})
    assert code == 0
    assert lines["reuse"] == "true"
    assert lines["source_run_id"] == "42"
    assert f"actions/runs/{42}/artifacts" in fetched


@pytest.mark.parametrize(
    "override",
    [
        {"head_branch": "feature"},
        {"conclusion": "failure"},
        {"status": "in_progress"},
        {"event": "push"},
        {"event": "schedule"},
        {"event": "workflow_dispatch"},
        {"path": ".github/workflows/ci-test.yml"},
        {"head_repository": {"full_name": "someone/mergeCraft"}},
        {"head_repository": None},
    ],
    ids=[
        "head-branch",
        "conclusion",
        "in-progress",
        "event",
        "nightly",
        "manual",
        "workflow",
        "fork",
        "missing-repository",
    ],
)
def test_only_an_own_successful_test_promotion_run_is_reused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    override: dict[str, Any],
) -> None:
    monkeypatch.chdir(tmp_path)
    code, lines, fetched = _run(TREE, [_run_row(**override)], {42: _proof()})
    assert code == 0
    assert lines["reuse"] == "false"
    assert f"actions/runs/{42}/artifacts" not in fetched


def test_a_different_tree_is_not_reused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    code, lines, _fetched = _run(
        TREE, [_run_row()], {42: _proof("2222222222222222222222222222222222222222")}
    )
    assert code == 0
    assert lines["reuse"] == "false"


@pytest.mark.parametrize(
    "proof",
    [
        b"not a zip",
        _zip_proof({"tree": TREE, "unit": "failure", "coverage": "success"}),
        _zip_proof({"tree": TREE, "unit": "success", "coverage": "skipped"}),
        _zip_proof({"tree": 123}),
    ],
)
def test_unreadable_or_unsuccessful_proof_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, proof: bytes
) -> None:
    monkeypatch.chdir(tmp_path)
    code, lines, _fetched = _run(TREE, [_run_row()], {42: proof})
    assert code == 0
    assert lines["reuse"] == "false"


def test_unreadable_api_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    code, lines, _fetched = _run(TREE, [_run_row()], {42: _proof()}, error=RuntimeError("HTTP 500"))
    assert code == 0
    assert lines["reuse"] == "false"
    assert "reason" in lines


def test_no_runs_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    code, lines, _fetched = _run(TREE, [])
    assert code == 0
    assert lines["reuse"] == "false"


def test_missing_coverage_artifact_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    code, lines, _fetched = _run(TREE, [_run_row()], {42: _proof()}, coverage_artifact=False)
    assert code == 0
    assert lines["reuse"] == "false"


def test_tree_proof_is_not_uploaded_for_a_docs_only_promotion() -> None:
    from tests.ci.workflow_support import job, load_workflow

    static = job(load_workflow("ci.yml"), "static")
    proof_steps = [
        step
        for step in static["steps"]
        if step.get("name") in {"Write tested tree proof", "Upload tested tree proof"}
    ]
    assert len(proof_steps) == 2
    missing_guard = [
        step.get("name")
        for step in proof_steps
        if "needs.changes.outputs.code == 'true'" not in str(step.get("if", ""))
    ]
    assert missing_guard == []


def test_workflow_contract_uploads_and_reuses_the_proof() -> None:
    from tests.ci.workflow_support import as_list, job, load_workflow

    ci = load_workflow("ci.yml")
    static = job(ci, "static")
    uploads = [
        step
        for step in static["steps"]
        if str(step.get("uses", "")).startswith("actions/upload-artifact@")
        and (step.get("with") or {}).get("name") == "ci-tree-proof"
    ]
    assert uploads, "static must upload the ci-tree-proof artifact on a PR into main"
    assert "ci-tree-proof.json" in str(uploads[0]["with"]["path"])

    tree_reuse_jobs = [
        job_id
        for job_id, spec in (ci.get("jobs") or {}).items()
        if "scripts/ci_tree_reuse.py" in json.dumps(spec)
    ]
    assert tree_reuse_jobs, "ci.yml must call ci_tree_reuse.py somewhere"
    for job_id in tree_reuse_jobs:
        spec = job(ci, job_id)
        perms = spec.get("permissions") or {}
        assert perms.get("actions") == "read", f"{job_id} needs actions: read"
    assert "changed-tests" in (ci.get("jobs") or {})
    assert "github.base_ref != 'main'" in str(job(ci, "changed-tests").get("if", ""))
    assert "changed-tests" not in as_list(static.get("needs"))


@pytest.mark.parametrize("key", ["slim", "e2e", "scan_slim", "scan_analyzers", "mutation"])
def test_individual_promotion_job_proof(key: str) -> None:
    from datetime import UTC, datetime, timedelta

    module = _load_module()
    now = datetime.now(UTC)
    name, work = module.JOB_STEPS[key]
    step = {"name": work, "conclusion": "success", "completed_at": now.isoformat()}
    job = {"name": name, "conclusion": "success", "steps": [step]}
    assert module.reusable_jobs([job], now) == {key}
    assert not module.reusable_jobs([{**job, "conclusion": "failure"}], now)
    assert not module.reusable_jobs([{**job, "steps": []}], now)
    assert not module.reusable_jobs([{**job, "name": "other"}], now)
    step["conclusion"] = "skipped"
    assert not module.reusable_jobs([job], now)
    step["conclusion"] = "success"
    expected = set() if key.startswith("scan_") else {key}
    assert module.reusable_jobs([job], now + timedelta(hours=25)) == expected
    step.pop("completed_at")
    assert module.reusable_jobs([job], now) == expected


@pytest.mark.parametrize("key", ["sbom-scan", "sign-attest", "verify-images"])
def test_published_images_keep_independent_verification(key: str) -> None:
    from tests.ci.workflow_support import job, load_workflow

    release = load_workflow("ci-cd.yml")
    spec = job(release, key)
    assert "ci_tree_reuse" not in str(spec)
    assert "reuse-promotion" not in str(spec)
    assert "tree_reuse" not in str(spec.get("if"))
    assert "sbom-scan" in job(release, "sign-attest")["needs"]
    assert "sign-attest" in job(release, "verify-images")["needs"]
    assert any(
        "trivy-action" in step.get("uses", "") for step in job(release, "sbom-scan")["steps"]
    )
