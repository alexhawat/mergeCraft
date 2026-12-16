#!/usr/bin/env python3
"""Measure CI runner-minutes per head SHA from the GitHub Actions API.

GitHub bills each job's duration rounded up to a whole minute. This report
sums, per head SHA, every job of every workflow run for that SHA and groups
the heads as:

* ``pull_request_into_test``: a pull request into ``test`` (all
  ``pull_request`` and ``pull_request_target`` runs);
* ``promotion_head``: a promotion pull request into ``main`` (its
  ``pull_request`` runs);
* ``push_to_main``: the push to ``main`` after a promotion merge commit (its
  ``push`` runs).

It also reports the p90 wall time of the ``CI (test tier)`` workflow runs on
the sampled pull requests into ``test``. The median runner-minutes per head
are compared with the plan's targets.

Reading the Actions API needs ``GITHUB_TOKEN`` or ``GH_TOKEN`` (the token only
needs ``actions: read`` and ``contents: read``). The token is never logged.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

DEFAULT_REPOSITORY = "alexhawat/mergeCraft"
API_ROOT = "https://api.github.com"
TEST_TIER_WORKFLOW = ".github/workflows/ci-test.yml"
TEST_TIER_NAME = "CI (test tier)"

GROUP_EVENTS: dict[str, frozenset[str]] = {
    "pull_request_into_test": frozenset({"pull_request", "pull_request_target"}),
    "promotion_head": frozenset({"pull_request"}),
    "push_to_main": frozenset({"push"}),
}

# Plan targets in runner-minutes per head. The W0 baseline measured 24, 114
# and 124 minutes against the re-score's 22, 121 and 94-100; the push-to-main
# baseline was 24% above the 100 upper bound, so its target was scaled by the
# same ratio (45 * 124 / 97 ~= 57.5).
TARGETS: dict[str, float] = {
    "pull_request_into_test": 35.0,
    "promotion_head": 75.0,
    "push_to_main": 57.5,
}
TEST_TIER_TARGET_MINUTES = 10.0

FetchJson = Callable[[str], Any]


@dataclass(frozen=True, slots=True)
class HeadSample:
    """One head SHA and its grouped runner-minutes."""

    label: str
    sha: str
    group: str
    runs: list[dict[str, Any]]
    jobs_by_run: dict[int, list[dict[str, Any]]]


def _parse_time(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    return datetime.fromisoformat(text)


def billed_minutes(started_at: str, completed_at: str) -> int:
    """Round one job's elapsed time up to GitHub's whole-minute billing."""
    seconds = (_parse_time(completed_at) - _parse_time(started_at)).total_seconds()
    if seconds < 0:
        raise ValueError("completed_at precedes started_at")
    return math.ceil(seconds / 60)


def job_minutes(job: Mapping[str, Any]) -> int | None:
    """Return a completed job's billed minutes, or ``None`` when it did not run."""
    if str(job.get("conclusion") or "") == "skipped":
        return None
    started = job.get("started_at")
    completed = job.get("completed_at")
    if not isinstance(started, str) or not isinstance(completed, str):
        return None
    if not started or not completed:
        return None
    return billed_minutes(started, completed)


def run_total_minutes(jobs: Sequence[Mapping[str, Any]]) -> int:
    """Sum the billed minutes of every job that ran in one workflow run."""
    return sum(minutes for job in jobs if (minutes := job_minutes(job)) is not None)


def job_totals(jobs: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Sum billed minutes per job display name for one workflow run."""
    totals: dict[str, int] = {}
    for job in jobs:
        minutes = job_minutes(job)
        if minutes is None:
            continue
        name = str(job.get("name") or "unnamed job")
        totals[name] = totals.get(name, 0) + minutes
    return totals


def select_group_runs(runs: Sequence[Mapping[str, Any]], group: str) -> list[dict[str, Any]]:
    """Select the completed workflow runs of one group by event."""
    if group not in GROUP_EVENTS:
        raise KeyError(f"unknown group {group!r}")
    events = GROUP_EVENTS[group]
    selected: list[dict[str, Any]] = []
    for run in runs:
        if str(run.get("event") or "") not in events:
            continue
        status = run.get("status")
        if status not in (None, "completed"):
            continue
        selected.append(dict(run))
    return selected


def total_minutes(
    runs: Sequence[Mapping[str, Any]],
    jobs_by_run: Mapping[int, Sequence[Mapping[str, Any]]],
) -> int:
    """Sum billed minutes over all selected runs of one head SHA."""
    total = 0
    for run in runs:
        run_id = int(run["id"])
        total += run_total_minutes(jobs_by_run.get(run_id, []))
    return total


def job_minutes_totals(
    runs: Sequence[Mapping[str, Any]],
    jobs_by_run: Mapping[int, Sequence[Mapping[str, Any]]],
) -> dict[str, int]:
    """Sum billed minutes per job name over all selected runs of one head SHA."""
    totals: dict[str, int] = {}
    for run in runs:
        run_id = int(run["id"])
        for name, minutes in job_totals(jobs_by_run.get(run_id, [])).items():
            totals[name] = totals.get(name, 0) + minutes
    return {name: totals[name] for name in sorted(totals)}


def median_minutes(values: Sequence[float]) -> float | None:
    """Return the median of the samples, or ``None`` for no samples."""
    return float(statistics.median(values)) if values else None


def p90_minutes(durations: Sequence[float]) -> float | None:
    """Return the nearest-rank 90th percentile, or ``None`` for no samples."""
    if not durations:
        return None
    ordered = sorted(durations)
    index = max(0, math.ceil(0.9 * len(ordered)) - 1)
    return float(ordered[index])


class GitHubClient:
    """Small read-only Actions API client; the token is never logged."""

    def __init__(self, repo: str, token: str, *, fetch_json: FetchJson | None = None) -> None:
        self.repo = repo
        self._token = token
        self._fetch_json = fetch_json

    def get_json(self, path: str) -> Any:
        if self._fetch_json is not None:
            return self._fetch_json(path)
        request = urllib.request.Request(
            f"{API_ROOT}/{path}",
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "Authorization": f"Bearer {self._token}",
                "User-Agent": "mergecraft-ci-cost-report",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.load(response)
        except (urllib.error.HTTPError, OSError, ValueError) as exc:
            raise RuntimeError(f"Actions API read failed for {path}: {exc}") from exc

    def runs_for_head(self, sha: str) -> list[dict[str, Any]]:
        payload = self.get_json(f"repos/{self.repo}/actions/runs?head_sha={sha}&per_page=100")
        runs = payload.get("workflow_runs") if isinstance(payload, dict) else None
        return [run for run in runs or [] if isinstance(run, dict)]

    def jobs_for_run(self, run_id: int) -> list[dict[str, Any]]:
        jobs: list[dict[str, Any]] = []
        page = 1
        while True:
            payload = self.get_json(
                f"repos/{self.repo}/actions/runs/{run_id}/jobs?per_page=100&filter=all&page={page}"
            )
            batch = payload.get("jobs") if isinstance(payload, dict) else None
            if not isinstance(batch, list):
                raise RuntimeError(f"unreadable jobs payload for run {run_id}")
            jobs.extend(job for job in batch if isinstance(job, dict))
            if len(batch) < 100:
                break
            page += 1
        return jobs


def _sample_pull_requests(
    client: GitHubClient,
    *,
    base: str,
    count: int,
    since: datetime | None,
    head_branch: str | None = None,
) -> list[dict[str, Any]]:
    payload = client.get_json(
        f"repos/{client.repo}/pulls?state=closed&base={base}"
        "&sort=updated&direction=desc&per_page=100"
    )
    if not isinstance(payload, list):
        raise RuntimeError(f"unreadable pull request listing for base {base}")
    merged: list[dict[str, Any]] = []
    for pr in payload:
        if not isinstance(pr, dict) or not pr.get("merged_at"):
            continue
        if head_branch is not None:
            head = pr.get("head") if isinstance(pr.get("head"), dict) else {}
            if str(head.get("ref") or "") != head_branch:
                continue
        if since is not None:
            merged_at = _parse_time(str(pr["merged_at"]))
            if merged_at < since:
                continue
        merged.append(pr)
    merged.sort(key=lambda pr: str(pr.get("merged_at") or ""), reverse=True)
    return merged[:count]


def _head_sample(
    client: GitHubClient,
    *,
    label: str,
    sha: str,
    group: str,
) -> HeadSample:
    runs = select_group_runs(client.runs_for_head(sha), group)
    jobs_by_run = {int(run["id"]): client.jobs_for_run(int(run["id"])) for run in runs}
    return HeadSample(label=label, sha=sha, group=group, runs=runs, jobs_by_run=jobs_by_run)


def _test_tier_durations(client: GitHubClient, shas: Sequence[str]) -> list[float]:
    durations: list[float] = []
    for sha in shas:
        for run in client.runs_for_head(sha):
            path = str(run.get("path") or "").split("@", 1)[0]
            name = str(run.get("name") or "")
            if path != TEST_TIER_WORKFLOW and name != TEST_TIER_NAME:
                continue
            if str(run.get("event") or "") != "pull_request":
                continue
            created = run.get("created_at")
            updated = run.get("updated_at")
            if not isinstance(created, str) or not isinstance(updated, str):
                continue
            seconds = (_parse_time(updated) - _parse_time(created)).total_seconds()
            durations.append(seconds / 60)
    return durations


def build_report(
    client: GitHubClient,
    *,
    sample: int = 10,
    promotions: int = 2,
    since: datetime | None = None,
) -> dict[str, Any]:
    """Read the live API and return the grouped cost report."""
    prs = _sample_pull_requests(client, base="test", count=sample, since=since)
    promotion_prs = _sample_pull_requests(
        client, base="main", count=promotions, since=None, head_branch="test"
    )
    samples: list[HeadSample] = []
    for pr in prs:
        pr_head = pr.get("head") if isinstance(pr.get("head"), dict) else {}
        sha = str(pr_head.get("sha") or "")
        if sha:
            samples.append(
                _head_sample(
                    client,
                    label=f"PR #{pr.get('number')}",
                    sha=sha,
                    group="pull_request_into_test",
                )
            )
    for pr in promotion_prs:
        number = pr.get("number")
        pr_head = pr.get("head") if isinstance(pr.get("head"), dict) else {}
        head_sha = str(pr_head.get("sha") or "")
        merge_sha = str(pr.get("merge_commit_sha") or "")
        if head_sha:
            samples.append(
                _head_sample(
                    client,
                    label=f"promotion #{number} head",
                    sha=head_sha,
                    group="promotion_head",
                )
            )
        if merge_sha:
            samples.append(
                _head_sample(
                    client,
                    label=f"promotion #{number} push",
                    sha=merge_sha,
                    group="push_to_main",
                )
            )
    groups: dict[str, Any] = {}
    for group in ("pull_request_into_test", "promotion_head", "push_to_main"):
        group_samples = [item for item in samples if item.group == group]
        totals = [total_minutes(item.runs, item.jobs_by_run) for item in group_samples]
        job_totals_all: dict[str, int] = {}
        for item in group_samples:
            for name, minutes in job_minutes_totals(item.runs, item.jobs_by_run).items():
                job_totals_all[name] = job_totals_all.get(name, 0) + minutes
        median = median_minutes(totals)
        target = TARGETS[group]
        groups[group] = {
            "count": len(totals),
            "minutes": totals,
            "median": median,
            "mean": float(statistics.mean(totals)) if totals else None,
            "target": target,
            "within_target": median is not None and median <= target,
            "job_totals": dict(
                sorted(job_totals_all.items(), key=lambda item: (-item[1], item[0]))
            ),
            "samples": [
                {
                    "label": item.label,
                    "sha": item.sha,
                    "total_minutes": total_minutes(item.runs, item.jobs_by_run),
                    "runs": [
                        {
                            "id": run.get("id"),
                            "name": run.get("name"),
                            "event": run.get("event"),
                            "path": run.get("path"),
                            "conclusion": run.get("conclusion"),
                        }
                        for run in item.runs
                    ],
                }
                for item in group_samples
            ],
        }
    test_shas = [item.sha for item in samples if item.group == "pull_request_into_test"]
    test_durations = _test_tier_durations(client, test_shas)
    test_p90 = p90_minutes(test_durations)
    return {
        "groups": groups,
        "test_tier": {
            "count": len(test_durations),
            "durations_minutes": test_durations,
            "p90_minutes": test_p90,
            "target": TEST_TIER_TARGET_MINUTES,
            "within_target": test_p90 is not None and test_p90 <= TEST_TIER_TARGET_MINUTES,
        },
    }


def _render_text(report: Mapping[str, Any]) -> str:
    lines = ["CI cost report (runner-minutes per head, GitHub whole-minute billing)"]
    for group, data in report["groups"].items():
        median = data["median"]
        median_text = "n/a" if median is None else f"{median:g}"
        status = "OK" if data["within_target"] else "ABOVE TARGET"
        lines.append(
            f"{group}: n={data['count']} median={median_text} target<={data['target']:g} {status}"
        )
        lines.append(f"  minutes={data['minutes']}")
        for name, minutes in list(data["job_totals"].items())[:10]:
            lines.append(f"    {minutes:4d}  {name}")
    tier = report["test_tier"]
    p90 = tier["p90_minutes"]
    p90_text = "n/a" if p90 is None else f"{p90:.1f}"
    status = "OK" if tier["within_target"] else "ABOVE TARGET"
    lines.append(
        f"CI (test tier) p90={p90_text} min target<={tier['target']:g} {status} (n={tier['count']})"
    )
    return "\n".join(lines)


def _token() -> str:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        raise RuntimeError("GITHUB_TOKEN or GH_TOKEN is required to read the Actions API")
    return token


def _parse_since(value: str | None) -> datetime | None:
    if not value:
        return None
    return _parse_time(value)


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--repo",
        default=os.environ.get("GITHUB_REPOSITORY", DEFAULT_REPOSITORY),
        help="owner/name of the repository",
    )
    parser.add_argument("--sample", type=int, default=10, help="pull requests into test to sample")
    parser.add_argument("--promotions", type=int, default=2, help="recent promotions to sample")
    parser.add_argument(
        "--since",
        default=None,
        help="only count pull requests into test merged at or after this ISO 8601 time",
    )
    parser.add_argument("--json", action="store_true", help="print the full JSON report")
    return parser.parse_args(argv)


def main(
    argv: Sequence[str] | None = None,
    *,
    fetch_json: FetchJson | None = None,
    token: str | None = None,
) -> int:
    """Fetch the live report, print it and return 0; return 2 when it cannot run."""
    args = _parse_args(argv)
    try:
        client = GitHubClient(args.repo, token or _token(), fetch_json=fetch_json)
        report = build_report(
            client,
            sample=args.sample,
            promotions=args.promotions,
            since=_parse_since(args.since),
        )
    except (RuntimeError, OSError) as exc:
        print(f"ci_cost_report: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(_render_text(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
