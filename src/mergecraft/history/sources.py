"""Read-only sources of the review history: GitHub reads and evidence packets.

Every GitHub call here is a REST ``GET`` or a GraphQL query. Pull requests are
listed through the issue listing because it is the only one that takes
``since``; its rows carry the number and update time sync needs.

Module: mergecraft.history.sources
Depends: mergecraft.evidence.packet, mergecraft.findings, mergecraft.history.record, loguru

Exports:
    Classes:
        ListedPull — A pull request number and its last update time.
        PullListing — Listed pull requests, newest first.
    Functions:
        list_pull_requests — List pull requests by last update down to a floor.
        fetch_carryover_issues — Map carryover issues to the findings they carry.
        load_packets — Read and validate a directory of evidence packets.
        read_history_record — Read one pull request and build its record.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from loguru import logger
from pydantic import ValidationError

from mergecraft.evidence.packet import MergeEvidencePacket
from mergecraft.evidence.run_packet import PACKET_FILENAME
from mergecraft.findings.ledger_io import (
    PublishedReviewPage,
    configured_publisher_login,
    fetch_published_reviews,
    publisher_logins_from_approval_checks,
)
from mergecraft.findings.select import DEFAULT_LABEL, carryover_keys_in
from mergecraft.findings.threads import ReviewThreadPage, fetch_review_threads
from mergecraft.history.record import (
    CarryoverIssues,
    HistoryRecord,
    LoadedPacket,
    PullRequestSources,
    build_record,
)
from mergecraft.review_resolution import effective_publishers

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from mergecraft.scm.protocol import ScmProvider

_PAGE_SIZE: Final[int] = 100
_MAX_LISTING_PAGES: Final[int] = 100
_MAX_CARRYOVER_PAGES: Final[int] = 20
_MAX_PACKET_BYTES: Final[int] = 32 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class ListedPull:
    """One row of the listing."""

    number: int
    updated_at: str


@dataclass(frozen=True, slots=True)
class PullListing:
    """Pull requests newest first; ``incomplete`` when the page cap stopped the listing."""

    pulls: list[ListedPull] = field(default_factory=list)
    incomplete: bool = False


async def list_pull_requests(
    scm: ScmProvider, owner: str, repo: str, *, since: str | None = None
) -> PullListing:
    """List pull requests by last update, newest first.

    Args:
        scm (ScmProvider): GitHub reads.
        owner (str): Repository owner.
        repo (str): Repository name.
        since (str | None, optional): Oldest update time to list (ISO 8601, UTC).

    Returns:
        PullListing: Each pull request once, even when one moves between pages.
    """
    params: dict[str, str | int] = {
        "state": "all",
        "sort": "updated",
        "direction": "desc",
        "per_page": _PAGE_SIZE,
    }
    if since:
        params["since"] = since
    seen: dict[int, ListedPull] = {}
    for page in range(1, _MAX_LISTING_PAGES + 1):
        rows = await scm.list_issues(owner, repo, params={**params, "page": page})
        for row in rows:
            if row.get("pull_request"):
                number = int(row["number"])
                seen.setdefault(number, ListedPull(number, str(row.get("updated_at") or "")))
        if len(rows) < _PAGE_SIZE:
            return PullListing(list(seen.values()))
    logger.warning(
        "history sync: stopped listing after {} pages; older pull requests were not listed",
        _MAX_LISTING_PAGES,
    )
    return PullListing(list(seen.values()), incomplete=True)


async def fetch_carryover_issues(scm: ScmProvider, owner: str, repo: str) -> CarryoverIssues:
    """Read which issue carries which finding forward.

    Only labelled issues are read, as the sweep does: GitHub drops a label set
    by somebody without triage rights, so a pasted marker alone links nothing.

    Args:
        scm (ScmProvider): GitHub reads.
        owner (str): Repository owner.
        repo (str): Repository name.

    Returns:
        CarryoverIssues: The oldest issue for each finding.
    """
    by_key: dict[str, int] = {}
    for page in range(1, _MAX_CARRYOVER_PAGES + 1):
        issues = await scm.list_issues(
            owner,
            repo,
            params={"labels": DEFAULT_LABEL, "state": "all", "per_page": _PAGE_SIZE, "page": page},
        )
        for issue in issues:
            number = int(issue["number"])
            for key in carryover_keys_in(str(issue.get("body") or "")):
                by_key[key] = min(number, by_key.get(key, number))
        if len(issues) < _PAGE_SIZE:
            return CarryoverIssues(by_key)
    logger.warning("history sync: stopped reading carryover issues at the page cap")
    return CarryoverIssues(by_key, incomplete=True)


def load_packets(directory: Path, *, repository: str) -> list[LoadedPacket]:
    """Read the evidence packets of ``repository`` from ``directory``.

    A file that cannot be read or fails validation is skipped with a warning
    naming the file and never its content.

    Args:
        directory (Path): Directory holding ``*-merge-evidence-packet.json`` files.
        repository (str): ``owner/name`` the packets must belong to.

    Returns:
        list[LoadedPacket]: Valid packets, by file name.
    """
    prefix = f"{repository}#".casefold()
    loaded: list[LoadedPacket] = []
    for path in sorted(directory.glob(f"*-{PACKET_FILENAME}")):
        try:
            if path.stat().st_size > _MAX_PACKET_BYTES:
                logger.warning("history sync: skipping oversized evidence packet {}", path.name)
                continue
            packet = MergeEvidencePacket.model_validate_json(path.read_bytes())
        except (OSError, ValidationError, ValueError) as err:
            logger.warning(
                "history sync: skipping invalid evidence packet {} ({})",
                path.name,
                type(err).__name__,
            )
            continue
        if packet.change_id.casefold().startswith(prefix):
            loaded.append(LoadedPacket(packet=packet, source=path.name))
    return loaded


async def _publishers(scm: ScmProvider, owner: str, repo: str, pull_number: int) -> frozenset[str]:
    """Return the logins mergeCraft publishes as on this pull request.

    The configured reviewer login answers alone when there is one. Otherwise the
    approval check on the head names the App. The shared Actions login never counts.
    """
    if configured := configured_publisher_login():
        return effective_publishers(frozenset({configured}))
    return effective_publishers(
        await publisher_logins_from_approval_checks(scm, owner, repo, pull_number)
    )


async def read_history_record(
    scm: ScmProvider,
    owner: str,
    repo: str,
    pull_number: int,
    *,
    synced_at: str,
    packets: Iterable[LoadedPacket] = (),
    carryover_issues: CarryoverIssues | None = None,
    updated_at: str | None = None,
) -> HistoryRecord:
    """Read one pull request from GitHub and build its history record.

    Args:
        scm (ScmProvider): GitHub reads.
        owner (str): Repository owner.
        repo (str): Repository name.
        pull_number (int): Pull request number.
        synced_at (str): ISO 8601 time of this sync.
        packets (Iterable[LoadedPacket], optional): Packets from :func:`load_packets`.
        carryover_issues (CarryoverIssues | None, optional): From :func:`fetch_carryover_issues`.
        updated_at (str | None, optional): Update time the listing showed.

    Returns:
        HistoryRecord: The redacted record.
    """
    pull = await scm.get_pull(owner, repo, pull_number)
    publishers = await _publishers(scm, owner, repo, pull_number)
    reviews, threads = PublishedReviewPage(), ReviewThreadPage()
    if publishers:
        reviews = await fetch_published_reviews(
            scm, owner, repo, pull_number, publishers=publishers
        )
        threads = await fetch_review_threads(scm, owner, repo, pull_number, include_resolved=True)
    else:
        # Nothing on it can be attributed to mergeCraft, so there is nothing to read.
        logger.debug("history sync: no publisher identity for PR #{}", pull_number)
    return build_record(
        PullRequestSources(pull=pull, reviews=reviews, threads=threads, publishers=publishers),
        repository=f"{owner}/{repo}",
        synced_at=synced_at,
        packets=packets,
        carryover_issues=carryover_issues,
        updated_at=updated_at,
    )
