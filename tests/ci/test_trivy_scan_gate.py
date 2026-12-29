"""W3 — blocking image scan on every ref that can publish ``:latest`` (R-F2)."""

from __future__ import annotations

import importlib.util
import re
from datetime import UTC, datetime, timedelta
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, cast

from tests.ci.workflow_support import REPO_ROOT, job, load_workflow, read_text, workflow_on

_CVE = re.compile(r"^CVE-\d{4}-\d+\b", re.MULTILINE)
_EXPIRY = re.compile(r"expir(?:y|es|ation)\s*[:=]\s*(\d{4}-\d{2}-\d{2})", re.IGNORECASE)
_JUSTIFICATION = re.compile(r"justification\s*[:=]\s*\S+", re.IGNORECASE)


def _scan_gate_script() -> str:
    content = read_text(".github/workflows/ci-cd.yml")
    match = re.search(
        r"name:\s*Resolve scan gate.*?run:\s*\|\s*\n(?P<script>.*?)(?:\n      - name:|\n  [a-z])",
        content,
        re.DOTALL,
    )
    assert match is not None, "Resolve scan gate step not found in ci-cd.yml"
    return match.group("script")


def _step(job_dict: dict[str, Any], name: str) -> dict[str, Any]:
    for step in job_dict.get("steps", []):
        if step.get("name") == name:
            return step
    names = [step.get("name") for step in job_dict.get("steps", [])]
    raise AssertionError(f"step {name!r} not found; have {names}")


def test_promote_still_fires_on_main_and_pre_001() -> None:
    """D6 — the promote JOB (build → SBOM → scan → sign → attest) still runs
    for both main and pre-0.0.1, so the scan gate stays blocking on both —
    tighten which mutable TAG each branch gets instead (see
    test_promote_latest_channel_is_main_only), not whether the job fires.
    """
    promote = job(load_workflow("ci-cd.yml"), "promote")
    condition = str(promote.get("if", ""))
    assert "refs/heads/main" in condition
    assert "refs/heads/pre-0.0.1" in condition


def test_promote_latest_channel_is_main_only() -> None:
    """PR #201 — :latest/:analyzers must never come from pre-0.0.1.

    Two unsynchronized pipelines (main's and pre-0.0.1's) racing for the same
    mutable tag meant whichever finished last silently became the public
    production image. pre-0.0.1 gets its own :rc / :analyzers-rc channel
    instead — this pins that split so a regression that re-adds pre-0.0.1 to
    the :latest/:analyzers steps (or drops it from the :rc/:analyzers-rc
    steps) fails loudly.
    """
    promote = job(load_workflow("ci-cd.yml"), "promote")

    main = str(_step(promote, "Promote main digests → :latest and :analyzers").get("if", ""))
    assert "refs/heads/main" in main
    assert "refs/heads/pre-0.0.1" not in main

    rc = str(_step(promote, "Promote pre-0.0.1 digests → :rc and :analyzers-rc").get("if", ""))
    assert "refs/heads/pre-0.0.1" in rc
    assert "refs/heads/main" not in rc


def test_docker_yml_never_pushes_to_the_registry() -> None:
    """PR #201 follow-up (finding 6736461a / 661a2231) — docker.yml must be a
    pure build-and-smoke-test workflow, never a second registry writer, on
    any trigger.

    ci-cd.yml's build-images/promote jobs are the sole publishers of the
    canonical SHA tag and every mutable/channel tag. docker/build-push-action
    adds buildx provenance by default, so two independent builds of the same
    commit are not guaranteed the same digest — a second pusher here could
    silently replace the SHA tag ci-cd.yml's sbom-scan/sign-attest jobs pull
    BY NAME (not by the digest build-images actually captured), between two
    workflows with no ordering guarantee (separate concurrency groups).
    """
    doc = load_workflow("docker.yml")
    permissions = doc.get("permissions") or {}
    assert "packages" not in permissions, (
        "docker.yml must not declare packages: write — it never pushes"
    )

    build = job(doc, "build")
    for step_name in ("Build slim", "Build analyzers"):
        step = _step(build, step_name)
        with_block = step.get("with") or {}
        assert with_block.get("push") is False, f"{step_name!r} must set push: false"
        tags = str(with_block.get("tags", ""))
        assert "ghcr.io" not in tags, f"{step_name!r} still tags for the registry: {tags!r}"


def test_scan_gate_blocks_every_ref_that_can_publish() -> None:
    """D6 — ``exit_code=1`` unconditional, or the blocking set includes main + pre-0.0.1."""
    script = _scan_gate_script()
    unconditional = "exit_code=1" in script and "exit_code=0" not in script
    includes_promoting_branches = (
        "refs/heads/main" in script and "refs/heads/pre-0.0.1" in script and "exit_code=1" in script
    )
    assert unconditional or includes_promoting_branches, (
        "scan gate is still advisory on promoting refs (R-F2):\n" + script
    )


def test_trivyignore_exists_with_required_header_schema() -> None:
    """D7 — checked-in ``.trivyignore`` requires CVE + justification + expiry per entry."""
    path = REPO_ROOT / ".trivyignore"
    assert path.is_file(), ".trivyignore missing (D7)"
    text = path.read_text(encoding="utf-8")
    assert "justification" in text.lower(), ".trivyignore header must document justification"
    assert "expir" in text.lower(), ".trivyignore header must document expiry"
    prev_end = 0
    problems: list[str] = []
    for match in _CVE.finditer(text):
        window = text[prev_end : match.end()]
        prev_end = match.end()
        cve = match.group(0)
        if not _JUSTIFICATION.search(window):
            problems.append(f"{cve} missing justification")
        if not _EXPIRY.search(window):
            problems.append(f"{cve} missing expiry date")
    assert not problems, problems[0]


def _load_expiry_checker() -> Any:
    path = REPO_ROOT / "scripts" / "check_trivyignore_expiry.py"
    assert path.is_file(), "scripts/check_trivyignore_expiry.py missing (D7 expiry checker)"
    spec = importlib.util.spec_from_file_location("check_trivyignore_expiry", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_expiry_checker_fails_on_past_dated_entry(tmp_path: Path) -> None:
    """Guard-deletion: a past-dated ``.trivyignore`` entry must fail the checker."""
    module = _load_expiry_checker()
    stale = tmp_path / ".trivyignore"
    stale.write_text(
        "# justification: fixture for expiry-guard test\n# expiry: 2000-01-01\nCVE-1999-0001\n",
        encoding="utf-8",
    )
    check: Any = getattr(module, "check_trivyignore", None) or getattr(module, "main", None)
    assert callable(check), "expiry checker must export check_trivyignore or main"
    rc = (
        int(cast("Any", check([str(stale)])))
        if check.__name__ == "main"
        else int(cast("Any", check(stale)))
    )
    assert rc != 0, "past-dated .trivyignore entry was accepted (expiry guard deleted?)"


def test_expiry_checker_accepts_future_dated_entry(tmp_path: Path) -> None:
    """Happy path: a future expiry is not an error."""
    module = _load_expiry_checker()
    today = datetime.now(tz=UTC).date()
    future = (today + timedelta(days=365)).isoformat()
    fresh = tmp_path / ".trivyignore"
    fresh.write_text(
        f"# justification: still investigating upstream\n# expiry: {future}\nCVE-2099-0001\n",
        encoding="utf-8",
    )
    check: Any = getattr(module, "check_trivyignore", None) or getattr(module, "main", None)
    assert callable(check)
    rc = (
        int(cast("Any", check([str(fresh)])))
        if check.__name__ == "main"
        else int(cast("Any", check(fresh)))
    )
    assert rc == 0


def _run_expiry_checker(module: Any, path: Path) -> int:
    check: Any = getattr(module, "check_trivyignore", None) or getattr(module, "main", None)
    assert callable(check), "expiry checker must export check_trivyignore or main"
    return (
        int(cast("Any", check([str(path)])))
        if check.__name__ == "main"
        else int(cast("Any", check(path)))
    )


def test_trivyignore_schema_rejects_entry_without_justification_or_expiry(tmp_path: Path) -> None:
    """Edge: a bare CVE line without justification + expiry is invalid."""
    module = _load_expiry_checker()
    bare = tmp_path / ".trivyignore"
    bare.write_text("CVE-2024-0001\n", encoding="utf-8")
    assert _run_expiry_checker(module, bare) != 0


def test_expiry_checker_rejects_bare_cve_after_documented_neighbor(tmp_path: Path) -> None:
    """A fully documented CVE must not lend justification/expiry to the next line."""
    module = _load_expiry_checker()
    today = datetime.now(tz=UTC).date()
    future = (today + timedelta(days=365)).isoformat()
    adjacent = tmp_path / ".trivyignore"
    adjacent.write_text(
        f"# justification: acceptable, mitigated by X\n# expiry: {future}\n"
        "CVE-2026-0001\nCVE-2026-0002\n",
        encoding="utf-8",
    )
    assert _run_expiry_checker(module, adjacent) != 0


def test_expiry_checker_accepts_two_separately_documented_entries(tmp_path: Path) -> None:
    """Each CVE with its own comment block still passes."""
    module = _load_expiry_checker()
    today = datetime.now(tz=UTC).date()
    future = (today + timedelta(days=365)).isoformat()
    paired = tmp_path / ".trivyignore"
    paired.write_text(
        f"# justification: first finding, mitigated by X\n# expiry: {future}\n"
        "CVE-2026-0001\n"
        f"# justification: second finding, mitigated by Y\n# expiry: {future}\n"
        "CVE-2026-0002\n",
        encoding="utf-8",
    )
    assert _run_expiry_checker(module, paired) == 0


def test_waiver_docs_exist() -> None:
    """Operators must have a documented path to waive a finding (D7)."""
    supply = REPO_ROOT / "docs" / "supply-chain.md"
    contributing = REPO_ROOT / ".github" / "CONTRIBUTING.md"
    text = (
        supply.read_text(encoding="utf-8")
        if supply.is_file()
        else contributing.read_text(encoding="utf-8")
    )
    assert re.search(r"trivyignore|waiv", text, re.IGNORECASE), (
        "neither docs/supply-chain.md nor a CONTRIBUTING.md waiver section exists"
    )


def test_release_scans_both_images_and_retains_attribution_after_findings() -> None:
    """A slim failure must not hide the analyzer scan or its package/layer evidence."""
    doc = load_workflow("ci-cd.yml")
    scan = job(doc, "sbom-scan")
    assert scan["strategy"]["fail-fast"] is False
    assert not scan.get("continue-on-error", False)
    rows = scan["strategy"]["matrix"]["include"]
    assert {row["image"]: row["ref"] for row in rows} == {
        "slim": "${{ needs.build-images.outputs.slim_ref }}",
        "analyzers": "${{ needs.build-images.outputs.analyzers_ref }}",
    }
    assert len(rows) == 2
    step = _step(scan, "Trivy scan")
    assert not step.get("continue-on-error", False)
    assert step["if"] == "success() || failure()"
    assert step["with"]["image-ref"] == "${{ matrix.ref }}"
    assert step["with"]["format"] == "json"
    assert step["with"]["exit-code"] == "${{ steps.gate.outputs.exit_code }}"
    upload = _step(scan, "Upload SBOM + scan reports")
    assert upload["if"] == "always()"
    signing = job(doc, "sign-attest")
    assert "sbom-scan" in signing["needs"]
    download = _step(signing, "Download SBOM + scan reports")["with"]
    assert download["merge-multiple"] is True
    artifact_names = set()
    for image in ("slim", "analyzers"):
        assert step["with"]["output"].replace("${{ matrix.image }}", image) == f"trivy-{image}.json"
        artifact = upload["with"]["name"].replace("${{ matrix.image }}", image)
        assert fnmatchcase(artifact, download["pattern"])
        artifact_names.add(artifact)
        paths = upload["with"]["path"].replace("${{ matrix.image }}", image).splitlines()
        sbom = _step(scan, "SBOM (syft via anchore/sbom-action)")["with"]
        assert sbom["image"] == "${{ matrix.ref }}"
        sbom_path = sbom["output-file"].replace("${{ matrix.image }}", image)
        assert sbom_path in paths
        assert _step(signing, f"Attest SBOM ({image})")["with"]["sbom-path"] == (
            f"{download['path']}/{sbom_path}"
        )
        for extension in ("json", "sarif"):
            assert f"trivy-{image}.{extension}" in paths
    assert len(artifact_names) == 2, "matrix uploads must not collide"


def test_pr_image_scan_has_no_release_authority_and_is_blocking() -> None:
    """Untrusted PR image builds cannot publish; both images keep a hard gate.

    CI calls image-security.yml for both images. The slim scan runs on every code PR;
    the analyzers scan is path-gated via ``changes`` so unrelated PRs skip its build.
    """
    doc = load_workflow("image-security.yml")
    trigger = workflow_on(doc)
    assert "pull_request" not in trigger, "CI calls this workflow; a second trigger builds twice"
    assert {"workflow_call", "schedule", "workflow_dispatch"} <= set(trigger)
    assert doc["permissions"] == {"contents": "read"}
    scan = job(doc, "scan")
    assert scan["permissions"] == {"contents": "read"}
    assert scan["strategy"]["fail-fast"] is False
    assert '"slim","analyzers"' in scan["strategy"]["matrix"]["image"]
    build = _step(scan, "Build without publishing")
    assert build["with"].get("push", False) is False
    assert "ghcr.io" not in build["with"]["tags"]
    check = _step(scan, "Scan built image")
    assert str(check["with"]["exit-code"]) == "1"
    assert check["with"]["severity"] == "CRITICAL,HIGH"
    assert not check.get("continue-on-error", False)
    checked_steps = list(scan["steps"])
    assert checked_steps
    assert not any("login-action" in step.get("uses", "") for step in checked_steps)
    ci = load_workflow("ci.yml")
    assert {job(ci, n)["with"]["image"] for n in ("image-scan-slim", "image-scan-analyzers")} == {
        "slim",
        "analyzers",
    }
    for name in ("image-scan-slim", "image-scan-analyzers"):
        assert job(ci, name)["uses"] == "./.github/workflows/image-security.yml"
    assert "analyzers_scan" in job(ci, "image-scan-analyzers")["if"]


def test_required_static_gate_does_not_need_the_scan_jobs_which_still_fail_high_critical() -> None:
    ci = load_workflow("ci.yml")
    static = job(ci, "static")
    static_needs = static.get("needs")
    need_values = static_needs if isinstance(static_needs, list) else [static_needs]
    needs = {str(n) for n in need_values if n}
    assert {"image-scan-slim", "image-scan-analyzers"}.isdisjoint(needs)
    assert str(job(ci, "image-scan-slim").get("uses")) == "./.github/workflows/image-security.yml"
    assert (
        str(job(ci, "image-scan-analyzers").get("uses")) == "./.github/workflows/image-security.yml"
    )
    scan = _step(job(load_workflow("image-security.yml"), "scan"), "Scan built image")
    assert str(scan["with"]["exit-code"]) == "1"
    assert scan["with"]["severity"] == "CRITICAL,HIGH"
    assert not scan.get("continue-on-error", False)
