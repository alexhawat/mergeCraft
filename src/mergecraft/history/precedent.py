"""Record which earlier findings are like the ones a finished review published.

This is shadow mode: the record is a file for the operator, who reads it to judge
whether precedent would be worth showing to anybody. The review is over and
published before anything here runs, and the caller gets back only where the file
is and why it is empty. There is nothing to base a decision on.

Text of a finding is model output over somebody's change. It is used as a search
string and is not written to the file. Stored text of an earlier finding is
written only to ``untrusted_text``.

Module: mergecraft.history.precedent
Depends: pydantic, mergecraft.history.query, mergecraft.history.validate

Exports:
    Classes:
        PublishedFinding — One finding of the finished review.
        PrecedentRequest — The review, its findings and where to look and write.
        PrecedentResult — Where the record is, and why it is empty.
        Precedent, FindingPrecedents, PrecedentArtifact — The record and its parts.
    Functions:
        record_precedent — Look the findings up and write the record.
"""

from __future__ import annotations

import threading
from concurrent.futures import Future
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal, TypeVar

from loguru import logger
from pydantic import BaseModel, ConfigDict, ValidationError

from mergecraft.history.query import (
    QUERY_TEXT_LIMIT,
    Citation,
    HistoryQueryError,
    Relation,
    SimilarQuery,
    similar_findings,
)
from mergecraft.history.render import UNTRUSTED_NOTICE
from mergecraft.history.validate import check_index
from mergecraft.utils.atomic_write import write_text_atomically

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from mergecraft.history.query import HistoryHit

PRECEDENT_SCHEMA_VERSION: Final = "1"
PRECEDENT_FILE_NAME: Final[str] = "precedent-shadow.json"
LOOKUP_BUDGET_S: float = 20.0
"""How long checking the index and all lookups of one review may take together."""

SkipReason = Literal["untrusted_tier", "index_unavailable", "no_findings", "lookup_error"]
ResultT = TypeVar("ResultT")


@dataclass(frozen=True, slots=True)
class PublishedFinding:
    """One finding the finished review posted.

    Attributes:
        fingerprint: The fingerprint on its comment.
        path: The file it is about.
        text: What it says. Only ever a search string.
    """

    fingerprint: str
    path: str
    text: str


@dataclass(frozen=True, slots=True)
class PrecedentRequest:
    """What to look up, and where.

    Attributes:
        repository: ``owner/name``.
        pull_number: The reviewed pull request; it is left out of every answer.
        reviewed_head_sha: The commit the review is about, when known.
        trusted: ``False`` for an untrusted tier or a fork: nothing is opened.
        findings: What the review published.
        limit: Most earlier findings per finding.
        index_path: The index, or ``None`` when the job did not find it usable.
        output_dir: Where the evidence of this run is written.
    """

    repository: str
    pull_number: int
    reviewed_head_sha: str | None
    trusted: bool
    findings: tuple[PublishedFinding, ...]
    limit: int
    index_path: Path | None
    output_dir: Path


@dataclass(frozen=True, slots=True)
class PrecedentResult:
    """Where the record is, and why it holds no lookups, if it does not."""

    path: Path
    skipped: SkipReason | None


class _Part(BaseModel):
    """Shared model rules for everything in the record."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class Precedent(_Part):
    """One earlier finding, how near it is and how it ended.

    ``state`` and ``outcome`` hold the labels the query already validated.
    ``score`` compares only within one finding's list. It is ``None`` when the
    earlier finding shares the fingerprint or the path but no word.
    """

    citation: Citation
    relation: Relation | None
    state: str | None
    outcome: str | None
    score: float | None
    untrusted_text: str


class FindingPrecedents(_Part):
    """What was found for one published finding.

    ``query`` is ``cut_text`` when the finding was longer than a search may be.
    The same finding in another pull request is then not recognized as the same.
    It is ``none`` when the finding could not be searched for at all.
    """

    fingerprint: str
    query: Literal["text", "cut_text", "none"]
    precedents: tuple[Precedent, ...]
    outcome_counts: dict[str, int]


class PrecedentArtifact(_Part):
    """The record of one review. ``skipped`` says why ``findings`` is empty."""

    schema_version: Literal["1"] = PRECEDENT_SCHEMA_VERSION
    mode: Literal["shadow"] = "shadow"
    notice: str = UNTRUSTED_NOTICE
    repository: str
    pull_request: int
    reviewed_head_sha: str | None
    index_synced_at: str | None = None
    skipped: SkipReason | None = None
    findings: tuple[FindingPrecedents, ...] = ()


class _IndexUnavailableError(RuntimeError):
    """There is no index that may be read."""


def record_precedent(request: PrecedentRequest) -> PrecedentResult:
    """Look up each published finding and write the record.

    Args:
        request (PrecedentRequest): The finished review.

    Returns:
        PrecedentResult: Where the record is and why it is empty.

    Raises:
        OSError: The record could not be written.
    """
    artifact = _artifact(request)
    request.output_dir.mkdir(parents=True, exist_ok=True)
    target = request.output_dir / PRECEDENT_FILE_NAME
    write_text_atomically(target, artifact.model_dump_json(indent=2) + "\n")
    return PrecedentResult(path=target, skipped=artifact.skipped)


def _artifact(request: PrecedentRequest) -> PrecedentArtifact:
    """Return the record, turning every failure of the lookup into a reason."""
    empty = PrecedentArtifact(
        repository=request.repository,
        pull_request=request.pull_number,
        reviewed_head_sha=request.reviewed_head_sha,
    )
    # The tier comes first: an untrusted run opens no file.
    if not request.trusted:
        return empty.model_copy(update={"skipped": "untrusted_tier"})
    if not request.findings:
        return empty.model_copy(update={"skipped": "no_findings"})
    try:
        synced_at, found = _within(LOOKUP_BUDGET_S, lambda: _look_up(request))
    except (_IndexUnavailableError, HistoryQueryError):
        return empty.model_copy(update={"skipped": "index_unavailable"})
    except Exception as err:  # a lookup never fails the review; the text could quote a finding
        logger.warning("precedent lookup failed ({})", type(err).__name__)
        return empty.model_copy(update={"skipped": "lookup_error"})
    return empty.model_copy(update={"index_synced_at": synced_at, "findings": found})


def _within(budget_s: float, work: Callable[[], ResultT]) -> ResultT:
    """Run ``work`` for at most ``budget_s`` seconds.

    SQLite cannot be interrupted from here, so a lookup that takes longer is left
    behind in a daemon thread, which does not keep the process alive.
    """
    outcome: Future[ResultT] = Future()

    def run() -> None:
        try:
            outcome.set_result(work())
        except Exception as err:  # raised again where the result is read
            outcome.set_exception(err)

    threading.Thread(target=run, name="precedent-lookup", daemon=True).start()
    return outcome.result(timeout=budget_s)


def _look_up(request: PrecedentRequest) -> tuple[str | None, tuple[FindingPrecedents, ...]]:
    """Check the index, then return when it was synced and what it holds.

    The job checked the index before the review. It is checked again because the
    review has run since, next to the file.
    """
    path = request.index_path
    if path is None or check_index(path, repository=request.repository).status != "valid":
        raise _IndexUnavailableError
    synced_at: str | None = None
    found: list[FindingPrecedents] = []
    for finding in request.findings:
        text = finding.text.strip()
        try:
            query = SimilarQuery(
                path=finding.path,
                text=text[:QUERY_TEXT_LIMIT],
                pull_number=request.pull_number,
                limit=request.limit,
            )
        except ValidationError:
            found.append(
                FindingPrecedents(
                    fingerprint=finding.fingerprint, query="none", precedents=(), outcome_counts={}
                )
            )
            continue
        result = similar_findings(path, query)
        synced_at = result.synced_at
        found.append(
            FindingPrecedents(
                fingerprint=finding.fingerprint,
                query="cut_text" if len(text) > QUERY_TEXT_LIMIT else "text",
                precedents=tuple(_precedent(hit) for hit in result.records),
                outcome_counts=result.outcome_counts,
            )
        )
    return synced_at, tuple(found)


def _precedent(hit: HistoryHit) -> Precedent:
    """Return what the record keeps of one earlier finding."""
    return Precedent(
        citation=hit.citation,
        relation=hit.relation,
        state=hit.state,
        outcome=hit.outcome,
        score=hit.score,
        untrusted_text=hit.untrusted_text,
    )
