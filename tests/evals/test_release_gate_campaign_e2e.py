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
    with pytest.raises(ValueError, match="6 reviews failed; resume the campaign"):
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


def _reviewed(campaign: SyntheticCampaign) -> dict[tuple[str, int, str], list[str | None]]:
    history = attempt_history(read_attempt_log(campaign.root / "attempts.jsonl"))
    return {key: [attempt.outcome for attempt in attempts] for key, attempts in history.items()}


def test_resume_repeats_only_the_failed_reviews_and_passes_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    campaign = build(tmp_path / "campaign", clean=4, defective=4, synthetic=False)
    flaky = next(case for case in _issues(campaign) if case.endswith("003"))
    _fake_review(monkeypatch, campaign, failing={flaky})
    with pytest.raises(ValueError, match="6 reviews failed; resume the campaign"):
        run_campaign(campaign.protocol_path, campaign.results_dir)
    records = {
        path: path.read_bytes() for path in campaign.results_dir.glob("raw-findings/*/*.json")
    }
    assert len(records) == 2 * 3 * 7

    _fake_review(monkeypatch, campaign, failing=set())
    run_campaign(campaign.protocol_path, campaign.results_dir, resume=True)
    _summarise(campaign)
    check = check_published_detection(
        campaign.root, minimum_clean_cases=4, minimum_defective_cases=4
    )

    assert check.passed, check.reason
    checked_items = list(records.items())
    assert checked_items
    assert all(path.read_bytes() == content for path, content in checked_items)
    assert {
        key[2]: outcomes for key, outcomes in _reviewed(campaign).items() if len(outcomes) > 1
    } == {flaky: ["failed", "completed"]}
    summary = json.loads(campaign.summary_path.read_text(encoding="utf-8"))
    assert [row["discarded_attempts"] for row in summary["providers"]] == [3, 3]
    assert [row["completed_reviews"] for row in summary["providers"]] == [3 * 8, 3 * 8]
    spend = [row["known_spend_usd"] for row in summary["providers"]]
    assert spend == pytest.approx([0.01 * (3 * 8 + 3)] * 2), "failed attempts cost money too"
    receipt = json.loads(next(campaign.results_dir.glob("repeat-*.receipt.json")).read_bytes())
    assert receipt["superseded_costs"] == [0.01], "a repeated review's first cost still counts"


def test_resume_of_a_finished_campaign_reviews_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    campaign = build(tmp_path / "campaign", clean=4, defective=4, synthetic=False)
    _fake_review(monkeypatch, campaign, failing=set())
    run_campaign(campaign.protocol_path, campaign.results_dir)
    before = {path: path.read_bytes() for path in campaign.root.rglob("*") if path.is_file()}

    run_campaign(
        campaign.protocol_path, campaign.results_dir, resume=True, discard_reason="try again"
    )

    assert {
        path: path.read_bytes() for path in campaign.root.rglob("*") if path.is_file()
    } == before


def test_an_interrupted_campaign_keeps_its_reviews_and_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import mergecraft.offline_review

    campaign = build(tmp_path / "campaign", clean=4, defective=4, synthetic=False)
    _fake_review(monkeypatch, campaign, failing=set())
    review = mergecraft.offline_review.run_offline_diff_review
    calls = 0

    async def stopped(**kwargs: Any) -> OfflineReviewResult:
        nonlocal calls
        calls += 1
        if calls == 12:
            raise KeyboardInterrupt
        return await review(**kwargs)

    monkeypatch.setattr(mergecraft.offline_review, "run_offline_diff_review", stopped)
    with pytest.raises(KeyboardInterrupt):
        run_campaign(campaign.protocol_path, campaign.results_dir)
    with pytest.raises(ValueError, match="already exists; resume it"):
        run_campaign(campaign.protocol_path, campaign.results_dir)

    run_campaign(campaign.protocol_path, campaign.results_dir, resume=True)
    _summarise(campaign)
    check = check_published_detection(
        campaign.root, minimum_clean_cases=4, minimum_defective_cases=4
    )

    assert check.passed, check.reason
    assert calls == 2 * 3 * 8 + 1, "only the review that was cut off ran twice"
    assert sorted(map(len, _reviewed(campaign).values()))[-2:] == [1, 2]


@pytest.mark.parametrize(
    ("moves", "repeated"), [(0, 0), (1, 0), (-1, 1)], ids=["both-wait", "receipt-waits", "half"]
)
def test_a_stop_while_saving_does_not_block_the_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, moves: int, repeated: int
) -> None:
    """Stop inside the fifth save: before or between its two moves, or half written."""
    import evals.repeated_detection as runner

    campaign = build(tmp_path / "campaign", clean=4, defective=4, synthetic=False)
    _fake_review(monkeypatch, campaign, failing=set())
    finish = runner._finish_save
    saves = 0

    def stopped(path: Path) -> None:
        nonlocal saves
        saves += 1
        if saves == 5:
            waiting, receipt = runner._next_paths(path)
            if moves == 1:
                waiting.replace(path)
            if moves == -1:
                receipt.unlink()
            raise KeyboardInterrupt
        finish(path)

    monkeypatch.setattr(runner, "_finish_save", stopped)
    with pytest.raises(KeyboardInterrupt):
        run_campaign(campaign.protocol_path, campaign.results_dir)
    monkeypatch.setattr(runner, "_finish_save", finish)

    run_campaign(
        campaign.protocol_path,
        campaign.results_dir,
        resume=True,
        discard_reason="stopped before the result was saved",
    )
    _summarise(campaign)
    check = check_published_detection(
        campaign.root, minimum_clean_cases=4, minimum_defective_cases=4
    )

    assert check.passed, check.reason
    attempts = sum(len(outcomes) for outcomes in _reviewed(campaign).values())
    assert attempts == 2 * 3 * 8 + repeated
    assert not list(campaign.results_dir.glob("*.next"))


def test_a_run_stops_after_three_different_cases_fail_in_a_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    campaign = build(tmp_path / "campaign", clean=4, defective=4, synthetic=False)
    _fake_review(monkeypatch, campaign, failing=set(_issues(campaign)))
    with pytest.raises(ValueError, match="3 different cases failed in a row"):
        run_campaign(campaign.protocol_path, campaign.results_dir)
    assert len(_reviewed(campaign)) == 3

    _fake_review(monkeypatch, campaign, failing=set())
    run_campaign(campaign.protocol_path, campaign.results_dir, resume=True)
    assert sum(len(outcomes) for outcomes in _reviewed(campaign).values()) == 2 * 3 * 8 + 3


def test_resume_refuses_a_case_that_used_every_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    campaign = build(tmp_path / "campaign", clean=4, defective=4, synthetic=False)
    flaky = next(case for case in _issues(campaign) if case.endswith("003"))
    _fake_review(monkeypatch, campaign, failing={flaky})
    ceiling = json.loads(campaign.manifest_path.read_bytes())["max_attempts_per_case"]
    for attempt in range(ceiling):
        with pytest.raises(ValueError, match="6 reviews failed"):
            run_campaign(campaign.protocol_path, campaign.results_dir, resume=attempt > 0)

    with pytest.raises(ValueError, match=f"{flaky} would exceed max_attempts_per_case"):
        run_campaign(campaign.protocol_path, campaign.results_dir, resume=True)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("commit", "resume from the commit it was recorded on"),
        ("result", "does not match this campaign"),
        ("receipt", "missing its result set or receipt"),
        ("log", "attempt log does not cover the saved reviews"),
        ("both", "needs a reason"),
    ],
)
def test_resume_refuses_a_saved_run_that_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str, message: str
) -> None:
    campaign = build(tmp_path / "campaign", clean=4, defective=4, synthetic=False)
    _fake_review(monkeypatch, campaign, failing=set())
    run_campaign(campaign.protocol_path, campaign.results_dir)
    result = campaign.results_dir / "repeat-001-anthropic.json"
    receipt = result.with_suffix(".receipt.json")
    if change == "commit":
        monkeypatch.setattr("mergecraft.evals.benchmark.VERIFIER_RUBRIC_VERSION", "other")
    elif change == "result":
        result.write_text(result.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    elif change == "receipt":
        receipt.unlink()
    elif change == "log":
        (campaign.root / "attempts.jsonl").unlink()
    else:
        result.unlink()
        receipt.unlink()

    with pytest.raises(ValueError, match=message):
        run_campaign(campaign.protocol_path, campaign.results_dir, resume=True)
