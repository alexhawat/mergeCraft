"""The versioned review-history record and the builder that fills it.

One record describes one pull request: its rounds, its findings and what became
of them. Every text a person or a model wrote passes ``redact_secrets`` inside
the field types below, so no path into a record skips it: not the builder, and
not a record read back from a file. Identifiers GitHub or mergeCraft generated
(logins, commits, links, fingerprints, packet file names) are held to a strict shape instead.

Module: mergecraft.history.record
Depends: mergecraft.analyzers.redact, mergecraft.findings, pydantic

Exports:
    Classes:
        HistoryRecord — One pull request's review history, the unit of storage.
        PullRequestPart, ReviewRound, HistoryFinding, FindingReply, PacketRef — Its parts.
        PullRequestSources — What was read from GitHub for one pull request.
        CarryoverIssues — Carryover issue numbers by finding.
        LoadedPacket — One validated evidence packet and its file name.
    Functions:
        build_record — Turn one pull request's sources into a record.
        clean_text — Redact, normalize and bound one text.
        clean_path — Redact a path one segment at a time.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Annotated, Any, Final, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from mergecraft.analyzers.redact import redact_secrets
from mergecraft.findings.ledger_model import FindingLedger
from mergecraft.findings.lifecycle import LifecycleState, lifecycle_state_from_thread
from mergecraft.findings.outcomes import FindingOutcomeKind, classify_thread_outcome
from mergecraft.findings.select import CarryoverFinding, carryover_findings, carryover_key
from mergecraft.review_resolution import is_publisher_login

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from mergecraft.analyzers.finding import Finding
    from mergecraft.evidence.packet import MergeEvidencePacket
    from mergecraft.findings.ledger_io import PublishedReview, PublishedReviewPage
    from mergecraft.findings.lifecycle import LifecycleRecord
    from mergecraft.findings.threads import ReviewThreadPage

HISTORY_SCHEMA_VERSION: Final = "1"
FINDING_TEXT_LIMIT: Final[int] = 2_000
REPLY_TEXT_LIMIT: Final[int] = 500
_TITLE_LIMIT: Final[int] = 300
_PATH_LIMIT: Final[int] = 1_000
_LABEL_LIMIT: Final[int] = 200
# Redacting a cut or already redacted text can change it once more; cleaning
# settles within a few passes, and a settled text is what makes a reloaded
# record equal to the one that was written.
_CLEAN_PASSES: Final[int] = 5

_LOGIN_PATTERN: Final[str] = r"^[A-Za-z0-9_.-]{0,100}(\[bot\])?$"
_SHA_PATTERN: Final[str] = r"^([0-9a-f]{7,64})?$"
_TIMESTAMP_PATTERN: Final[str] = (
    r"^([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]{5,15}(Z|[+-][0-9]{2}:[0-9]{2}))?$"
)
# No userinfo and no query string: both are where a link carries a credential.
_URL_PATTERN: Final[str] = (
    r"^(https?://[A-Za-z0-9.-]+(:[0-9]+)?(/[A-Za-z0-9._~-]*)*(#[A-Za-z0-9._-]+)?)?$"
)
_THREAD_ID_PATTERN: Final[str] = r"^[A-Za-z0-9_=-]{0,200}$"
_FINGERPRINT_PATTERN: Final[str] = r"^[0-9a-f]{1,64}$"
_FILE_NAME_PATTERN: Final[str] = r"^[A-Za-z0-9._-]{1,200}$"
_REPOSITORY_PATTERN: Final[str] = r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$"

_LEDGER_PATH_PREFIX: Final[str] = "path:"
_DECISION_RE: Final[re.Pattern[str]] = re.compile(
    r"^- \*\*Decision:\*\* `(success|failure|neutral)`", re.MULTILINE
)

ReviewVerdict = Literal["approve", "request_changes", "comment"]
_VERDICT_BY_STATE: Final[dict[str, ReviewVerdict]] = {
    "APPROVED": "approve",
    "CHANGES_REQUESTED": "request_changes",
}
_VERDICT_BY_DECISION: Final[dict[str, ReviewVerdict]] = {
    "success": "approve",
    "failure": "request_changes",
}


def clean_text(text: str, *, limit: int) -> str:
    """Return ``text`` redacted, storable as UTF-8 and at most ``limit`` characters.

    Redaction runs on the whole text before it is cut, so a credential that
    crosses the limit is recognized while it is still complete.

    Args:
        text (str): Untrusted text.
        limit (int): Longest result to return.

    Returns:
        str: Text that comes back unchanged when cleaned again.

    Examples:
        >>> clean_text("  The retry budget is never reset.  ", limit=15)
        'The retry budge'
    """
    current = text.encode("utf-8", "replace").decode("utf-8").replace("\x00", "").strip()
    for _ in range(_CLEAN_PASSES):
        cleaned = redact_secrets(current)[:limit].strip()
        if cleaned == current:
            break
        current = cleaned
    return current


def clean_path(path: str) -> str:
    """Return a repository path or branch name with each segment redacted.

    The entropy rule reads a mixed-case path such as ``docs/assets/README.md``
    as one random token. Its segments, taken alone, are ordinary words, so
    redacting them one at a time keeps a path filter usable.

    Args:
        path (str): Untrusted path.

    Returns:
        str: The path with any credential-shaped segment replaced.

    Examples:
        >>> clean_path("docs/assets/README.md")
        'docs/assets/README.md'
    """
    return "/".join(clean_text(part, limit=_PATH_LIMIT) for part in path.split("/"))[:_PATH_LIMIT]


def _bounded(limit: int) -> AfterValidator:
    """Return a field validator applying :func:`clean_text` with ``limit``."""

    def clean(value: str) -> str:
        return clean_text(value, limit=limit)

    return AfterValidator(clean)


_Title = Annotated[str, _bounded(_TITLE_LIMIT)]
_FindingText = Annotated[str, _bounded(FINDING_TEXT_LIMIT)]
_ReplyText = Annotated[str, _bounded(REPLY_TEXT_LIMIT)]
_Label = Annotated[str, _bounded(_LABEL_LIMIT)]
_Path = Annotated[str, AfterValidator(clean_path)]
_Login = Annotated[str, StringConstraints(pattern=_LOGIN_PATTERN)]
_Sha = Annotated[str, StringConstraints(pattern=_SHA_PATTERN)]
_Timestamp = Annotated[str, StringConstraints(pattern=_TIMESTAMP_PATTERN)]
_Url = Annotated[str, StringConstraints(pattern=_URL_PATTERN, max_length=1_000)]
_ThreadId = Annotated[str, StringConstraints(pattern=_THREAD_ID_PATTERN)]
_Fingerprint = Annotated[str, StringConstraints(pattern=_FINGERPRINT_PATTERN)]
_FileName = Annotated[str, StringConstraints(pattern=_FILE_NAME_PATTERN)]
_Repository = Annotated[str, StringConstraints(pattern=_REPOSITORY_PATTERN)]


class _RecordPart(BaseModel):
    """Shared model rules: no unknown field, and no stored value in an error message."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class PullRequestPart(_RecordPart):
    """The pull request a record describes.

    ``incomplete`` is true when a page cap was reached while reading it, so
    some reviews, threads, replies or carryover issues may be missing.
    """

    number: int = Field(ge=1)
    title: _Title
    state: Literal["open", "closed"]
    merged: bool
    merged_at: _Timestamp | None = None
    base_ref: _Path = ""
    head_sha: _Sha = ""
    author_login: _Login = ""
    url: _Url = ""
    updated_at: _Timestamp = ""
    incomplete: bool = False


class ReviewRound(_RecordPart):
    """One formal review by the expected publisher."""

    review_id: int
    round_index: int = Field(ge=1)
    submitted_at: _Timestamp = ""
    verdict: ReviewVerdict
    commit_sha: _Sha = ""
    url: _Url = ""


class FindingReply(_RecordPart):
    """One reply in a finding's thread. ``human`` is everyone but the publisher."""

    author_login: _Login = ""
    author_kind: Literal["publisher", "human"]
    created_at: _Timestamp = ""
    text: _ReplyText


class HistoryFinding(_RecordPart):
    """One finding and what became of it.

    A finding known only from a ledger row has a state and no text, link or
    outcome. ``category``, ``severity`` and ``rule_id`` come from an evidence
    packet or stay ``None``; they are never read out of the finding's prose.
    """

    fingerprint: _Fingerprint
    path: _Path = ""
    line: int | None = None
    text: _FindingText = ""
    url: _Url = ""
    thread_id: _ThreadId = ""
    state: LifecycleState
    outcome: FindingOutcomeKind | None = None
    outcome_reason: _Label = ""
    first_round: int | None = None
    last_round: int | None = None
    category: _Label | None = None
    severity: _Label | None = None
    rule_id: _Label | None = None
    carryover_issue: int | None = None
    replies: list[FindingReply] = Field(default_factory=list)


class PacketRef(_RecordPart):
    """A pointer to an evidence packet that filled fields; never its body."""

    reviewed_head_sha: _Sha
    schema_version: _Label
    decision: _Label | None = None
    source: _FileName


class HistoryRecord(_RecordPart):
    """The review history of one pull request, version 1."""

    schema_version: Literal["1"] = HISTORY_SCHEMA_VERSION
    repository: _Repository
    synced_at: _Timestamp
    pull_request: PullRequestPart
    rounds: list[ReviewRound] = Field(default_factory=list)
    findings: list[HistoryFinding] = Field(default_factory=list)
    packets: list[PacketRef] = Field(default_factory=list)


@dataclass(frozen=True, slots=True)
class PullRequestSources:
    """Everything read from GitHub for one pull request, still untrusted."""

    pull: Mapping[str, Any]
    reviews: PublishedReviewPage
    threads: ReviewThreadPage
    publishers: frozenset[str]


@dataclass(frozen=True, slots=True)
class CarryoverIssues:
    """Issue numbers by carryover key, and whether some issues were not read."""

    by_key: Mapping[str, int] = field(default_factory=dict)
    incomplete: bool = False


@dataclass(frozen=True, slots=True)
class LoadedPacket:
    """One validated evidence packet and the file name it came from."""

    packet: MergeEvidencePacket
    source: str


@dataclass(slots=True)
class _LedgerRow:
    """The current ledger row of one finding and the rounds that wrote it."""

    record: LifecycleRecord
    first_round: int
    last_round: int


@dataclass(slots=True)
class _ThreadFinding:
    """One finding's newest thread and the replies of all its threads."""

    finding: CarryoverFinding
    thread: dict[str, Any]
    replies: list[dict[str, Any]]


def _shaped(value: object, pattern: str) -> str:
    """Return ``value`` when it has the expected identifier shape, else ``""``."""
    text = str(value or "")
    return text if re.fullmatch(pattern, text) else ""


def _mapping(value: object) -> dict[str, Any]:
    """Return ``value`` when it is a dictionary, else an empty one."""
    return value if isinstance(value, dict) else {}


def _verdict(review: PublishedReview) -> ReviewVerdict:
    """Return what a review decided.

    mergeCraft dismisses its blocking review once a later round passes, and
    GitHub then reports only ``DISMISSED``. The review's own run record still
    names the decision, so a block stays a block in the history.
    """
    state = review.state.upper()
    if state == "DISMISSED":
        decision = _DECISION_RE.search(review.body)
        return _VERDICT_BY_DECISION.get(decision.group(1), "comment") if decision else "comment"
    return _VERDICT_BY_STATE.get(state, "comment")


def _rounds(reviews: Sequence[PublishedReview]) -> list[ReviewRound]:
    """Return the review rounds in publication order."""
    return [
        ReviewRound(
            review_id=review.review_id,
            round_index=index,
            submitted_at=_shaped(review.submitted_at, _TIMESTAMP_PATTERN),
            verdict=_verdict(review),
            commit_sha=_shaped(review.commit_sha, _SHA_PATTERN),
            url=_shaped(review.url, _URL_PATTERN),
        )
        for index, review in enumerate(reviews, start=1)
        if review.review_id is not None
    ]


def _ledger_rows(reviews: Sequence[PublishedReview]) -> dict[str, _LedgerRow]:
    """Fold every review's ledger markers; note the rounds that changed each row.

    A review repeats the rows of the rounds before it, so carrying a row says
    nothing. The last round is the last one whose row differs from the one before.
    """
    ledger = FindingLedger()
    rows: dict[str, _LedgerRow] = {}
    for index, review in enumerate(reviews, start=1):
        for record in FindingLedger.from_comment_body(review.body).records():
            current = ledger.upsert_if_newer(record)
            known = rows.get(record.fingerprint)
            if known is None:
                rows[record.fingerprint] = _LedgerRow(current, index, index)
            elif known.record != current:
                known.record = current
                known.last_round = index
    return rows


def _thread_findings(
    threads: Iterable[dict[str, Any]], publishers: frozenset[str]
) -> dict[str, _ThreadFinding]:
    """Return publisher-raised findings by fingerprint; the newest thread describes each.

    Selection is the carryover sweep's own rule, so a marker pasted by a user
    makes nothing a finding here either.
    """
    pairs: list[tuple[CarryoverFinding, dict[str, Any]]] = []
    for thread in threads:
        pairs.extend(
            (finding, thread)
            for finding in carryover_findings(
                [thread], publishers=publishers, include_resolved=True, include_answered=True
            )
        )
    pairs.sort(key=lambda pair: (pair[0].created_at, pair[0].thread_id))
    found: dict[str, _ThreadFinding] = {}
    for finding, thread in pairs:
        earlier = found.get(finding.fingerprint)
        replies = [*(earlier.replies if earlier else []), *thread["comments"][1:]]
        found[finding.fingerprint] = _ThreadFinding(finding, thread, replies)
    return found


def _reply(comment: Mapping[str, Any], publishers: frozenset[str]) -> FindingReply:
    """Return one thread reply, marked as the publisher's or a person's."""
    author = comment.get("author")
    return FindingReply(
        author_login=_shaped(author, _LOGIN_PATTERN),
        author_kind="publisher" if is_publisher_login(author, publishers) else "human",
        created_at=_shaped(comment.get("createdAt"), _TIMESTAMP_PATTERN),
        text=str(comment.get("body") or ""),
    )


def _matching_packets(
    packets: Iterable[LoadedPacket], *, change_id: str, heads: Sequence[str]
) -> list[LoadedPacket]:
    """Return this pull request's packets in head order, one per reviewed head."""
    by_head = {
        item.packet.reviewed_head_sha: item
        for item in sorted(packets, key=lambda item: item.source)
        if item.packet.change_id.casefold() == change_id.casefold()
    }
    return [by_head[head] for head in dict.fromkeys(heads) if head and head in by_head]


def _finding(
    fingerprint: str,
    *,
    published: _ThreadFinding | None,
    row: _LedgerRow | None,
    label: Finding | None,
    issue: int | None,
    publishers: frozenset[str],
    merged: bool,
) -> HistoryFinding:
    """Merge one finding's thread, ledger row, packet labels and carryover issue."""
    reason = (row.record.reason or "") if row else ""
    ledger_path = (
        reason.removeprefix(_LEDGER_PATH_PREFIX) if reason.startswith(_LEDGER_PATH_PREFIX) else ""
    )
    thread_fields: dict[str, Any] = {}
    if published is not None:
        found = published.finding
        outcome, why = classify_thread_outcome(
            published.thread, publishers=publishers, merged=merged
        )
        thread_fields = {
            "line": found.line,
            "text": found.body,
            "url": _shaped(found.url, _URL_PATTERN),
            "thread_id": _shaped(found.thread_id, _THREAD_ID_PATTERN),
            "outcome": outcome,
            "outcome_reason": why,
            "replies": [_reply(item, publishers) for item in published.replies],
        }
    return HistoryFinding(
        fingerprint=fingerprint,
        path=(published.finding.path if published else "") or ledger_path,
        state=(
            row.record.state
            if row
            else lifecycle_state_from_thread(published.thread if published else {})
        ),
        first_round=row.first_round if row else None,
        last_round=row.last_round if row else None,
        category=label.category if label else None,
        severity=label.severity if label else None,
        rule_id=label.rule_id if label else None,
        carryover_issue=issue,
        **thread_fields,
    )


def build_record(
    sources: PullRequestSources,
    *,
    repository: str,
    synced_at: str,
    packets: Iterable[LoadedPacket] = (),
    carryover_issues: CarryoverIssues | None = None,
    updated_at: str | None = None,
) -> HistoryRecord:
    """Return the history record of one pull request.

    Args:
        sources (PullRequestSources): What was read from GitHub.
        repository (str): ``owner/name``.
        synced_at (str): ISO 8601 time of this sync.
        packets (Iterable[LoadedPacket], optional): Validated evidence packets. Those of
            another pull request or of a head no round reviewed are ignored.
        carryover_issues (CarryoverIssues | None, optional): Issues filed for findings.
        updated_at (str | None, optional): The update time the listing showed. Preferred
            over the pull request's own, which can be newer than what was listed.

    Returns:
        HistoryRecord: Redacted, bounded, in a stable order.
    """
    pull = sources.pull
    number = int(pull["number"])
    merged = bool(pull.get("merged") or pull.get("merged_at"))
    reviews = sources.reviews.reviews
    rounds = _rounds(reviews)
    head = _shaped(_mapping(pull.get("head")).get("sha"), _SHA_PATTERN)
    issues = carryover_issues or CarryoverIssues()

    matched = _matching_packets(
        packets,
        change_id=f"{repository}#{number}",
        heads=[*(item.commit_sha for item in rounds), head],
    )
    labels = {item.fingerprint: item for loaded in matched for item in loaded.packet.findings}
    rows = _ledger_rows(reviews)
    published = _thread_findings(sources.threads.threads, sources.publishers)
    return HistoryRecord(
        repository=repository,
        synced_at=synced_at,
        pull_request=PullRequestPart(
            number=number,
            title=str(pull.get("title") or ""),
            state="open" if str(pull.get("state") or "").lower() == "open" else "closed",
            merged=merged,
            merged_at=_shaped(pull.get("merged_at"), _TIMESTAMP_PATTERN) or None,
            base_ref=str(_mapping(pull.get("base")).get("ref") or ""),
            head_sha=head,
            author_login=_shaped(_mapping(pull.get("user")).get("login"), _LOGIN_PATTERN),
            url=_shaped(pull.get("html_url"), _URL_PATTERN),
            updated_at=_shaped(updated_at or pull.get("updated_at"), _TIMESTAMP_PATTERN),
            incomplete=(
                sources.reviews.incomplete or sources.threads.incomplete or issues.incomplete
            ),
        ),
        rounds=rounds,
        findings=[
            _finding(
                fingerprint,
                published=published.get(fingerprint),
                row=rows.get(fingerprint),
                label=labels.get(fingerprint),
                issue=issues.by_key.get(carryover_key(pull_number=number, fingerprint=fingerprint)),
                publishers=sources.publishers,
                merged=merged,
            )
            for fingerprint in sorted(rows.keys() | published.keys())
            # A marker quoted in a review can hold any run of hex digits. One that
            # is not a fingerprint must not stop the whole sync.
            if _shaped(fingerprint, _FINGERPRINT_PATTERN)
        ],
        packets=[
            PacketRef(
                reviewed_head_sha=loaded.packet.reviewed_head_sha or "",
                schema_version=loaded.packet.schema_version,
                decision=loaded.packet.decision.verdict if loaded.packet.decision else None,
                source=loaded.source,
            )
            for loaded in matched
        ],
    )
