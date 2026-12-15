"""The minimal example starts the reviewer CLI on the pull request's base commit.

Plan 0019 W1.5 / D9: under ``pull_request`` the bare checkout started on the
merge commit, which holds the pull request's own CLAUDE.md, AGENTS.md,
.claude/settings.json and .mcp.json; the reviewer CLI then loaded them. The
minimal template now checks out the base SHA on pull_request while
``workflow_dispatch`` keeps the default checkout.
"""

from __future__ import annotations

from typing import Any

import pytest
import yaml
from scripts.render_example_workflows import render_all
from tests.ci.workflow_support import REPO_ROOT


def _minimal_doc() -> dict[str, Any]:
    rendered = render_all()["minimal"]
    return yaml.safe_load(rendered)


def _checkout_step(doc: dict[str, Any]) -> dict[str, Any]:
    steps = doc["jobs"]["mergecraft"]["steps"]
    return next(step for step in steps if str(step.get("uses", "")).startswith("actions/checkout"))


@pytest.mark.xfail(reason="green after W5", strict=True)
def test_rendered_minimal_workflow_checks_out_the_base_sha_on_pull_request() -> None:
    doc = _minimal_doc()
    triggers = doc.get("on", doc.get(True)) or {}
    assert "pull_request" in triggers
    assert "workflow_dispatch" in triggers

    step = _checkout_step(doc)
    with_block = step.get("with") or {}
    assert with_block.get("ref") == "${{ github.event.pull_request.base.sha }}"
    assert "github.event.pull_request.head.sha" not in str(step)


def test_generated_example_matches_the_rendered_minimal_template() -> None:
    generated = (REPO_ROOT / "examples" / "workflows" / "mergecraft.yml").read_text(
        encoding="utf-8"
    )
    assert generated == render_all()["minimal"]
