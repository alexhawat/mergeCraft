"""Plan W7/W8 - supply-chain static assertions (``#1``, ``#2``, ``#22``-``#25``, ``#28``).

Lightweight file-content tests for the parts of the supply-chain waves that
pytest can see without building images:

- W7.1: base images pinned by digest in both Dockerfiles.
- W7.2: no ``curl … | bash`` installer pipes (NodeSource) in either docker/Dockerfile.
- W7.3: the ``gh`` CLI install is pinned (no floating apt-from-vendor-repo).
- W7.4: agent CLIs come from a committed lockfile (``docker/agent-clis/``),
  not a floating ``npm install -g``.
- W7.5: Dependabot covers the ``npm`` ecosystem for the lockfile directory.
- W8.1: reusable release workflows are pinned to commit SHAs, not ``@v2``.
- W8.2: no blanket ``secrets: inherit``; every job declares ``permissions:``.
- W8.4/W8.5: the release pipeline produces SBOM + scan + signature/attestation.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from scripts.check_hook_pins import TRACKED_HOOKS
from scripts.workflow_yaml import load_workflow_file

from mergecraft.config.yaml_unique import safe_load_unique

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DOCKERFILES = ["docker/Dockerfile", "docker/Dockerfile.analyzers"]
_WORKFLOWS = _REPO_ROOT / ".github" / "workflows"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


@pytest.mark.parametrize("dockerfile", _DOCKERFILES)
def test_base_images_pinned_by_digest(dockerfile: str) -> None:
    """W7.1 — ``FROM`` lines must carry an immutable ``@sha256:`` digest."""
    content = _read(_REPO_ROOT / dockerfile)
    from_lines = [ln for ln in content.splitlines() if ln.strip().upper().startswith("FROM ")]
    assert from_lines, f"{dockerfile}: no FROM lines"
    for line in from_lines:
        assert "@sha256:" in line, f"{dockerfile}: unpinned base image: {line.strip()}"


@pytest.mark.parametrize("dockerfile", _DOCKERFILES)
def test_uv_installer_pinned(dockerfile: str) -> None:
    """W7.1 — the ``uv`` bootstrap image must be pinned, not ``:latest``."""
    content = _read(_REPO_ROOT / dockerfile)
    uv_lines = [ln for ln in content.splitlines() if "astral-sh/uv" in ln]
    assert uv_lines, f"{dockerfile}: no uv bootstrap found"
    for line in uv_lines:
        assert "@sha256:" in line or re.search(r"astral-sh/uv:\d", line), (
            f"{dockerfile}: uv not pinned: {line.strip()}"
        )
        assert ":latest" not in line, f"{dockerfile}: uv floats on :latest"


@pytest.mark.parametrize("dockerfile", _DOCKERFILES)
def test_no_curl_pipe_bash(dockerfile: str) -> None:
    """W7.2 — installer scripts must not stream from the network into a shell."""
    content = _read(_REPO_ROOT / dockerfile)
    offenders = [
        ln.strip()
        for ln in content.splitlines()
        if re.search(r"(curl|wget)\b[^#\n]*\|\s*(sudo\s+)?(ba)?sh", ln)
    ]
    assert not offenders, f"{dockerfile}: curl|bash installer(s): {offenders}"


@pytest.mark.parametrize("dockerfile", _DOCKERFILES)
def test_gh_install_is_pinned(dockerfile: str) -> None:
    """W7.3 — ``gh`` must come from a pinned ``.deb`` + SHA256, not a floating repo."""
    content = _read(_REPO_ROOT / dockerfile)
    assert "gh" in content, f"{dockerfile}: gh not installed?"
    floating = "cli.github.com/packages stable main" in content
    assert not floating, f"{dockerfile}: gh tracks the floating vendor apt repo"


def test_agent_clis_come_from_lockfile() -> None:
    """W7.4 — agent CLIs install via ``npm ci`` from ``docker/agent-clis/``."""
    pkg = _REPO_ROOT / "docker" / "agent-clis" / "package.json"
    lock = _REPO_ROOT / "docker" / "agent-clis" / "package-lock.json"
    assert pkg.is_file(), "docker/agent-clis/package.json missing"
    assert lock.is_file(), "docker/agent-clis/package-lock.json missing"
    assert _DOCKERFILES
    for dockerfile in _DOCKERFILES:
        content = _read(_REPO_ROOT / dockerfile)
        assert "npm ci" in content, f"{dockerfile}: agent CLIs not installed via npm ci"
        assert not re.search(r"npm install -g [^&]*claude-code", content), (
            f"{dockerfile}: floating 'npm install -g' for agent CLIs remains"
        )


def test_dependabot_covers_agent_clis() -> None:
    """W7.5 — Dependabot must be able to bump every pinned artifact."""
    config = safe_load_unique(_read(_REPO_ROOT / ".github" / "dependabot.yml"))
    assert isinstance(config, dict)
    ecosystems = [
        (entry.get("package-ecosystem"), entry.get("directory"))
        for entry in config.get("updates", [])
    ]
    assert ("npm", "/docker/agent-clis") in ecosystems, (
        f"dependabot cannot bump the agent CLI lockfile: {ecosystems}"
    )


_BOT_GUARD = "github.event.pull_request.user.login != 'dependabot[bot]'"


def _dependabot_updates() -> list[dict[str, Any]]:
    config = safe_load_unique(_read(_REPO_ROOT / ".github" / "dependabot.yml"))
    assert isinstance(config, dict)
    updates: list[dict[str, Any]] = config.get("updates", [])
    assert updates, "dependabot.yml declares no updates"
    return updates


def test_dependabot_groups_batch_patch_and_minor() -> None:
    """Every ecosystem batches patch+minor into one version-update group.

    Ungrouped, a weekly cycle across four ecosystems opened one PR per package
    (ten at once on 2026-08-18), each dragging a full CI matrix. The grouping is
    the thing that keeps that queue reviewable, so it is asserted rather than
    left to drift back on the next edit of this file.
    """
    updates = _dependabot_updates()
    assert updates
    for entry in updates:
        ecosystem = entry["package-ecosystem"]
        groups = entry.get("groups", {})
        assert groups, f"{ecosystem}: no groups — bumps will open one PR per package"
        version_groups = [
            group
            for group in groups.values()
            if group.get("applies-to", "version-updates") == "version-updates"
        ]
        assert version_groups, f"{ecosystem}: no version-update group"
        batched = {
            update_type for group in version_groups for update_type in group.get("update-types", [])
        }
        assert {"patch", "minor"} <= batched, (
            f"{ecosystem}: patch+minor not batched (update-types: {sorted(batched)})"
        )


def _python_update() -> dict[str, Any]:
    root = [entry for entry in _dependabot_updates() if entry.get("directory") == "/"]
    python = [entry for entry in root if entry["package-ecosystem"] in {"pip", "uv"}]
    assert len(python) == 1, f"expected one Python update entry at /, got {python}"
    return python[0]


def test_dependabot_python_updates_the_lockfile() -> None:
    """Python bumps use the ``uv`` updater so ``uv.lock`` moves with ``pyproject.toml``.

    The ``pip`` updater edits only ``pyproject.toml``; its batch (#966) failed
    ``make lockcheck`` and every downstream job.
    """
    assert _python_update()["package-ecosystem"] == "uv"


def test_dependabot_batches_tracing_apart_from_python() -> None:
    """``logfire`` and ``opentelemetry-*`` share a group ahead of the catch-all.

    logfire caps the OpenTelemetry versions it accepts, so an OpenTelemetry bump
    past that cap is unresolvable (#966). In the catch-all batch it sinks every
    other Python bump; in its own group it only blocks itself. Dependabot assigns
    a dependency to the first matching group, so the order is load bearing.
    """
    groups = list(_python_update()["groups"].items())
    names = [name for name, _ in groups]
    tracing = dict(groups).get("python-tracing")
    assert tracing is not None, f"no python-tracing group: {names}"
    assert {"logfire", "opentelemetry-*"} <= set(tracing["patterns"])
    assert names.index("python-tracing") < names.index("python-patch-minor"), names
    catch_all = dict(groups)["python-patch-minor"]
    assert {"logfire", "opentelemetry-*"} <= set(catch_all.get("exclude-patterns", []))


@pytest.mark.parametrize("package", [hook.dep_name for hook in TRACKED_HOOKS])
def test_dependabot_batches_sha_frozen_hook_pins_apart_from_python(package: str) -> None:
    """A package whose pre-commit hook is frozen to a SHA bumps in its own group.

    ``scripts/check_hook_pins.py`` fails ``make lint`` until the hook's commit
    SHA moves with the ``pyproject.toml`` pin, and ``uv.lock`` cannot supply that
    SHA. In the catch-all, such a bump would hold every other Python package
    red until someone hand-edited the batch PR (and lost the edit whenever
    Dependabot superseded it). The tracked set is read from the checker, so a
    newly tracked hook has to be split out here too.
    """
    groups = dict(_python_update()["groups"].items())
    names = list(groups)
    own = [
        name
        for name, group in groups.items()
        if group.get("applies-to", "version-updates") == "version-updates"
        and package in group.get("patterns", [])
    ]
    assert own, f"{package}: no version-update group of its own: {names}"
    assert names.index(own[0]) < names.index("python-patch-minor"), names
    assert {"patch", "minor"} <= set(groups[own[0]].get("update-types", [])), own[0]
    assert package in groups["python-patch-minor"].get("exclude-patterns", []), (
        f"python-patch-minor must exclude {package}"
    )


def test_dependabot_never_groups_major_bumps() -> None:
    """Majors stay ungrouped so each still gets its own PR and a human read.

    A major swept into a patch batch lands behind one green check — the exact
    review this repo does not want to skip. An empty/absent ``update-types`` is
    also a failure: Dependabot reads that as "every update type".
    """
    version_groups = [
        (entry["package-ecosystem"], name, group)
        for entry in _dependabot_updates()
        for name, group in entry.get("groups", {}).items()
        if group.get("applies-to", "version-updates") == "version-updates"
    ]
    assert version_groups
    for ecosystem, name, group in version_groups:
        update_types = group.get("update-types", [])
        assert update_types, f"{ecosystem}/{name}: no update-types — this groups majors too"
        assert not [t for t in update_types if "major" in t], (
            f"{ecosystem}/{name}: groups major bumps ({update_types})"
        )


@pytest.mark.parametrize("job_name", ["wait-for-ci", "review"])
def test_mergecraft_review_skips_dependabot(job_name: str) -> None:
    """``mergecraft review`` skips Dependabot PRs — it cannot pass on a bump.

    The gate fails closed when no ``mergecraft-approval`` check-run lands on the
    head SHA, and a lockfile bump never produces one. Skipping the *job* is load
    bearing: a skipped job still reports a completed check under its own name, so
    a rule requiring ``mergecraft review`` stays satisfied. Dropping the trigger
    would leave the check never reported and block the PR permanently.

    Both jobs are plain (``runs-on``) jobs, so the reported check name is the
    job's own ``name:`` either way — unlike a reusable-workflow caller, see
    ``test_changelog_preview_does_not_skip_dependabot``.
    """
    job = _workflow("mergecraft.yml")["jobs"].get(job_name)
    assert job is not None, f"mergecraft.yml: job {job_name!r} missing"
    condition = " ".join(str(job.get("if", "")).split())
    assert _BOT_GUARD in condition, (
        f"mergecraft.yml:{job_name} does not exempt dependabot — got {condition!r}"
    )


def test_changelog_preview_does_not_skip_dependabot() -> None:
    """``changelog-preview`` must NOT carry a bot exemption. Deliberate.

    Two reasons, and the second is the one that bites:

    1. It has never needed one — the check passes on Dependabot PRs today
       (verified across #180/#183/#185/#254/#255/#256).
    2. The job calls a *reusable workflow*, so its check reports as the two-part
       ``changelog-preview / preview`` (caller job id / called job id). A skipped
       caller creates no called jobs, so it reports under the bare caller id
       ``changelog-preview`` instead. If the two-part name is ever made a
       required check, a skip leaves that name unreported and blocks the PR
       permanently — exactly the failure this PR set out to fix.

    Plain jobs do not have this problem, which is why ``mergecraft.yml`` may
    skip and this may not.
    """
    jobs = list(_workflow("changelog-preview.yml")["jobs"].items())
    assert jobs
    for job_name, job in jobs:
        condition = " ".join(str(job.get("if", "")).split())
        assert "dependabot" not in condition, (
            f"changelog-preview.yml:{job_name} skips dependabot; a skipped "
            f"reusable-workflow caller reports under the bare caller id, not "
            f"the two-part check name — got {condition!r}"
        )


@pytest.mark.parametrize("workflow", ["mergecraft.yml", "changelog-preview.yml"])
def test_bot_exemption_gates_on_pr_author_not_actor(workflow: str) -> None:
    """The guard reads the PR author, never ``github.actor``.

    A maintainer rebase or ``@dependabot recreate`` makes the human the actor on
    the resulting ``synchronize`` while ``user.login`` stays the bot, so an
    actor-based guard silently re-arms the gate mid-PR.
    """
    doc = _workflow(workflow)
    conditions = [
        (job_name, " ".join(str(job.get("if", "")).split()))
        for job_name, job in doc["jobs"].items()
    ]
    offenders = [
        f"{workflow}:{job_name} gates the bot exemption on github.actor: {condition!r}"
        for job_name, condition in conditions
        if "dependabot" in condition and "github.actor" in condition
    ]
    assert not offenders, offenders[0]


def _workflow(name: str) -> dict[str, Any]:
    path = _WORKFLOWS / name
    assert path.is_file(), f"workflow {name} missing"
    doc = load_workflow_file(path)
    assert doc is not None, f"invalid workflow {name}"
    assert doc["jobs"], name
    return doc


@pytest.mark.parametrize("workflow", ["release.yml", "changelog-preview.yml"])
def test_reusable_workflows_sha_pinned(workflow: str) -> None:
    """W8.1 — ``getsentry/craft`` reusable workflows must pin a full-length SHA."""
    jobs = _workflow(workflow)["jobs"].values()
    uses_lines = [
        item["uses"]
        for job in jobs
        for item in [job, *job.get("steps", [])]
        if "@" in item.get("uses", "")
    ]
    assert uses_lines, f"{workflow}: no uses: lines"
    tag_refs = [u for u in uses_lines if not re.search(r"@[0-9a-f]{40}$", u)]
    assert not tag_refs, f"{workflow}: mutable refs (must be commit SHAs): {tag_refs}"


def test_release_pipeline_least_privilege() -> None:
    """W8.2 — release.yml jobs are split build/attest/publish with minimal perms."""
    content = _read(_WORKFLOWS / "release.yml")
    assert "secrets: inherit" not in content, "release.yml still inherits all secrets"
    doc = _workflow("release.yml")
    jobs = doc.get("jobs", {})
    assert len(jobs) >= 2, f"release pipeline not split into least-privilege jobs: {list(jobs)}"
    job_items = list(jobs.items())
    assert job_items
    for job_name, job in job_items:
        assert "permissions" in job or "uses" in job, (
            f"release.yml job {job_name!r} declares no permissions block"
        )


def _release_steps() -> list[dict[str, Any]]:
    jobs = _workflow("ci-cd.yml")["jobs"]
    return [step for job in jobs.values() for step in job.get("steps", [])]


def test_release_pipeline_produces_sbom_and_scan() -> None:
    """W8.4 — syft SBOM + trivy scan must be part of the release path."""
    actions = {step["uses"].partition("@")[0] for step in _release_steps() if "uses" in step}
    assert "anchore/sbom-action" in actions
    assert "aquasecurity/trivy-action" in actions


def test_release_pipeline_signs_and_attests() -> None:
    """W8.5 — images are cosign-signed and carry build-provenance attestation."""
    steps = _release_steps()
    actions = {step["uses"].partition("@")[0] for step in steps if "uses" in step}
    assert "sigstore/cosign-installer" in actions
    assert "actions/attest-build-provenance" in actions
    assert any(re.search(r"(?m)^\s*(?:if )?cosign sign ", step.get("run", "")) for step in steps)


def test_e2e_workflow_exists_and_builds_the_image() -> None:
    """W11.1 — a PR gate builds the production image and runs the action in it."""
    path = _WORKFLOWS / "e2e.yml"
    assert path.is_file(), "e2e.yml missing — PRs do not exercise the shipped artifact"
    content = _read(path)
    assert "docker build" in content or "docker/build-push-action" in content
    assert "docker run" in content, "e2e.yml must run the built image, not just build it"


def test_compatibility_matrix_documented() -> None:
    """W11.3 - the supported events x agents x shell x push x arch matrix is in docs/."""
    candidates = [
        _REPO_ROOT / "docs" / "compatibility-matrix.md",
        _REPO_ROOT / "docs" / "COMPATIBILITY.md",
        _REPO_ROOT / "docs" / "compatibility.md",
    ]
    assert any(path.is_file() for path in candidates), (
        "no compatibility-matrix doc found under docs/"
    )
