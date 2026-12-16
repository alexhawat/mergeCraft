"""CI cost report: GitHub's whole-minute job billing and per-head grouping."""

from __future__ import annotations

import importlib
import sys
from typing import Any

import pytest
from tests.ci.workflow_support import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts" / "ci_cost_report.py"

pytestmark = pytest.mark.xfail(reason="green after W3", strict=True)


def _module() -> Any:
    assert SCRIPT.is_file(), f"{SCRIPT.relative_to(REPO_ROOT)} is missing"
    if str(REPO_ROOT / "scripts") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
    return importlib.import_module("ci_cost_report")


def _job(
    name: str, started: str, completed: str, *, conclusion: str | None = "success"
) -> dict[str, Any]:
    return {
        "name": name,
        "status": "completed",
        "conclusion": conclusion,
        "started_at": started,
        "completed_at": completed,
    }


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (1, 1),
        (59, 1),
        (60, 1),
        (61, 2),
        (120, 2),
        (121, 3),
    ],
)
def test_billed_minutes_round_each_job_up_to_a_whole_minute(seconds: int, expected: int) -> None:
    from datetime import UTC, datetime, timedelta

    module = _module()
    start_dt = datetime(2026, 12, 14, 19, 24, tzinfo=UTC)
    completed = (start_dt + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert module.billed_minutes("2026-12-14T19:24:00Z", completed) == expected


def test_skipped_and_unfinished_jobs_are_not_billed() -> None:
    module = _module()
    jobs = [
        _job("done", "2026-12-14T19:24:00Z", "2026-12-14T19:25:01Z"),
        _job("skipped", "2026-12-14T19:24:00Z", "2026-12-14T19:24:05Z", conclusion="skipped"),
        {
            "name": "queued",
            "status": "queued",
            "conclusion": None,
            "started_at": None,
            "completed_at": None,
        },
    ]
    assert module.run_total_minutes(jobs) == 2
    totals = module.job_totals(jobs)
    assert totals == {"done": 2}


@pytest.mark.parametrize(
    ("group", "expected", "events"),
    [
        (
            "pull_request_into_test",
            {"pr", "prt"},
            {"pull_request", "pull_request_target"},
        ),
        ("promotion_head", {"pr"}, {"pull_request"}),
        ("push_to_main", {"push"}, {"push"}),
    ],
)
def test_group_selection_uses_the_documented_events(
    group: str, expected: set[str], events: set[str]
) -> None:
    module = _module()
    runs = [
        {
            "id": 1,
            "name": "pr",
            "event": "pull_request",
            "status": "completed",
            "conclusion": "success",
        },
        {
            "id": 2,
            "name": "prt",
            "event": "pull_request_target",
            "status": "completed",
            "conclusion": "success",
        },
        {"id": 3, "name": "push", "event": "push", "status": "completed", "conclusion": "success"},
        {
            "id": 4,
            "name": "manual",
            "event": "workflow_dispatch",
            "status": "completed",
            "conclusion": "success",
        },
    ]
    selected = module.select_group_runs(runs, group)
    assert {run["name"] for run in selected} == expected
    assert set(module.GROUP_EVENTS[group]) == events


def test_recorded_payload_shaped_jobs_sum_per_head_and_median() -> None:
    module = _module()
    jobs_by_run = {
        1: [
            _job("Verify (test tier)", "2026-12-14T19:24:00Z", "2026-12-14T19:29:01Z"),
            _job("mergecraft review", "2026-12-14T19:24:00Z", "2026-12-14T19:30:00Z"),
        ],
        2: [
            _job("close-referenced-issues", "2026-12-14T19:24:00Z", "2026-12-14T19:24:07Z"),
        ],
    }
    runs = [
        {
            "id": 1,
            "name": "ci",
            "event": "pull_request",
            "status": "completed",
            "conclusion": "success",
        },
        {
            "id": 2,
            "name": "close",
            "event": "pull_request_target",
            "status": "completed",
            "conclusion": "success",
        },
        {
            "id": 3,
            "name": "push",
            "event": "push",
            "status": "completed",
            "conclusion": "success",
        },
    ]
    selected = module.select_group_runs(runs, "pull_request_into_test")
    assert module.total_minutes(selected, jobs_by_run) == 13
    assert module.job_minutes_totals(selected, jobs_by_run) == {
        "Verify (test tier)": 6,
        "mergecraft review": 6,
        "close-referenced-issues": 1,
    }
    assert module.median_minutes([10, 20, 30]) == 20
    assert module.median_minutes([]) is None
    assert module.p90_minutes([1.0, 2.0, 10.0]) == 10.0


def test_make_target_runs_the_script() -> None:
    assert SCRIPT.is_file()
    makefile = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
    assert "ci-cost-report:" in makefile
    assert (
        "scripts/ci_cost_report.py" in makefile.split("ci-cost-report:", 1)[1].split("\n\n", 1)[0]
    )
