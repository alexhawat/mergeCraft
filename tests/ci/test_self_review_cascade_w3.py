"""W1.1 — provider cascade decide-step contracts (lane D, green after wave W3)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from tests.ci.support_self_review_cascade import (
    decide_script,
    evidence_packet,
    run_decide_script,
    write_gh_mock,
)
from tests.ci.workflow_support import (
    SELF_REVIEW_JOBS,
    job,
    load_workflow,
    self_review_steps,
)

if TYPE_CHECKING:
    from pathlib import Path

_CODEX_SCRIPT = decide_script("fallback")


def test_baseline_check_run_id_is_discarded(tmp_path: Path) -> None:
    """Regression — a predating mergecraft-approval id must not count as a verdict."""
    baseline = "111222333"
    gh_dir = write_gh_mock(tmp_path, check_run_id=baseline, conclusion="success")
    outputs, _ = run_decide_script(
        tmp_path,
        _CODEX_SCRIPT,
        env={
            "OPENCODE_GO_OUTCOME": "failure",
            "OPENCODE_GO_PACKET": "",
            "BASELINE_ID": baseline,
        },
        gh_mock_dir=gh_dir,
    )
    assert outputs.get("need") == "true"


def test_opencode_go_missing_verdict_sets_codex_need_true(tmp_path: Path) -> None:
    """D5 — OpenCode Go success without a usable verdict still routes to Codex."""
    outputs, _ = run_decide_script(
        tmp_path,
        _CODEX_SCRIPT,
        env={
            "OPENCODE_GO_OUTCOME": "success",
            "OPENCODE_GO_PACKET": "",
        },
    )
    assert outputs.get("need") == "true"


def test_opencode_go_neutral_verdict_does_not_skip_codex(tmp_path: Path) -> None:
    """D5 — an OpenCode Go ``neutral`` must not skip Codex."""
    outputs, _ = run_decide_script(
        tmp_path,
        _CODEX_SCRIPT,
        env={
            "OPENCODE_GO_OUTCOME": "success",
            "OPENCODE_GO_PACKET": evidence_packet(verdict="neutral"),
        },
    )
    assert outputs.get("need") == "true"


def test_the_cascade_ends_at_codex() -> None:
    """OpenCode Go then Codex: no third provider, and no Anthropic credential."""
    models = [
        step["with"]["model"]
        for step in self_review_steps()
        if str(step.get("uses", "")).startswith("alexhawat/mergeCraft@")
    ]
    assert [model.split("/")[0] for model in models] == ["opencode-go", "openai"]
    rendered = str([job(load_workflow("mergecraft.yml"), name) for name in SELF_REVIEW_JOBS])
    for secret in ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY"):
        assert secret not in rendered, f"a cascade job still reads {secret}"


def test_the_verdict_job_runs_no_model_and_cannot_write() -> None:
    """It only records what the rungs uploaded, so read access is all it may hold."""
    verdict_job = job(load_workflow("mergecraft.yml"), "review-backstop")
    assert verdict_job["permissions"] == {"contents": "read", "actions": "read"}
    uses = {str(step["uses"]).split("@")[0] for step in verdict_job["steps"] if "uses" in step}
    assert uses == {"actions/download-artifact"}
