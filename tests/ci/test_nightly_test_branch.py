"""Contract of the advisory check on the integration branch."""

from __future__ import annotations

import pytest

from tests.ci.workflow_support import WORKFLOWS, job, load_workflow


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_floor_collection_uses_a_separate_environment() -> None:
    steps = job(load_workflow("ci-test.yml"), "static")["steps"]
    runs = [step for step in steps if "compileall" in step.get("run", "")]
    assert len(runs) == 1
    step = runs[0]
    assert step["if"] == "needs.changes.outputs.code == 'true'"
    assert "--python 3.11" in step["run"]
    assert 'bin/python" -m pytest --collect-only' in step["run"]
    assert step["env"]["UV_PROJECT_ENVIRONMENT"].endswith("/floor")


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_shards_retry_in_clean_destinations() -> None:
    steps = job(load_workflow("ci.yml"), "coverage-gate")["steps"]
    step = next(s for s in steps if s.get("name") == "Download coverage shards")
    assert "for attempt in 1 2" in step["run"]
    assert step["run"].index("rm -rf") > step["run"].index("for attempt")
    assert "exit 1" in step["run"]


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_nightly_uses_one_pinned_checkout_without_promotion_reuse() -> None:
    assert (WORKFLOWS / "test-nightly.yml").is_file()
    doc = load_workflow("test-nightly.yml")
    assert set(doc.get("on", doc.get(True))) == {"schedule", "workflow_dispatch"}
    assert doc["permissions"] == {"contents": "read"}
    verify = job(doc, "verify")
    assert verify["strategy"]["matrix"]["lane"] == ["unit", "coverage", "mutation"]
    step = verify["steps"][0]
    assert step["with"]["ref"] == "${{ needs.resolve.outputs.sha }}"
    assert step["with"]["persist-credentials"] is False
    assert "reuse" not in str(verify)
