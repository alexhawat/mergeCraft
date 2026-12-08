"""The generated analyzer catalogue says who provisions each analyzer.

*The reproduction this file carries:* ``docs/ANALYZERS.md`` listed ten
``managed`` analyzers mergeCraft cannot provision without saying so, the
container-only presidio as if it ran, and a hand-written "seven
``declared_unavailable`` manifests" sentence that no longer matched the
catalogue.

Module: tests.analyzers.test_catalogue_provisioning_status
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

# Re-derived from the catalogue: ``managed``, no provenance, not declared
# unavailable, not pip-provisioned and not baked into the Action image.
_UNPROVISIONED_MANAGED = (
    "checkmake",
    "circleci",
    "cppcheck",
    "dotenv-linter",
    "golangci-lint",
    "pmd",
    "pylint",
    "regal",
    "sqlfluff",
    "tflint",
)


def _doc() -> str:
    from mergecraft.analyzers.catalog_docs import generate_analyzers_doc

    return generate_analyzers_doc()


def _row(doc: str, tool_id: str) -> str:
    rows = [line for line in doc.split("\n") if line.startswith(f"| `{tool_id}` |")]
    assert len(rows) == 1, f"expected exactly one row for {tool_id}, found {len(rows)}"
    return rows[0]


def _manifests() -> list[Any]:
    from mergecraft.analyzers.registry import load_catalog

    return list(load_catalog())


@pytest.mark.xfail(reason="green after W4: provisioning column", strict=True)
@pytest.mark.parametrize("tool_id", _UNPROVISIONED_MANAGED)
def test_unprovisioned_managed_rows_say_so(tool_id: str) -> None:
    assert "not provisioned" in _row(_doc(), tool_id)


@pytest.mark.xfail(reason="green after W4: provisioning column", strict=True)
def test_semgrep_row_says_pypi_pin() -> None:
    row = _row(_doc(), "semgrep")

    assert "pinned PyPI version, no hash" in row


@pytest.mark.xfail(reason="green after W4: provisioning column", strict=True)
@pytest.mark.parametrize("tool_id", ["trivy", "actionlint"])
def test_pinned_download_rows(tool_id: str) -> None:
    assert "pinned download" in _row(_doc(), tool_id)


@pytest.mark.xfail(reason="green after W4: presidio provisioning status", strict=True)
def test_presidio_row_is_not_provisioned() -> None:
    row = _row(_doc(), "presidio")

    assert "not provisioned" in row


@pytest.mark.xfail(reason="green after W4: computed count", strict=True)
def test_declared_unavailable_count_is_computed() -> None:
    from mergecraft.analyzers.registry import load_catalog

    doc = _doc()
    declared = sum(1 for manifest in load_catalog() if manifest.declared_unavailable)

    assert "seven" not in doc, "the count must be computed from the catalogue"
    assert f"{declared} `declared_unavailable` manifests" in doc


@pytest.mark.xfail(reason="green after W4: provisioning status for every managed row", strict=True)
def test_every_managed_manifest_has_a_status() -> None:
    from mergecraft.analyzers import execution

    # The plan's decision: semgrep is the only pip-provisioned id. Until the
    # constant exists the expectation is pinned here, so this test fails on its
    # assertion rather than on the missing symbol.
    provisioned = getattr(execution, "PIP_PROVISIONED_IDS", frozenset({"semgrep"}))
    doc = _doc()
    wrong: list[str] = []
    for manifest in _manifests():
        if manifest.runtime != "managed":
            continue
        row = _row(doc, manifest.id)
        if manifest.declared_unavailable:
            expected = "declared unavailable"
        elif manifest.id in provisioned:
            expected = "pinned PyPI version"
        elif manifest.provenance:
            expected = "pinned download"
        else:
            expected = "not provisioned"
        if expected not in row:
            wrong.append(f"{manifest.id}: expected {expected!r} in {row}")

    assert wrong == [], "every managed row needs a provisioning status"


# --------------------------------------------------------------------------- guards
# No analyzer that runs today may stop running: marking these manifests
# ``declared_unavailable`` would short-circuit the ladder before the repo-native
# and CI-artifact routes that work (convention: no behaviour-changing narrow).


def _checkout(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    # sqlfluff needs a declared dialect before the repo-native route opens.
    (repo / ".sqlfluff").write_text("[sqlfluff]\ndialect = ansi\n", encoding="utf-8")
    return repo


def test_unprovisioned_managed_still_runs_repo_native(tmp_path: Path) -> None:
    from mergecraft.analyzers.registry import get_manifest
    from mergecraft.analyzers.resolve import resolve_analyzer

    repo = _checkout(tmp_path)
    wrong = [
        tool_id
        for tool_id in _UNPROVISIONED_MANAGED
        if resolve_analyzer(
            manifest=get_manifest(tool_id),
            repo_root=repo,
            repo_has_tool=True,
            repo_tool_path=f"{repo}/node_modules/.bin/{tool_id}",
            repo_tool_version="1",
            managed_available=True,
            tier="trusted",
        ).mode
        != "repo-native"
    ]

    assert wrong == [], "these must still run a repo-provided tool"


def test_unprovisioned_managed_still_runs_ci_result(tmp_path: Path) -> None:
    from mergecraft.analyzers.registry import get_manifest
    from mergecraft.analyzers.resolve import resolve_analyzer

    repo = _checkout(tmp_path)
    wrong = [
        tool_id
        for tool_id in _UNPROVISIONED_MANAGED
        if resolve_analyzer(
            manifest=get_manifest(tool_id),
            repo_root=repo,
            ci_artifact_available=True,
            managed_available=True,
            tier="trusted",
        ).mode
        != "ci-result"
    ]

    assert wrong == [], "these must still use CI-provided analyzer output"


def test_presidio_without_a_route_is_skipped_for_its_container_runtime() -> None:
    """Guard: with no repo tool and no CI artifact, presidio skips for its runtime."""
    import tempfile

    from mergecraft.analyzers.registry import get_manifest
    from mergecraft.analyzers.resolve import resolve_analyzer

    plan = resolve_analyzer(
        manifest=get_manifest("presidio"),
        repo_root=Path(tempfile.mkdtemp(prefix="mc-presidio-")),
        repo_has_tool=False,
        tier="trusted",
    )

    assert plan.mode == "skip"
    assert "container runtime" in (plan.reason or "")
