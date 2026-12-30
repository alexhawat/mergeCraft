"""A small synthetic index for the query tests, built without the sync."""

from __future__ import annotations

import importlib
import importlib.util
from typing import TYPE_CHECKING, Any

from mergecraft.history.index import build_index_from_records
from mergecraft.history.record import (
    FindingReply,
    HistoryFinding,
    HistoryRecord,
    PullRequestPart,
    ReviewRound,
)
from mergecraft.review_taxonomy import finding_fingerprint

if TYPE_CHECKING:
    from pathlib import Path

REPOSITORY = "acme/demo"
WEB = f"https://github.com/{REPOSITORY}"
SYNC_COMMAND = "mergecraft history sync"

RETRY_PATH = "src/mcp/client.py"
RETRY_TEXT = "The retry budget is never reset, so the second call fails at once."
RETRY_FP = finding_fingerprint(path=RETRY_PATH, body=RETRY_TEXT)
TIMEOUT_TEXT = "The timeout is read twice."
TIMEOUT_FP = finding_fingerprint(path=RETRY_PATH, body=TIMEOUT_TEXT)
LOOP_PATH = "src/mcp_other.py"
LOOP_TEXT = "This retry loop has no upper budget."
LOOP_FP = finding_fingerprint(path=LOOP_PATH, body=LOOP_TEXT)
CACHE_PATH = "src/cache.py"
CACHE_TEXT = "The cache key ignores the tenant."
CACHE_FP = finding_fingerprint(path=CACHE_PATH, body=CACHE_TEXT)
CACHE_REPLY = "This is a false positive, the tenant is in the prefix."


class LazyModule:
    """Import a module on first use, so a missing one fails an assertion in the test."""

    def __init__(self, name: str) -> None:
        self._name = name

    def __getattr__(self, attribute: str) -> Any:
        assert importlib.util.find_spec(self._name) is not None, f"{self._name} is missing"
        return getattr(importlib.import_module(self._name), attribute)


def finding(path: str, text: str, *, pull: int, comment: int, **fields: Any) -> HistoryFinding:
    """Return one published finding with its own comment link."""
    values: dict[str, Any] = {
        "fingerprint": finding_fingerprint(path=path, body=text),
        "path": path,
        "line": 12,
        "text": text,
        "url": f"{WEB}/pull/{pull}#discussion_r{comment}",
        "state": "open",
        "outcome": "unknown",
        "first_round": 1,
        "last_round": 1,
    }
    return HistoryFinding(**(values | fields))


def reply(text: str, *, login: str = "octo-dev", kind: str = "human") -> FindingReply:
    """Return one thread reply."""
    return FindingReply.model_validate(
        {
            "author_login": login,
            "author_kind": kind,
            "created_at": "2026-01-01T12:00:00Z",
            "text": text,
        }
    )


def review_round(pull: int, index: int, verdict: str, *, day: str) -> ReviewRound:
    """Return one review round of ``pull``."""
    review_id = pull * 1000 + index
    return ReviewRound.model_validate(
        {
            "review_id": review_id,
            "round_index": index,
            "submitted_at": f"{day}T10:00:00Z",
            "verdict": verdict,
            "commit_sha": f"{index}" * 40,
            "url": f"{WEB}/pull/{pull}#pullrequestreview-{review_id}",
        }
    )


def record(
    number: int,
    *findings: HistoryFinding,
    title: str = "Tidy up",
    day: str = "2026-01-03",
    merged: bool = True,
    rounds: list[ReviewRound] | None = None,
    incomplete: bool = False,
) -> HistoryRecord:
    """Return the record of one pull request."""
    return HistoryRecord(
        repository=REPOSITORY,
        synced_at="2026-03-01T00:00:00Z",
        pull_request=PullRequestPart(
            number=number,
            title=title,
            state="closed" if merged else "open",
            merged=merged,
            merged_at=f"{day}T09:00:00Z" if merged else None,
            base_ref="main",
            head_sha="a" * 40,
            author_login="octo-dev",
            url=f"{WEB}/pull/{number}",
            updated_at=f"{day}T10:00:00Z",
            incomplete=incomplete,
        ),
        rounds=rounds or [],
        findings=list(findings),
    )


def demo_records(*, cache_reply: str = CACHE_REPLY) -> list[HistoryRecord]:
    """Return three pull requests that answer the questions the tests ask."""
    return [
        record(
            7,
            finding(
                RETRY_PATH,
                RETRY_TEXT,
                pull=7,
                comment=701,
                state="resolved-by-change",
                outcome="fixed",
                category="Stability & Availability",
                severity="Major",
                last_round=2,
                replies=[reply("Good catch, reset it per attempt.")],
            ),
            title="Reset the retry counter",
            day="2026-01-03",
            rounds=[
                review_round(7, 1, "request_changes", day="2026-01-01"),
                review_round(7, 2, "approve", day="2026-01-02"),
            ],
        ),
        record(
            8,
            finding(
                CACHE_PATH,
                CACHE_TEXT,
                pull=8,
                comment=801,
                state="disputed",
                outcome="rejected",
                category="Security & Privacy",
                severity="Minor",
                replies=[reply(cache_reply)],
            ),
            title="Cache tenant lookups",
            day="2026-01-20",
            merged=False,
            rounds=[review_round(8, 1, "request_changes", day="2026-01-19")],
        ),
        record(
            9,
            finding(RETRY_PATH, RETRY_TEXT, pull=9, comment=901, outcome="ignored"),
            finding(RETRY_PATH, TIMEOUT_TEXT, pull=9, comment=902, outcome="fixed"),
            finding(LOOP_PATH, LOOP_TEXT, pull=9, comment=903, outcome="stale"),
            title="Move the client",
            day="2026-02-10",
            rounds=[review_round(9, 1, "comment", day="2026-02-09")],
        ),
    ]


def build_index(index_path: Path, records: list[HistoryRecord]) -> Path:
    """Write ``records`` as an index file and return its path."""
    index_path.parent.mkdir(parents=True, exist_ok=True)
    source = index_path.with_suffix(".jsonl")
    source.write_text("".join(f"{item.model_dump_json()}\n" for item in records), encoding="utf-8")
    build_index_from_records(source, index_path)
    source.unlink()
    return index_path


def keys(result: Any) -> list[tuple[int, str | None]]:
    """Return the pull request and fingerprint of every returned record, in order."""
    return [(item.citation.pr_number, item.citation.fingerprint) for item in result.records]
