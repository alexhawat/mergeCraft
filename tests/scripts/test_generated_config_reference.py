"""Drift and coverage checks for the public config and workflow references."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from mergecraft.config.settings import RepoSettings
from scripts import check_repo_hygiene as hygiene
from scripts import gen_reference_docs as reference

ROOT = Path(__file__).resolve().parents[2]


def test_workflow_inventory() -> None:
    text = (ROOT / "docs/workflows.md").read_text()
    assert "<!-- BEGIN:test-workflows -->" in text
    table = text.split("<!-- BEGIN:test-workflows -->")[1].split("<!-- END:test-workflows -->")[0]
    assert set(re.findall(r"^\| `([^\x60]+\.ya?ml)`", table, re.M)) == {
        "ci-test.yml",
        "mergecraft.yml",
        "changelog-preview.yml",
        "auto-close-fixed-issues.yml",
        "findings-carryover.yml",
        "bump-action-pin.yml",
        "deps-lowest.yml",
    }
    assert table.strip() == reference.render_test_workflows(ROOT / ".github/workflows").strip()
    assert "pyproject.toml" in table
    assert "uv.lock" in table


def test_approval_is_a_check_run() -> None:
    result = subprocess.run(
        ["git", "grep", "-iE", r"mergecraft-approval.{0,8}commit[ -]status"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1, result.stdout + result.stderr


def test_schema_coverage() -> None:
    schema = RepoSettings.model_json_schema()
    missing = [
        name
        for model in [schema, *schema["$defs"].values()]
        for name, field in model.get("properties", {}).items()
        if not field.get("description")
    ]
    assert missing == []
    page = (ROOT / "docs/config-reference.md").read_text()
    assert page == reference.render_config(schema)
    names = {
        name
        for model in [schema, *schema["$defs"].values()]
        for name in model.get("properties", {})
    }
    keys = re.findall(r"^\| `([^`]+)` \|", page, re.M)
    assert names == {path.split(".")[-1] for path in keys}
    public, internal = page.split("## Internal keys")
    assert "`schemaVersion`" in internal
    assert "`schemaVersion`" not in public
    assert "`coverage.bands.watch`" in public
    assert "`enterprise.httpsProxy`" in public
    del schema["properties"]["review"]["description"]
    with pytest.raises(ValueError, match="review"):
        reference.render_config(schema)


@pytest.mark.parametrize(
    "path",
    [
        "docs/test-plans/new.md",
        "docs/audit-2026-11-05-testing.md",
        "docs/audit-remediation-index.md",
        "docs/changelog-archive.md",
    ],
)
def test_removed_documents_stay_out(path: str) -> None:
    assert hygiene._forbidden_tracked([path]) == [f"forbidden tracked path: {path}"]


def test_orphan_needs_a_reader() -> None:
    doc = "docs/unused.md"
    contents = {doc: "example", "docs/README.md": "unused.md", "docs/manifest.yaml": doc}
    assert hygiene.find_orphans(list(contents), contents) == [doc]
    contents["README.md"] = "[Read this](docs/unused.md)"
    assert hygiene.find_orphans(list(contents), contents) == []
