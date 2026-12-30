"""A read-only fake GitHub and the synthetic repository the history tests read.

Response shapes follow GitHub's REST issue, pull request, review and check-run
resources and the review-thread document in ``mergecraft.findings.threads``,
trimmed to the fields the code reads. All names and texts are synthetic.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

from mergecraft.evidence.packet import (
    PACKET_SCHEMA_VERSION,
    AgentMetadata,
    Decision,
    MergeEvidencePacket,
)
from mergecraft.findings.ledger import (
    DETERMINISTIC_RECORD_MARKER,
    FindingLedger,
    merge_ledger_into_comment,
)
from mergecraft.history.sources import read_history_record
from mergecraft.history.sync import SyncOptions, sync_history
from mergecraft.review_taxonomy import finding_fingerprint, stamp_finding_fingerprint
from tests.findings.support import make_finding

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.findings.lifecycle import LifecycleState
    from mergecraft.scm.protocol import ScmProvider

OWNER = "acme"
REPO = "demo"
REPOSITORY = f"{OWNER}/{REPO}"
WEB = f"https://github.com/{REPOSITORY}"
APP_SLUG = "acme-reviewer"
PUBLISHER = f"{APP_SLUG}[bot]"
SHARED_BOT = "github-actions[bot]"
HEAD = "a" * 40
FIRST_HEAD = "b" * 40
OTHER_HEAD = "c" * 40
# Assembled at run time so no scanner reads a credential out of this file.
PLANTED_SECRET = "ghp_" + "a1B2c3D4e5F6" * 3

RETRY_PATH = "src/retry.py"
RETRY_TEXT = "The retry budget is never reset, so the second call fails at once."
RETRY_FP = finding_fingerprint(path=RETRY_PATH, body=RETRY_TEXT)
DEFERRED_FP = finding_fingerprint(path="src/overflow.py", body="Over the inline budget.")
FORGED_FP = finding_fingerprint(path="src/forged.py", body="Pasted by a user.")


def record_body(
    *rows: tuple[str, LifecycleState, int, str], decision: str = "success", reason: str = ""
) -> str:
    """Return a formal review body: record marker, decision row, ledger markers."""
    book = FindingLedger()
    for fingerprint, state, round_index, recorded_at in rows:
        book.record(
            fingerprint,
            state,
            source="publish",
            round_index=round_index,
            recorded_at=recorded_at,
            reason=reason or None,
        )
    header = (
        f"{DETERMINISTIC_RECORD_MARKER}\n### mergeCraft run record\n\n"
        f"- **Decision:** `{decision}` — {decision}: synthetic\n"
    )
    return merge_ledger_into_comment(header, records=book.records())


def review(
    review_id: int,
    *,
    pull: int = 7,
    login: str = PUBLISHER,
    state: str = "COMMENTED",
    submitted_at: str = "2026-01-02T10:00:00Z",
    commit: str = HEAD,
    body: str = "",
) -> dict[str, Any]:
    """Return one REST pull request review."""
    return {
        "id": review_id,
        "user": {"login": login, "type": "Bot" if login.endswith("[bot]") else "User"},
        "body": body,
        "state": state,
        "html_url": f"{WEB}/pull/{pull}#pullrequestreview-{review_id}",
        "submitted_at": submitted_at,
        "commit_id": commit,
    }


def comment(
    body: str,
    *,
    login: str = PUBLISHER,
    path: str = RETRY_PATH,
    line: int | None = 12,
    created_at: str = "2026-01-01T10:00:00Z",
    database_id: int = 501,
    pull: int = 7,
) -> dict[str, Any]:
    """Return one GraphQL review comment; a bot is named by its bare slug there."""
    bot = login.endswith("[bot]")
    return {
        "body": body,
        "author": {
            "__typename": "Bot" if bot else "User",
            "login": login.removesuffix("[bot]"),
        },
        "path": path,
        "line": line,
        "originalLine": line,
        "url": f"{WEB}/pull/{pull}#discussion_r{database_id}",
        "createdAt": created_at,
        "databaseId": database_id,
    }


def thread(
    *comments: dict[str, Any],
    thread_id: str = "PRRT_kwDOdemo0001",
    resolved: bool = False,
    outdated: bool = False,
    total: int | None = None,
) -> dict[str, Any]:
    """Return one GraphQL review thread node."""
    return {
        "id": thread_id,
        "isResolved": resolved,
        "isOutdated": outdated,
        "comments": {
            "totalCount": len(comments) if total is None else total,
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": list(comments),
        },
    }


def retry_comment(**kwargs: Any) -> dict[str, Any]:
    """Return the publisher's inline comment for the retry finding."""
    return comment(stamp_finding_fingerprint(path=RETRY_PATH, body=RETRY_TEXT), **kwargs)


@dataclass
class FakePull:
    """One pull request and everything recorded about it."""

    number: int
    title: str = "Reset the retry budget"
    updated_at: str = "2026-01-03T10:00:00Z"
    merged_at: str | None = "2026-01-03T09:00:00Z"
    head_sha: str = HEAD
    base_ref: str = "main"
    login: str = "octo-dev"
    reviews: list[dict[str, Any]] = field(default_factory=list)
    threads: list[dict[str, Any]] = field(default_factory=list)
    threads_total: int | None = None

    def rest(self) -> dict[str, Any]:
        """Return the REST pull request resource."""
        return {
            "number": self.number,
            "title": self.title,
            "state": "closed" if self.merged_at else "open",
            "merged": bool(self.merged_at),
            "merged_at": self.merged_at,
            "updated_at": self.updated_at,
            "html_url": f"{WEB}/pull/{self.number}",
            "user": {"login": self.login, "type": "User"},
            "head": {"sha": self.head_sha},
            "base": {"ref": self.base_ref},
        }

    def issue(self) -> dict[str, Any]:
        """Return the same pull request as the issue listing shows it."""
        return {
            "number": self.number,
            "title": self.title,
            "updated_at": self.updated_at,
            "body": "",
            "pull_request": {"merged_at": self.merged_at},
        }


class FakeHistoryScm:
    """Serve reads from memory and fail the test on anything that could write."""

    def __init__(
        self, pulls: list[FakePull], *, issues: list[dict[str, Any]] | None = None
    ) -> None:
        self.pulls = {pull.number: pull for pull in pulls}
        self.issues = list(issues or [])
        self.calls: list[tuple[str, Any]] = []
        self.fail_on_pull: int | None = None

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        msg = f"sync called {name}, which is not one of the reads it may use"
        raise AssertionError(msg)

    def pulls_read(self) -> list[int]:
        """Return the distinct pull request numbers read, in first-read order."""
        return list(dict.fromkeys(arg for name, arg in self.calls if name == "list_reviews"))

    async def aclose(self) -> None:
        """Accept the caller's close."""

    async def list_issues(
        self, owner: str, repo: str, *, params: dict[str, Any]
    ) -> list[dict[str, Any]]:
        assert (owner, repo) == (OWNER, REPO)
        self.calls.append(("list_issues", dict(params)))
        rows = [*self.issues, *(pull.issue() for pull in self.pulls.values())]
        if labels := params.get("labels"):
            rows = [row for row in rows if labels in row.get("labels", [])]
        if since := params.get("since"):
            rows = [row for row in rows if row["updated_at"] >= since]
        rows.sort(key=lambda row: (row["updated_at"], row["number"]), reverse=True)
        size = int(params["per_page"])
        start = (int(params["page"]) - 1) * size
        return rows[start : start + size]

    async def get_pull(self, owner: str, repo: str, pull_number: int) -> dict[str, Any]:
        assert (owner, repo) == (OWNER, REPO)
        self.calls.append(("get_pull", pull_number))
        if pull_number == self.fail_on_pull:
            msg = "synthetic read failure"
            raise ConnectionError(msg)
        return self.pulls[pull_number].rest()

    async def list_reviews(
        self, owner: str, repo: str, pull_number: int, *, params: dict[str, Any]
    ) -> list[dict[str, Any]]:
        assert (owner, repo) == (OWNER, REPO)
        self.calls.append(("list_reviews", pull_number))
        size = int(params["per_page"])
        start = (int(params["page"]) - 1) * size
        return self.pulls[pull_number].reviews[start : start + size]

    async def list_check_runs_for_ref(self, owner: str, repo: str, ref: str) -> dict[str, Any]:
        assert (owner, repo) == (OWNER, REPO)
        self.calls.append(("list_check_runs_for_ref", ref))
        return {"check_runs": [{"name": "mergecraft-approval", "app": {"slug": APP_SLUG}}]}

    async def graphql(self, query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
        assert query.lstrip().startswith("query"), "sync may only send GraphQL queries"
        number = (variables or {})["number"]
        self.calls.append(("graphql", number))
        pull = self.pulls[number]
        total = len(pull.threads) if pull.threads_total is None else pull.threads_total
        return {
            "repository": {
                "pullRequest": {
                    "reviewThreads": {
                        "totalCount": total,
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                        "nodes": pull.threads,
                    }
                }
            }
        }


def blocked_then_fixed() -> FakePull:
    """Pull request 7: blocked in round one, fixed and passed in round two."""
    return FakePull(
        number=7,
        reviews=[
            review(
                9001,
                state="DISMISSED",
                submitted_at="2026-01-01T10:00:00Z",
                commit=FIRST_HEAD,
                body=record_body(
                    (RETRY_FP, "open", 1, "2026-01-01T10:00:00Z"),
                    (DEFERRED_FP, "deferred", 1, "2026-01-01T10:00:00Z"),
                    decision="failure",
                ),
            ),
            review(
                9002,
                body=record_body(
                    (RETRY_FP, "resolved-by-change", 2, "2026-01-02T10:00:00Z"),
                    (DEFERRED_FP, "deferred", 1, "2026-01-01T10:00:00Z"),
                ),
            ),
        ],
        threads=[
            thread(
                retry_comment(),
                comment(
                    "Good catch, reset it per attempt.",
                    login="octo-dev",
                    created_at="2026-01-01T12:00:00Z",
                    database_id=502,
                ),
                resolved=True,
            )
        ],
    )


def rejected_and_open() -> FakePull:
    """Pull request 8: still open, one finding a person rejected."""
    text = "The cache key ignores the tenant."
    return FakePull(
        number=8,
        title="Cache tenant lookups",
        updated_at="2026-01-05T10:00:00Z",
        merged_at=None,
        reviews=[review(9101, pull=8, state="CHANGES_REQUESTED", body=record_body())],
        threads=[
            thread(
                comment(
                    stamp_finding_fingerprint(path="src/cache.py", body=text),
                    path="src/cache.py",
                    pull=8,
                ),
                comment("This is a false positive.", login="octo-dev", path="src/cache.py", pull=8),
                thread_id="PRRT_kwDOdemo0008",
            )
        ],
    )


def demo_repository() -> FakeHistoryScm:
    """Return three pull requests, an ordinary issue and one carryover issue."""
    return FakeHistoryScm(
        [
            blocked_then_fixed(),
            rejected_and_open(),
            FakePull(number=9, title="Bump docs", updated_at="2026-01-01T08:00:00Z"),
        ],
        issues=[
            {
                # Anybody can open an issue holding a marker; only a labelled one counts.
                "number": 20,
                "updated_at": "2026-01-06T10:00:00Z",
                "body": f"Pasted.\n<!-- mergecraft-carryover:v1:7:{RETRY_FP} -->",
            },
            {
                "number": 21,
                "updated_at": "2026-01-03T11:00:00Z",
                "labels": ["mergecraft-carryover"],
                "body": f"Carried over.\n<!-- mergecraft-carryover:v1:7:{DEFERRED_FP} -->",
            },
        ],
    )


def write_packet(
    directory: Path,
    *,
    change_id: str = f"{REPOSITORY}#7",
    head: str = HEAD,
    name: str = "acme-demo-7-merge-evidence-packet.json",
) -> Path:
    """Write a valid evidence packet holding the retry finding and return its path."""
    packet = MergeEvidencePacket(
        schema_version=PACKET_SCHEMA_VERSION,
        change_id=change_id,
        agent=AgentMetadata(id="reviewer", version="1", model="synthetic"),
        files_changed=[RETRY_PATH],
        findings=[
            make_finding(
                rule_id="agent:retry",
                category="Stability & Availability",
                severity="Major",
                message=RETRY_TEXT,
                path=RETRY_PATH,
                fingerprint=RETRY_FP,
            )
        ],
        deterministic_checks=[],
        decision=Decision(verdict="failure", reason="synthetic", decided_by="gate"),
        reviewed_head_sha=head,
    )
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / name
    target.write_text(json.dumps(packet.model_dump(mode="json")), encoding="utf-8")
    return target


def as_provider(scm: FakeHistoryScm) -> ScmProvider:
    """Present the fake as the full provider; an unlisted call still fails the test."""
    return cast("ScmProvider", scm)


SYNCED_AT = "2026-01-10T00:00:00Z"


async def read_record(scm: FakeHistoryScm, number: int = 7, **kwargs: Any) -> Any:
    """Build one record through the production reader."""
    return await read_history_record(
        as_provider(scm), OWNER, REPO, number, synced_at=SYNCED_AT, **kwargs
    )


async def run_sync(scm: FakeHistoryScm, index_path: Path, **options: Any) -> Any:
    """Run one sync with ``options`` and return its summary."""
    return await sync_history(
        as_provider(scm), OWNER, REPO, index_path=index_path, options=SyncOptions(**options)
    )
