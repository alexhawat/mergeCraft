"""Inventory mergeCraft branches and optionally clean up reviewed candidates.

Exports:
    classify: Pure precedence rules for a branch snapshot.
    main: Command-line entry point. Defaults to a read-only report.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

REPO = "alexhawat/mergeCraft"
CATEGORIES = ("protected", "open-pr-head", "merged", "measure", "stale-unmerged", "active-unmerged")
PROTECTED = {"main", "test", "dep_test", "HEAD"}
PREFIXES = (
    "release/",
    "pre-",
    "chore/release-merge-back-",
    "chore/sync-",
    "sync/",
    "sync-",
    "archive/",
)
Heads = set[tuple[str, str]]


def classify(
    name: str, protected: bool, heads: Heads, merged: bool, age: timedelta, stale_days: int
) -> str:
    """Assign a category, conservatively retaining names shared by fork PRs."""
    if protected or name in PROTECTED or name.startswith(PREFIXES):
        return "protected"
    if any(ref == name for _, ref in heads):
        return "open-pr-head"
    if merged:
        return "merged"
    if name.startswith("measure/"):
        return "measure"
    if age > timedelta(days=stale_days):
        return "stale-unmerged"
    return "active-unmerged"


class ApiError(Exception):
    """Expose only the HTTP status, never raw gh output."""


def _request(path: str, *, paged: bool = False, delete: bool = False) -> str:
    """Restrict requests to the fixed repository on github.com."""
    cmd = ["gh", "api", "--hostname", "github.com", "--method", "DELETE" if delete else "GET"]
    if paged:
        cmd.append("--paginate")
    result = subprocess.run(
        [*cmd, f"repos/{REPO}/{path}"], capture_output=True, text=True, timeout=60, check=False
    )
    if result.returncode:
        match = re.search(r"\(HTTP (\d{3})\)", result.stderr)
        raise ApiError(match[1] if match else "unknown")
    return result.stdout


def _pages(path: str) -> list[dict[str, Any]]:
    """Read both gh's concatenated JSON arrays and its merged array format."""
    raw = _request(path, paged=True).strip()
    if not raw:
        raise ValueError("empty response")
    decoder = json.JSONDecoder()
    entries: list[dict[str, Any]] = []
    while raw:
        page, end = decoder.raw_decode(raw)
        if not isinstance(page, list):
            raise ValueError("expected array")
        entries.extend(page)
        raw = raw[end:].lstrip()
    return entries


def _open_heads() -> Heads:
    """Include heads from forks, even if the source repository was removed."""
    heads: Heads = set()
    for pull in _pages("pulls?state=open&per_page=100"):
        head = pull["head"]
        ref = head["ref"]
        if not isinstance(ref, str) or not ref:
            raise ValueError("missing PR head")
        repo = head["repo"]
        heads.add((repo["full_name"] if repo else "", ref))
    return heads


@dataclass(frozen=True)
class Comparison:
    """Branch distance from one base."""

    ahead: int
    behind: int


def _compare(base: str, tip: str) -> Comparison:
    """Require a coherent ancestry result before inferring merged status."""
    result = json.loads(_request(f"compare/{base}...{tip}"))
    ahead, behind = result["ahead_by"], result["behind_by"]
    if type(ahead) is not int or type(behind) is not int or min(ahead, behind) < 0:
        raise ValueError("invalid distance")
    expected = {
        (False, False): "identical",
        (True, False): "ahead",
        (False, True): "behind",
        (True, True): "diverged",
    }
    if result["status"] != expected[ahead > 0, behind > 0]:
        raise ValueError("inconsistent comparison")
    return Comparison(ahead, behind)


@dataclass(frozen=True)
class Branch:
    """Report one immutable observation of a branch."""

    name: str
    owner: str
    category: str
    age_days: int
    tip: str
    main: Comparison
    test: Comparison


def _snapshot(data: dict[str, Any], heads: Heads, now: datetime, stale_days: int) -> Branch:
    """Compare by SHA so that a moving ref never combines two different tips."""
    name, tip = data["name"], data["commit"]["sha"]
    if not isinstance(name, str) or not name or not re.fullmatch("[a-f0-9]{40}", tip):
        raise ValueError("invalid branch")
    commit = json.loads(_request(f"commits/{tip}"))
    age = now - datetime.fromisoformat(commit["commit"]["committer"]["date"])
    main, test = _compare("main", tip), _compare("test", tip)
    merged = not main.ahead or not test.ahead
    category = classify(name, data["protected"] is not False, heads, merged, age, stale_days)
    return Branch(name, name.partition("/")[0], category, age.days, tip, main, test)


def _inventory(stale_days: int) -> list[Branch]:
    """Collect and deterministically order the whole report before any writes."""
    heads = _open_heads()
    now = datetime.now(UTC)
    rows = [_snapshot(data, heads, now, stale_days) for data in _pages("branches?per_page=100")]
    if len({row.name for row in rows}) != len(rows):
        raise ValueError("duplicate branch")
    return sorted(rows, key=lambda row: (CATEGORIES.index(row.category), -row.age_days, row.name))


def _report(rows: list[Branch], as_json: bool) -> None:
    """Emit category counts and branch details."""
    counter = Counter(row.category for row in rows)
    counts = {category: counter[category] for category in CATEGORIES}
    if as_json:
        print(
            json.dumps(
                {"counts": counts, "branches": [asdict(row) for row in rows]}, sort_keys=True
            )
        )
        return
    print("  ".join(f"{key}={value}" for key, value in counts.items()))
    print("CATEGORY AGE_DAYS OWNER MAIN(+/-) TEST(+/-) TIP BRANCH")
    for row in rows:
        print(
            row.category,
            row.age_days,
            row.owner,
            f"{row.main.ahead}/{row.main.behind}",
            f"{row.test.ahead}/{row.test.behind}",
            row.tip,
            row.name,
        )


ERRORS = (
    OSError,
    subprocess.SubprocessError,
    ApiError,
    ValueError,
    KeyError,
    TypeError,
    OverflowError,
)


def _eligible(row: Branch, args: argparse.Namespace) -> bool:
    """Apply exclusions to names as well as categories, including merged measures."""
    if row.name.startswith("measure/") and not args.include_measure:
        return False
    return row.category in {"merged", "measure"} or (
        row.category == "stale-unmerged" and args.include_stale_unmerged
    )


def _delete(row: Branch) -> str:
    """Check current eligibility, open heads and the exact ref before each write."""
    encoded = quote(row.name, safe="")
    if (
        row.category == "merged"
        and _compare("main", row.tip).ahead
        and _compare("test", row.tip).ahead
    ):
        return "skipped"
    heads = _open_heads()
    current = json.loads(_request(f"branches/{encoded}"))
    if current["name"] != row.name or current["commit"]["sha"] != row.tip:
        return "skipped"
    if current["protected"] is not False or any(ref == row.name for _, ref in heads):
        return "skipped"
    try:
        _request(f"git/refs/heads/{encoded}", delete=True)
    except ApiError as exc:
        if str(exc) in {"409", "422"}:
            return "skipped"
        raise
    return "deleted"


def _apply(rows: list[Branch], args: argparse.Namespace) -> int:
    """Keep receipts for attempted refs, stopping on an unexpected API failure."""
    receipt: dict[str, list[str]] = {"deleted": [], "skipped": [], "failed": []}
    candidates = [row for row in rows if _eligible(row, args)]
    for index, row in enumerate(candidates[: args.limit]):
        if index:
            time.sleep(1)
        try:
            outcome = _delete(row)
        except ERRORS:
            receipt["failed"].append(row.name)
            break
        receipt[outcome].append(row.name)
    print(json.dumps(receipt, sort_keys=True))
    return int(bool(receipt["failed"]))


def main(argv: list[str] | None = None) -> int:
    """Report repository branch status or fail closed on incomplete input."""
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--stale-days", default=30, type=int)
    parser.add_argument(
        "--apply", action="store_true", help="Delete candidates (human operators only)"
    )
    parser.add_argument("--confirm-repo", choices=[REPO])
    parser.add_argument("--include-stale-unmerged", action="store_true")
    parser.add_argument("--include-measure", action="store_true")
    parser.add_argument(
        "--limit", default=50, type=int, help="Maximum deletion attempts (default: 50)"
    )
    args = parser.parse_args(argv)
    if args.apply and args.confirm_repo != REPO:
        parser.error(f"--apply requires --confirm-repo {REPO}")
    if args.limit < 1 or not 1 <= args.stale_days <= timedelta.max.days:
        parser.error("limit and stale-days must be positive and within range")
    try:
        rows = _inventory(args.stale_days)
    except ERRORS:
        print(
            "Branch inventory failed. Check gh authentication and API availability.",
            file=sys.stderr,
        )
        return 1
    if args.apply:
        return _apply(rows, args)
    _report(rows, args.json)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
