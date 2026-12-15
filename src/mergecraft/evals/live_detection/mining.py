"""Classify merged PRs into bug vs clean detection cases."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

from mergecraft.evals.live_detection.schema import BugLocation, DetectionCaseRecord
from mergecraft.utils.git_hardening import git_argv

if TYPE_CHECKING:
    from pathlib import Path

_REVERT_PR_IN_TITLE: Final[re.Pattern[str]] = re.compile(
    r"revert.*#(\d+)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class PrSnapshot:
    """Merge metadata for one pull request."""

    repo: str
    number: int
    merge_sha: str
    merged_at: datetime
    title: str
    changed_paths: tuple[str, ...]


@dataclass(frozen=True)
class MiningConfig:
    """Parameters for bug vs clean classification."""

    window_days: int = 30
    repo: str = "alexhawat/mergeCraft"


def _run_git(repo_root: Path, *args: str) -> str:
    proc = subprocess.run(
        git_argv(["-C", str(repo_root), *args]),
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout


def _parse_git_datetime(raw: str) -> datetime:
    # Example: 2026-12-15 11:14:29 +0000
    return datetime.strptime(raw.strip(), "%Y-%m-%d %H:%M:%S %z")


def paths_changed_in_commit(repo_root: Path, sha: str) -> tuple[str, ...]:
    parents = _run_git(repo_root, "rev-list", "--parents", "-n", "1", sha).strip().split()
    if len(parents) >= 3:
        # PR-side diff only: first parent is integration branch, second is PR head.
        out = _run_git(repo_root, "diff", "--name-only", parents[1], parents[2])
        return tuple(sorted(line.strip() for line in out.splitlines() if line.strip()))
    out = _run_git(repo_root, "diff-tree", "--no-commit-id", "--name-only", "-r", sha)
    return tuple(line.strip() for line in out.splitlines() if line.strip())


def commit_timestamp(repo_root: Path, sha: str) -> datetime:
    out = _run_git(repo_root, "show", "-s", "--format=%ci", sha)
    return _parse_git_datetime(out)


def _hunk_line_ranges(header: str) -> list[tuple[int, int]]:
    match = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", header)
    if not match:
        return []
    ranges: list[tuple[int, int]] = []
    old_start = int(match.group(1))
    old_count = int(match.group(2) or "1")
    new_start = int(match.group(3))
    new_count = int(match.group(4) or "1")
    if old_count > 0:
        ranges.append((old_start, old_start + old_count - 1))
    if new_count > 0:
        ranges.append((new_start, new_start + new_count - 1))
    return ranges


def line_ranges_touched_by_commit(
    repo_root: Path,
    sha: str,
    path: str,
) -> list[tuple[int, int]]:
    """Return inclusive line ranges added or removed in ``path`` at ``sha``."""
    parents = _run_git(repo_root, "rev-list", "--parents", "-n", "1", sha).strip().split()
    show_args: list[str] = [
        "show",
        "-m",
        "--first-parent",
        sha,
        "--unified=0",
        "--pretty=format:",
        "--",
        path,
    ]
    if len(parents) < 3:
        show_args = ["show", sha, "--unified=0", "--pretty=format:", "--", path]
    try:
        out = _run_git(repo_root, *show_args)
    except subprocess.CalledProcessError:
        return []
    ranges: list[tuple[int, int]] = []
    for line in out.splitlines():
        if line.startswith("@@"):
            ranges.extend(_hunk_line_ranges(line))
    return ranges


def ranges_overlap(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] <= b[1] and b[0] <= a[1]


def later_commit_touches_pr_lines(
    repo_root: Path,
    *,
    merge_sha: str,
    after_sha: str,
    pr_paths: tuple[str, ...],
    merged_at: datetime,
    window: timedelta,
) -> tuple[str, str, BugLocation] | None:
    """If a fix within the window touches PR lines, return fix sha and location."""
    fix_time = commit_timestamp(repo_root, after_sha)
    if fix_time <= merged_at or fix_time - merged_at > window:
        return None
    touched_path: str | None = None
    touched_range: tuple[int, int] | None = None
    for path in pr_paths:
        pr_ranges = line_ranges_touched_by_commit(repo_root, merge_sha, path)
        fix_ranges = line_ranges_touched_by_commit(repo_root, after_sha, path)
        if not pr_ranges or not fix_ranges:
            continue
        for pr_r in pr_ranges:
            for fix_r in fix_ranges:
                if ranges_overlap(pr_r, fix_r):
                    touched_path = path
                    touched_range = pr_r
                    break
            if touched_path:
                break
        if touched_path:
            break
    if touched_path is None or touched_range is None:
        return None
    loc = BugLocation(
        path=touched_path,
        start_line=touched_range[0],
        end_line=touched_range[1],
    )
    return after_sha, touched_path, loc


def find_fix_for_pr(
    repo_root: Path,
    pr: PrSnapshot,
    *,
    window: timedelta,
) -> tuple[str, list[BugLocation]] | None:
    """Locate a revert/fix commit that repairs the PR within the window."""
    revert_candidates: list[str] = []
    log = _run_git(
        repo_root,
        "log",
        f"{pr.merge_sha}..HEAD",
        "--format=%H %s",
        f"--since={pr.merged_at.isoformat()}",
    )
    for line in log.splitlines():
        if not line.strip():
            continue
        sha, _, subject = line.partition(" ")
        mentions_pr = pr.number in {int(m) for m in re.findall(r"#(\d+)", subject)}
        if mentions_pr and ("revert" in subject.lower() or "fix" in subject.lower()):
            revert_candidates.append(sha.strip())
        match = _REVERT_PR_IN_TITLE.search(subject)
        if match and int(match.group(1)) == pr.number:
            revert_candidates.append(sha.strip())
    # Also walk merge commits on paths the PR touched (fix-forward without title tag).
    for path in pr.changed_paths[:20]:
        path_log = _run_git(
            repo_root,
            "log",
            f"{pr.merge_sha}..HEAD",
            "--format=%H",
            "--",
            path,
        )
        for sha in path_log.splitlines():
            sha = sha.strip()
            if sha and sha not in revert_candidates:
                revert_candidates.append(sha)
    seen: set[str] = set()
    for sha in revert_candidates:
        if sha in seen:
            continue
        seen.add(sha)
        hit = later_commit_touches_pr_lines(
            repo_root,
            merge_sha=pr.merge_sha,
            after_sha=sha,
            pr_paths=pr.changed_paths,
            merged_at=pr.merged_at,
            window=window,
        )
        if hit is not None:
            fix_sha, _, loc = hit
            return fix_sha, [loc]
    return None


def classify_pr(
    repo_root: Path,
    pr: PrSnapshot,
    *,
    window_days: int,
) -> DetectionCaseRecord | None:
    """Return a detection case when the PR is classifiable as bug or clean."""
    window = timedelta(days=window_days)
    fix = find_fix_for_pr(repo_root, pr, window=window)
    mined_at = datetime.now(UTC).isoformat()
    if fix is not None:
        fix_sha, locations = fix
        return DetectionCaseRecord(
            case_id=f"ld-bug-pr-{pr.number}",
            kind="bug",
            repo=pr.repo,
            pr_number=pr.number,
            merge_sha=pr.merge_sha,
            fix_or_revert_sha=fix_sha,
            locations=locations,
            human_confirmed=False,
            mined_at=mined_at,
            notes=pr.title,
        )
    # Clean: no qualifying fix in the window on PR-touched paths.
    for path in pr.changed_paths[:20]:
        path_log = _run_git(
            repo_root,
            "log",
            f"{pr.merge_sha}..HEAD",
            "--format=%H",
            f"--until={(pr.merged_at + window).isoformat()}",
            "--",
            path,
        )
        if path_log.strip():
            return None
    return DetectionCaseRecord(
        case_id=f"ld-clean-pr-{pr.number}",
        kind="clean",
        repo=pr.repo,
        pr_number=pr.number,
        merge_sha=pr.merge_sha,
        fix_or_revert_sha=None,
        locations=[],
        human_confirmed=False,
        mined_at=mined_at,
        notes=pr.title,
    )


def _run_gh_json(args: list[str]) -> list[dict[str, Any]]:
    proc = subprocess.run(
        ["gh", *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return []
    import json

    data = json.loads(proc.stdout)
    if not isinstance(data, list):
        return []
    out: list[dict[str, Any]] = []
    for row in data:
        if isinstance(row, dict):
            out.append(row)
    return out


def list_merged_prs_from_github(*, repo: str, limit: int) -> list[PrSnapshot]:
    """Build snapshots via ``gh pr list`` when GitHub CLI credentials are available."""
    rows = _run_gh_json(
        [
            "pr",
            "list",
            "--repo",
            repo,
            "--state",
            "merged",
            "--limit",
            str(limit),
            "--json",
            "number,title,mergedAt,mergeCommit,files",
        ]
    )
    snapshots: list[PrSnapshot] = []
    for row in rows:
        number = int(row.get("number", 0))
        if number < 1:
            continue
        merge_raw = row.get("mergeCommit")
        merge = merge_raw if isinstance(merge_raw, dict) else {}
        merge_sha = str(merge.get("oid") or "")
        if len(merge_sha) < 7:
            continue
        merged_raw = str(row.get("mergedAt") or "")
        try:
            merged_at = datetime.fromisoformat(merged_raw.replace("Z", "+00:00"))
        except ValueError:
            merged_at = datetime.now(UTC)
        files = row.get("files") or []
        paths: list[str] = []
        if isinstance(files, list):
            for entry in files:
                if isinstance(entry, dict):
                    path = str(entry.get("path") or "").strip()
                    if path:
                        paths.append(path)
        if not paths:
            continue
        snapshots.append(
            PrSnapshot(
                repo=repo,
                number=number,
                merge_sha=merge_sha,
                merged_at=merged_at,
                title=str(row.get("title") or f"PR #{number}"),
                changed_paths=tuple(paths),
            )
        )
    return snapshots


def list_merged_prs_from_git(repo_root: Path, *, repo: str, limit: int) -> list[PrSnapshot]:
    """Build PR snapshots from ``git log`` entries that mention merged pull requests."""
    out = _run_git(
        repo_root,
        "log",
        "--merges",
        f"-{limit * 3}",
        "--format=%H%x09%s%x09%ci",
    )
    snapshots: list[PrSnapshot] = []
    for line in out.splitlines():
        sha, _tab, rest = line.partition("\t")
        if not sha:
            continue
        title, _tab2, merged_raw = rest.partition("\t")
        match = re.search(r"#(\d+)", title)
        if not match:
            continue
        number = int(match.group(1))
        paths = paths_changed_in_commit(repo_root, sha)
        if not paths:
            continue
        snapshots.append(
            PrSnapshot(
                repo=repo,
                number=number,
                merge_sha=sha,
                merged_at=_parse_git_datetime(merged_raw),
                title=title,
                changed_paths=paths,
            )
        )
        if len(snapshots) >= limit:
            break
    return snapshots


def list_merged_prs(repo_root: Path, *, repo: str, limit: int) -> list[PrSnapshot]:
    snapshots = list_merged_prs_from_github(repo=repo, limit=limit)
    if snapshots:
        return snapshots
    return list_merged_prs_from_git(repo_root, repo=repo, limit=limit)


__all__ = [
    "MiningConfig",
    "PrSnapshot",
    "classify_pr",
    "commit_timestamp",
    "find_fix_for_pr",
    "line_ranges_touched_by_commit",
    "list_merged_prs",
    "list_merged_prs_from_git",
    "list_merged_prs_from_github",
    "paths_changed_in_commit",
    "ranges_overlap",
]
