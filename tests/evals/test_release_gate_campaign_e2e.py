"""The campaign runner produces a tree the published-detection gate accepts.

The real runner (``evals.repeated_detection.run_campaign``) and summariser drive
a campaign built in ``tmp_path`` whose offline review is replaced at its one
provider boundary. The run records the label seals before its first attempt,
logs every attempt, and the gate recomputes the summary from the records. A
re-run after a failed attempt keeps the log and needs a written reason.

Nothing here is a result: the tree lives under ``tmp_path`` and the reviews are
stubs.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from evals.repeated_detection import run_campaign, summarize_campaign
from tests.evals.fixtures.synthetic_campaign import SyntheticCampaign, build

from mergecraft.evals.campaign import attempt_history, read_attempt_log
from mergecraft.evals.release import check_published_detection
from mergecraft.evidence.packet import PACKET_SCHEMA_VERSION
from mergecraft.review.offline_result import OfflineReviewResult
from mergecraft.run_outcome import RunOutcome


def _issues(campaign: SyntheticCampaign) -> dict[str, list[dict[str, Any]]]:
    manifest = json.loads(campaign.manifest_path.read_text(encoding="utf-8"))
    return {
        case["case_id"]: json.loads(
            (campaign.root / case["baseline_path"]).read_text(encoding="utf-8")
        )["issues"]
        for case in manifest["cases"]
    }


def _fake_review(
    monkeypatch: pytest.MonkeyPatch, campaign: SyntheticCampaign, *, failing: set[str]
) -> None:
    """Replace the offline review boundary with a stub that reports the baseline."""
    import mergecraft.offline_review

    issues = _issues(campaign)
    monkeypatch.setattr("evals.repeated_detection.has_credentials_for_slug", lambda _slug: True)
    monkeypatch.setattr("mergecraft.evals.benchmark.git_tracked_tree_clean", lambda: True)

    async def review(**kwargs: Any) -> OfflineReviewResult:
        cwd = Path(kwargs["cwd"])
        case_id = (cwd / "context.txt").read_text(encoding="utf-8").strip()
        model = kwargs["model"]
        findings = [
            {
                "path": row["path"],
                "start_line": row["start_line"],
                "end_line": row["end_line"],
                "message": "stub finding",
            }
            for row in issues[case_id]
        ]
        packet = {
            "schema_version": PACKET_SCHEMA_VERSION,
            "change_id": "test-only",
            "agent": {
                "id": "test-only",
                "version": "test-only",
                "model": model,
                "requested_model": model,
                "executed_model": model,
                "provider": model.split("/")[0],
            },
            "agent_terminal_verdict": "request_changes" if findings else "approve",
            "files_changed": [],
            "findings": [],
            "deterministic_checks": [],
            "run_metrics": {
                "tool_calls": 0,
                "read_tool_calls": 0,
                "read_tool_turns": 0,
                "distinct_files_read": 0,
                "diff_lines": 0,
                "diff_added_lines": 0,
                "diff_deleted_lines": 0,
                "cost_availability": "available",
                "recorded_cost_usd": 0.01,
            },
        }
        reviewed = _write_review_outputs(kwargs, packet, findings, model)
        failed = case_id in failing
        return OfflineReviewResult(
            success=not failed,
            diff_path=str(reviewed),
            outcome=RunOutcome.inconclusive if failed else RunOutcome.passed,
        )

    monkeypatch.setattr(mergecraft.offline_review, "run_offline_diff_review", review)


def _write_review_outputs(
    kwargs: dict[str, Any], packet: dict[str, Any], findings: list[dict[str, Any]], model: str
) -> Path:
    Path(kwargs["evidence_packet_path"]).write_text(json.dumps(packet), encoding="utf-8")
    Path(kwargs["json_path"]).write_text(json.dumps({"findings": findings}), encoding="utf-8")
    tracing_cli = kwargs["tracing_cli"]
    traces = Path(tracing_cli[tracing_cli.index("--trace-dir") + 1])
    traces.mkdir()
    (traces / "trace.jsonl").write_text(
        json.dumps(
            {
                "kind": "agent.attempt",
                "status": "ok",
                "attrs": {"model.attempt_number": 1, "model.id": model},
            }
        ),
        encoding="utf-8",
    )
    reviewed = Path(kwargs["diff_file"]).with_name("reviewed.patch")
    patch = Path(kwargs["diff_file"]).read_text(encoding="utf-8")
    reviewed.write_text(patch if patch.endswith("\n") else patch + "\n", encoding="utf-8")
    return reviewed


def _summarise(campaign: SyntheticCampaign) -> None:
    summary = summarize_campaign(campaign.protocol_path, campaign.results_dir)
    campaign.summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")


def test_a_campaign_run_by_the_runner_passes_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    campaign = build(tmp_path / "campaign", clean=30, defective=30, synthetic=False)
    _fake_review(monkeypatch, campaign, failing=set())

    run_campaign(campaign.protocol_path, campaign.results_dir)
    _summarise(campaign)
    check = check_published_detection(campaign.root)

    assert check.passed, check.reason
    assert (campaign.root / "seals.json").is_file()
    history = attempt_history(read_attempt_log(campaign.root / "attempts.jsonl"))
    assert len(history) == 2 * 3 * 60
    assert {len(attempts) for attempts in history.values()} == {1}


def test_a_discarded_run_is_logged_and_the_rerun_passes_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    campaign = build(tmp_path / "campaign", clean=4, defective=4, synthetic=False)
    flaky = next(case for case in _issues(campaign) if case.endswith("003"))
    _fake_review(monkeypatch, campaign, failing={flaky})
    run_campaign(campaign.protocol_path, campaign.results_dir)
    with pytest.raises(ValueError, match="partial or failed"):
        summarize_campaign(campaign.protocol_path, campaign.results_dir)

    shutil.rmtree(campaign.results_dir)
    with pytest.raises(ValueError, match="needs a reason"):
        run_campaign(campaign.protocol_path, campaign.results_dir)
    _fake_review(monkeypatch, campaign, failing=set())
    run_campaign(
        campaign.protocol_path, campaign.results_dir, discard_reason="the first run was partial"
    )
    _summarise(campaign)
    check = check_published_detection(
        campaign.root, minimum_clean_cases=4, minimum_defective_cases=4
    )

    assert check.passed, check.reason
    history = attempt_history(read_attempt_log(campaign.root / "attempts.jsonl"))
    assert {len(attempts) for attempts in history.values()} == {2}
    summary = json.loads(campaign.summary_path.read_text(encoding="utf-8"))
    assert [row["discarded_attempts"] for row in summary["providers"]] == [3 * 8, 3 * 8]
    first = [attempts[0] for attempts in history.values()]
    assert {attempt.outcome for attempt in first} == {"failed", "discarded"}
    assert all((attempt.reason or "").strip() for attempt in first)

    shutil.rmtree(campaign.results_dir)
    with pytest.raises(ValueError, match="exceed max_attempts_per_case"):
        run_campaign(campaign.protocol_path, campaign.results_dir, discard_reason="once more")
