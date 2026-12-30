"""Ask the review-history index a question.

A query is only ever a search. Filters are bound values, every word of a text
query becomes one quoted full-text string, and the connection is read-only. A
result is bounded, and every record in it cites its pull request and comment
from the index's own columns.

Text a person or a model wrote is returned only in fields named
``untrusted_text``. Paths, branch names and rule ids come from a pull request
too: they are escaped into one unbroken token. Rows pass the record's own
validation again when they are read, so an altered index cannot put prose where
a link belongs.

Nothing here can reach the network or start a sync.

Module: mergecraft.history.query
Depends: sqlite3, pydantic, mergecraft.history.index, mergecraft.history.record

Exports:
    Classes:
        HistoryQueryError — A query that has no answer, with a stable ``code``.
        HistoryQuery — Filters, text and limit of a search.
        SimilarQuery — The finding to find neighbours of.
        PullRequestQuery — The pull request to show.
        Citation, HistoryReply, HistoryHit — One returned record and its parts.
        PullRequestSummary, HistoryRound — Parts of one pull request's history.
        HistoryResult — What every answer has in common.
        SearchResult, SimilarResult, PullRequestHistory — The three answers.
    Functions:
        history_connection — Open the index read-only with typed errors.
        search_history — Filter findings, then rank by text.
        similar_findings — Rank earlier findings like one, with outcome counts.
        pull_request_history — One pull request's rounds and findings, in order.
        describe_invalid_query — Say what is wrong with a query, for a person.
"""

from __future__ import annotations

import json
import posixpath
import sqlite3
import unicodedata
from collections import Counter
from contextlib import closing, contextmanager
from datetime import date
from typing import TYPE_CHECKING, Annotated, Any, Final, Literal, TypeVar, get_args
from urllib.parse import quote

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from mergecraft.findings.lifecycle import LifecycleState
from mergecraft.findings.outcomes import FindingOutcomeKind
from mergecraft.history.index import HistoryIndexError, open_index, read_meta
from mergecraft.history.record import (
    FINDING_TEXT_LIMIT,
    FindingReply,
    HistoryFinding,
    PullRequestPart,
    ReviewRound,
    ReviewVerdict,
    clean_path,
)
from mergecraft.review_taxonomy import (
    FINDING_CATEGORIES,
    FINDING_SEVERITIES,
    finding_fingerprint,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator
    from pathlib import Path

DEFAULT_LIMIT: Final[int] = 10
MAX_LIMIT: Final[int] = 50
MAX_ROUNDS: Final[int] = 50
QUERY_TEXT_LIMIT: Final[int] = FINDING_TEXT_LIMIT
RECORD_TEXT_LIMIT: Final[int] = 500
REPLY_SHARE: Final[int] = 200
RESPONSE_LIMIT: Final[int] = 32_000
# Kept free for what a caller adds around a result: the notice, a schema version.
_ENVELOPE_RESERVE: Final[int] = 600
BODY_LIMIT: Final[int] = RESPONSE_LIMIT - _ENVELOPE_RESERVE

FINDING_STATES: Final[tuple[str, ...]] = get_args(LifecycleState)
FINDING_OUTCOMES: Final[tuple[str, ...]] = get_args(FindingOutcomeKind)

QueryErrorCode = Literal["index_missing", "unknown_pull_request", "unknown_fingerprint"]
Relation = Literal["same_fingerprint", "same_path", "similar_text"]
_RELATIONS: Final[tuple[Relation, ...]] = ("same_fingerprint", "same_path", "similar_text")

# Matches nothing: a text without a searchable word must not become "no text".
_MATCH_NOTHING: Final[str] = '""'
_TOKEN_CHARACTERS: Final[frozenset[str]] = frozenset("/._-@+~=,:$#()[]")
_REMOVED_CATEGORIES: Final[frozenset[str]] = frozenset({"Cc", "Cf", "Co", "Cs"})

# ``hits`` holds the text matches, or every finding when there is no text. A
# pull request row has no finding, so any filter on a finding leaves it out.
_SEARCH: Final[str] = """
WITH hits AS MATERIALIZED (
    SELECT pr_number, fingerprint, bm25(history_fts, 2.0, 4.0, 1.0, 0.5) AS rank
    FROM history_fts WHERE history_fts MATCH COALESCE(:match, '""')
    UNION ALL
    SELECT pr_number, fingerprint, NULL FROM finding WHERE :match IS NULL
)
SELECT hits.pr_number, f.fingerprint, hits.rank
FROM hits
JOIN pull_request AS p ON p.number = hits.pr_number
LEFT JOIN finding AS f
    ON f.pr_number = hits.pr_number AND f.fingerprint = hits.fingerprint
WHERE (:pull_number IS NULL OR p.number = :pull_number)
    AND (:path IS NULL OR f.path = :path
        OR substr(f.path, 1, length(:path) + 1) = :path || '/')
    AND (:category IS NULL OR f.category = :category)
    AND (:severity IS NULL OR f.severity = :severity)
    AND (:state IS NULL OR f.state = :state)
    AND (:outcome IS NULL OR f.outcome = :outcome)
    AND (:since IS NULL OR date(COALESCE(p.merged_at, p.updated_at)) >= :since)
    AND (:until IS NULL OR date(COALESCE(p.merged_at, p.updated_at)) <= :until)
ORDER BY hits.rank, datetime(COALESCE(p.merged_at, p.updated_at)) DESC, p.number DESC,
    f.path, f.line, f.fingerprint
LIMIT :limit
"""

_SIMILAR: Final[str] = """
WITH hits AS MATERIALIZED (
    SELECT pr_number, fingerprint, bm25(history_fts, 2.0, 4.0, 1.0, 0.5) AS rank
    FROM history_fts WHERE history_fts MATCH :match
), ranked AS (
    SELECT f.pr_number, f.fingerprint, f.path, f.line, hits.rank,
        CASE WHEN f.fingerprint = :fingerprint THEN 0 WHEN f.path = :path THEN 1 ELSE 2 END
            AS relation
    FROM finding AS f
    LEFT JOIN hits ON hits.pr_number = f.pr_number AND hits.fingerprint = f.fingerprint
    WHERE f.fingerprint = :fingerprint OR (f.path = :path AND :path <> '')
        OR hits.rank IS NOT NULL
)
SELECT ranked.pr_number, ranked.fingerprint, ranked.rank, ranked.relation
FROM ranked
JOIN pull_request AS p ON p.number = ranked.pr_number
WHERE :source IS NULL OR ranked.pr_number <> :source
    OR (:include_same_pull AND ranked.fingerprint <> :fingerprint)
ORDER BY ranked.relation,
    CASE WHEN ranked.relation = 0 THEN 0.0 ELSE COALESCE(ranked.rank, 0.0) END,
    datetime(COALESCE(p.merged_at, p.updated_at)) DESC, p.number DESC,
    ranked.path, ranked.line, ranked.fingerprint
LIMIT :limit
"""

_SOURCE: Final[str] = """
SELECT f.pr_number, f.path, f.text
FROM finding AS f JOIN pull_request AS p ON p.number = f.pr_number
WHERE f.fingerprint = :fingerprint AND (:pull_number IS NULL OR f.pr_number = :pull_number)
ORDER BY datetime(COALESCE(p.merged_at, p.updated_at)) DESC, p.number DESC
LIMIT 1
"""

_ORDERED: Final[str] = """
SELECT pr_number, fingerprint, NULL AS rank FROM finding WHERE pr_number = :pull_number
ORDER BY first_round IS NULL, first_round, path, line, fingerprint
LIMIT :limit
"""


class HistoryQueryError(RuntimeError):
    """A query that has no answer. The message never holds stored text.

    Attributes:
        code: ``index_missing`` when there is no index this version can read,
            otherwise what the index does not hold.
    """

    def __init__(self, code: QueryErrorCode, message: str) -> None:
        """Keep the stable code beside the message."""
        self.code = code
        super().__init__(message)


def _query_text(value: object) -> object:
    """Return text SQLite can bind; a NUL would end a full-text query early."""
    if not isinstance(value, str):
        return value
    return value.encode("utf-8", "replace").decode("utf-8").replace("\x00", " ").strip()


def _query_path(value: str) -> str | None:
    """Return a path as the index stores it, or ``None`` for the whole repository."""
    path = clean_path(posixpath.normpath(value))
    return None if path == "." else path


def _query_date(value: object) -> object:
    """Read an ISO date; a value of another type is left for the model to refuse."""
    if not isinstance(value, str):
        return value
    try:
        return date.fromisoformat(value)
    except ValueError as err:
        msg = "must be a date such as 2026-01-31"
        raise ValueError(msg) from err


def _one_of(choices: tuple[str, ...]) -> AfterValidator:
    """Return a validator matching ``choices`` in any letter case."""

    def check(value: str) -> str:
        for choice in choices:
            if choice.casefold() == value.casefold():
                return choice
        msg = f"must be one of {', '.join(choices)}"
        raise ValueError(msg)

    return AfterValidator(check)


_Text = Annotated[str, BeforeValidator(_query_text), Field(max_length=QUERY_TEXT_LIMIT)]
_FilterPath = Annotated[
    str, BeforeValidator(_query_text), Field(max_length=1_000), AfterValidator(_query_path)
]
_Date = Annotated[date, BeforeValidator(_query_date)]
# SQLite cannot bind an integer wider than 64 bits.
_PullNumber = Annotated[int, Field(ge=1, le=2**63 - 1)]
_Limit = Annotated[int, Field(ge=1, le=MAX_LIMIT)]


class _Question(BaseModel):
    """Shared model rules: no unknown field, and no input echoed in an error."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class HistoryQuery(_Question):
    """A search. Filters narrow first; text ranks what is left.

    ``since`` and ``until`` are inclusive UTC days compared with the day a pull
    request was merged, or last updated when it was not. ``path`` is a file or a
    directory. All words of ``text`` must occur in a record unless ``any_word``.
    """

    text: _Text = ""
    any_word: bool = False
    pull_number: _PullNumber | None = None
    path: _FilterPath | None = None
    category: Annotated[str, _one_of(FINDING_CATEGORIES)] | None = None
    severity: Annotated[str, _one_of(FINDING_SEVERITIES)] | None = None
    state: LifecycleState | None = None
    outcome: FindingOutcomeKind | None = None
    since: _Date | None = None
    until: _Date | None = None
    limit: _Limit = DEFAULT_LIMIT

    @model_validator(mode="after")
    def _ordered_dates(self) -> HistoryQuery:
        """Refuse a range that can hold nothing."""
        if self.since and self.until and self.since > self.until:
            msg = "since must not be after until"
            raise ValueError(msg)
        return self


class SimilarQuery(_Question):
    """The finding to compare with: a fingerprint, or a path with text.

    ``pull_number`` names the pull request the finding belongs to. That pull
    request is left out of the answer unless ``include_same_pull``. For a
    fingerprint alone it is the newest pull request holding it.
    """

    fingerprint: Annotated[str, Field(pattern=r"^[0-9a-f]{1,64}$")] | None = None
    path: _FilterPath | None = None
    text: _Text = ""
    pull_number: _PullNumber | None = None
    include_same_pull: bool = False
    limit: _Limit = DEFAULT_LIMIT

    @model_validator(mode="after")
    def _one_source(self) -> SimilarQuery:
        """Require exactly one way of naming the finding."""
        by_text = self.path is not None and bool(self.text)
        partial = self.path is not None or bool(self.text)
        if (self.fingerprint is not None and partial) or (self.fingerprint is None and not by_text):
            msg = "give a fingerprint, or a path together with text"
            raise ValueError(msg)
        return self


class PullRequestQuery(_Question):
    """The pull request to show."""

    pull_number: _PullNumber


class _Answer(BaseModel):
    """Shared model rules for everything returned."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class Citation(_Answer):
    """Where a record comes from. ``url`` is the comment, else the review, else the pull request."""

    pr_number: int
    pr_url: str
    url: str
    fingerprint: str | None


class HistoryReply(_Answer):
    """The last reply in a finding's thread by anyone but the reviewer."""

    author_login: str
    created_at: str
    untrusted_text: str


class HistoryHit(_Answer):
    """One record: a finding, or a pull request whose title matched.

    ``score`` is the text relevance, higher is better, and is comparable only
    within one answer. ``incomplete`` means a page cap was reached while the
    pull request was read, so something about it may be missing.
    """

    kind: Literal["finding", "pull_request"]
    citation: Citation
    pr_date: str
    incomplete: bool
    relation: Relation | None = None
    score: float | None = None
    path: str | None = None
    line: int | None = None
    state: LifecycleState | None = None
    outcome: FindingOutcomeKind | None = None
    category: str | None = None
    severity: str | None = None
    rule_id: str | None = None
    first_round: int | None = None
    last_round: int | None = None
    carryover_issue: int | None = None
    untrusted_text: str
    reply: HistoryReply | None = None
    reply_count: int = 0
    truncated: bool = False


class PullRequestSummary(_Answer):
    """The pull request a history describes; ``untrusted_text`` is its title."""

    number: int
    url: str
    state: str
    merged: bool
    merged_at: str | None
    updated_at: str
    base_ref: str
    head_sha: str
    author_login: str
    incomplete: bool
    untrusted_text: str


class HistoryRound(_Answer):
    """One formal review and its verdict."""

    round_index: int
    submitted_at: str
    verdict: ReviewVerdict
    commit_sha: str
    url: str


class HistoryResult(_Answer):
    """Bounded records and whether anything was left out.

    ``more_records`` is true when records were left out by the limit or the size
    cap. ``truncated`` is true for that and for any text that was cut.
    """

    repository: str
    synced_at: str
    records: tuple[HistoryHit, ...]
    more_records: bool

    def payload(self) -> dict[str, Any]:
        """Return the answer as JSON values. A field that is not known is absent."""
        known = self.model_dump(mode="json", exclude_none=True)
        return known | {"truncated": self.truncated}

    def _cut(self) -> bool:
        """Return whether anything was left out."""
        return self.more_records or any(item.truncated for item in self.records)

    @property
    def truncated(self) -> bool:
        """Whether a record or a part of a text was left out."""
        return self._cut()


class SearchResult(HistoryResult):
    """The answer to :func:`search_history`."""

    match: Literal["all", "any"] | None


class SimilarResult(HistoryResult):
    """The answer to :func:`similar_findings`."""

    @property
    def outcome_counts(self) -> dict[str, int]:
        """How the returned findings ended; ``none`` when no outcome is known."""
        return dict(sorted(Counter(item.outcome or "none" for item in self.records).items()))

    def payload(self) -> dict[str, Any]:
        """Return the answer as JSON values, with the outcome counts."""
        return super().payload() | {"outcome_counts": self.outcome_counts}


class PullRequestHistory(HistoryResult):
    """The answer to :func:`pull_request_history`. ``earlier_rounds`` were left out."""

    pull_request: PullRequestSummary
    rounds: tuple[HistoryRound, ...]
    earlier_rounds: int

    def _cut(self) -> bool:
        """Return whether a record, a text or a round was left out."""
        return super()._cut() or self.earlier_rounds > 0


ResultT = TypeVar("ResultT", bound=HistoryResult)


def fit_records(result: ResultT, size: Callable[[ResultT], int]) -> ResultT:
    """Drop records from the end until ``size`` is within the response bound.

    Args:
        result (ResultT): An answer.
        size (Callable[[ResultT], int]): Characters the answer takes when written out.

    Returns:
        ResultT: The answer, marked when records were dropped.
    """
    while result.records and size(result) > BODY_LIMIT:
        result = result.model_copy(update={"records": result.records[:-1], "more_records": True})
    return result


def _json_size(result: HistoryResult) -> int:
    """Return the length of an answer as the indented ASCII JSON callers write."""
    return len(json.dumps(result.payload(), indent=2))


def _visible(text: str) -> str:
    """Return stored text without control, invisible and direction characters.

    They can drive a terminal or hide an instruction from the person reading.
    """
    lines = text.replace("\r\n", "\n").replace("\u2028", "\n").replace("\u2029", "\n")
    return "".join(
        character
        for character in lines
        if character in "\n\t" or unicodedata.category(character) not in _REMOVED_CATEGORIES
    )


def _token(value: str) -> str:
    """Return a path or label as one unbroken token, percent-escaping the rest."""
    return "".join(
        character
        if character.isalnum() or character in _TOKEN_CHARACTERS
        else quote(character, safe="")
        for character in value
    )


def _match(text: str, *, any_word: bool) -> str | None:
    """Return the full-text expression for ``text``, or ``None`` without text.

    Every word becomes a quoted string, so an operator, a column filter or a
    quote is searched for like any other word.
    """
    if not text:
        return None
    words = [word for word in text.split() if any(character.isalnum() for character in word)]
    quoted = ['"' + word.replace('"', '""') + '"' for word in dict.fromkeys(words)]
    return (" OR " if any_word else " AND ").join(quoted) or _MATCH_NOTHING


@contextmanager
def history_connection(index_path: Path) -> Iterator[sqlite3.Connection]:
    """Open the index read-only and turn every failure into a typed one.

    Args:
        index_path (Path): The index file.

    Yields:
        sqlite3.Connection: A connection SQLite refuses to write through.

    Raises:
        HistoryQueryError: ``index_missing``: there is no index at the path, or it is
            damaged or from another version.
    """
    try:
        with closing(open_index(index_path)) as connection:
            yield connection
    except HistoryIndexError as err:
        raise HistoryQueryError("index_missing", str(err)) from err
    except (sqlite3.Error, ValidationError) as err:
        # The error can quote the row it failed on, so only its type is named.
        msg = (
            f"the review history at {index_path} could not be read ({type(err).__name__}); "
            "run `mergecraft history sync --full` to rebuild it"
        )
        raise HistoryQueryError("index_missing", msg) from err


class _Reader:
    """Load validated records from one open index."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        """Keep the connection and the pull requests already read."""
        self._connection = connection
        self._pulls: dict[int, PullRequestPart] = {}
        self.meta = read_meta(connection)

    def _rows(self, sql: str, *keys: object) -> list[dict[str, Any]]:
        """Return rows as record fields, without the columns only the index has."""
        return [
            {key: value for key, value in dict(row).items() if key not in {"pr_number", "position"}}
            for row in self._connection.execute(sql, keys)
        ]

    def pull(self, number: int) -> PullRequestPart:
        """Return one pull request, or raise when the index does not hold it."""
        if number not in self._pulls:
            rows = self._rows("SELECT * FROM pull_request WHERE number = ?", number)
            if not rows:
                msg = (
                    f"the review history does not hold pull request {number}; "
                    f"run `mergecraft history sync --pr {number}` to read it"
                )
                raise HistoryQueryError("unknown_pull_request", msg)
            self._pulls[number] = PullRequestPart(**rows[0])
        return self._pulls[number]

    def rounds(self, number: int) -> list[ReviewRound]:
        """Return one pull request's rounds in order."""
        sql = "SELECT * FROM review_round WHERE pr_number = ? ORDER BY round_index"
        return [ReviewRound(**row) for row in self._rows(sql, number)]

    def _finding(self, number: int, fingerprint: str) -> HistoryFinding:
        """Return one finding with its replies."""
        found = self._rows(
            "SELECT * FROM finding WHERE pr_number = ? AND fingerprint = ?", number, fingerprint
        )
        replies = self._rows(
            "SELECT * FROM thread_reply WHERE pr_number = ? AND fingerprint = ? ORDER BY position",
            number,
            fingerprint,
        )
        kept = [
            FindingReply(**{key: row[key] for key in row if key != "fingerprint"})
            for row in replies
        ]
        return HistoryFinding(**found[0], replies=kept)

    def _finding_url(self, number: int, finding: HistoryFinding) -> str:
        """Return the finding's comment link, else its review's."""
        if finding.url:
            return finding.url
        wanted = finding.last_round or finding.first_round
        return next((item.url for item in self.rounds(number) if item.round_index == wanted), "")

    def hit(self, row: sqlite3.Row, *, relation: Relation | None = None) -> HistoryHit:
        """Return the record a result row points at.

        Args:
            row (sqlite3.Row): ``pr_number``, ``fingerprint`` (NULL for a title) and ``rank``.
            relation (Relation | None, optional): Why a similar finding was returned.

        Returns:
            HistoryHit: The cited, bounded record.
        """
        number = int(row["pr_number"])
        pull = self.pull(number)
        shared: dict[str, Any] = {
            "pr_date": pull.merged_at or pull.updated_at,
            "incomplete": pull.incomplete,
            "relation": relation,
            "score": None if row["rank"] is None else -float(row["rank"]),
        }
        if row["fingerprint"] is None:
            citation = Citation(pr_number=number, pr_url=pull.url, url=pull.url, fingerprint=None)
            title = _visible(pull.title)
            return HistoryHit(
                kind="pull_request", citation=citation, untrusted_text=title, **shared
            )
        finding = self._finding(number, row["fingerprint"])
        text, reply, cut = _bounded_texts(finding)
        return HistoryHit(
            kind="finding",
            citation=Citation(
                pr_number=number,
                pr_url=pull.url,
                url=self._finding_url(number, finding) or pull.url,
                fingerprint=finding.fingerprint,
            ),
            path=_token(finding.path) or None,
            line=finding.line,
            state=finding.state,
            outcome=finding.outcome,
            category=_known(finding.category, FINDING_CATEGORIES),
            severity=_known(finding.severity, FINDING_SEVERITIES),
            rule_id=_token(finding.rule_id or "") or None,
            first_round=finding.first_round,
            last_round=finding.last_round,
            carryover_issue=finding.carryover_issue,
            untrusted_text=text,
            reply=reply,
            reply_count=len(finding.replies),
            truncated=cut,
            **shared,
        )

    def hits(self, sql: str, values: dict[str, Any], *, limit: int) -> tuple[list[Any], bool]:
        """Run a result query for one row more than ``limit``.

        Args:
            sql (str): One of this module's queries, ending in ``LIMIT :limit``.
            values (dict[str, Any]): Its bound values.
            limit (int): Most rows to return.

        Returns:
            tuple[list[Any], bool]: The rows, and whether there are more.
        """
        rows = self._connection.execute(sql, values | {"limit": limit + 1}).fetchall()
        return rows[:limit], len(rows) > limit


def _known(value: str | None, choices: tuple[str, ...]) -> str | None:
    """Return ``value`` when it is one of the fixed labels."""
    return value if value in choices else None


def _bounded_texts(finding: HistoryFinding) -> tuple[str, HistoryReply | None, bool]:
    """Return a finding's text and the last reply to it within one bound.

    The reply says why a finding was rejected or kept, so a long finding does
    not push it out: up to ``REPLY_SHARE`` characters are set aside for it.
    """
    text = _visible(finding.text)
    human = [item for item in finding.replies if item.author_kind == "human"]
    if not human:
        return text[:RECORD_TEXT_LIMIT], None, len(text) > RECORD_TEXT_LIMIT
    last = human[-1]
    answer = _visible(last.text)
    share = max(REPLY_SHARE, RECORD_TEXT_LIMIT - len(text))
    kept_answer = answer[:share]
    kept_text = text[: RECORD_TEXT_LIMIT - len(kept_answer)]
    reply = HistoryReply(
        author_login=last.author_login, created_at=last.created_at, untrusted_text=kept_answer
    )
    return kept_text, reply, len(kept_text) < len(text) or len(kept_answer) < len(answer)


def search_history(index_path: Path, query: HistoryQuery) -> SearchResult:
    """Return the findings that pass the filters, ranked by text when there is one.

    A title that matches the text is returned too, as a ``pull_request`` record,
    unless a filter asks about findings. Without text the newest come first.

    Args:
        index_path (Path): The index file.
        query (HistoryQuery): Filters, text and limit.

    Returns:
        SearchResult: Cited records within the response bound.

    Raises:
        HistoryQueryError: ``index_missing``.
    """
    values = query.model_dump(mode="json", exclude={"text", "any_word", "limit"})
    values["match"] = _match(query.text, any_word=query.any_word)
    with history_connection(index_path) as connection:
        reader = _Reader(connection)
        rows, more = reader.hits(_SEARCH, values, limit=query.limit)
        result = SearchResult(
            repository=reader.meta.repository,
            synced_at=reader.meta.synced_at,
            match=("any" if query.any_word else "all") if query.text else None,
            records=tuple(reader.hit(row) for row in rows),
            more_records=more,
        )
    return fit_records(result, _json_size)


def similar_findings(index_path: Path, query: SimilarQuery) -> SimilarResult:
    """Return earlier findings like one, nearest first, and how they ended.

    The same fingerprint in another pull request comes first, then findings on
    the same path, then findings that share words with the text.

    Args:
        index_path (Path): The index file.
        query (SimilarQuery): The finding to compare with.

    Returns:
        SimilarResult: Cited records and the outcome counts of exactly those records.

    Raises:
        HistoryQueryError: ``index_missing``, or ``unknown_fingerprint`` when the
            index holds no such finding.
    """
    with history_connection(index_path) as connection:
        reader = _Reader(connection)
        source, path, text = query.pull_number, query.path or "", query.text
        fingerprint = query.fingerprint or finding_fingerprint(path=path, body=text)
        if query.fingerprint is not None:
            named = {"fingerprint": fingerprint, "pull_number": source}
            row = connection.execute(_SOURCE, named).fetchone()
            if row is None:
                where = f"pull request {source}" if source else "the review history"
                msg = f"{where} holds no finding with fingerprint {fingerprint}"
                raise HistoryQueryError("unknown_fingerprint", msg)
            source, path, text = row["pr_number"], row["path"], row["text"]
        values = {
            "match": _match(text, any_word=True) or _MATCH_NOTHING,
            "fingerprint": fingerprint,
            "path": path,
            "source": source,
            "include_same_pull": query.include_same_pull,
        }
        rows, more = reader.hits(_SIMILAR, values, limit=query.limit)
        result = SimilarResult(
            repository=reader.meta.repository,
            synced_at=reader.meta.synced_at,
            records=tuple(reader.hit(row, relation=_RELATIONS[row["relation"]]) for row in rows),
            more_records=more,
        )
    return fit_records(result, _json_size)


def pull_request_history(index_path: Path, query: PullRequestQuery) -> PullRequestHistory:
    """Return one pull request's rounds and findings in the order they happened.

    Args:
        index_path (Path): The index file.
        query (PullRequestQuery): The pull request.

    Returns:
        PullRequestHistory: The newest rounds and the first findings within the bounds.

    Raises:
        HistoryQueryError: ``index_missing``, or ``unknown_pull_request`` when the
            index does not hold it.
    """
    with history_connection(index_path) as connection:
        reader = _Reader(connection)
        pull_number = query.pull_number
        pull = reader.pull(pull_number)
        rounds = reader.rounds(pull_number)
        rows, more = reader.hits(_ORDERED, {"pull_number": pull_number}, limit=MAX_LIMIT)
        result = PullRequestHistory(
            repository=reader.meta.repository,
            synced_at=reader.meta.synced_at,
            pull_request=PullRequestSummary(
                **pull.model_dump(exclude={"title", "base_ref"}),
                base_ref=_token(pull.base_ref),
                untrusted_text=_visible(pull.title),
            ),
            rounds=tuple(
                HistoryRound(**item.model_dump(exclude={"review_id"}))
                for item in rounds[-MAX_ROUNDS:]
            ),
            earlier_rounds=max(0, len(rounds) - MAX_ROUNDS),
            records=tuple(reader.hit(row) for row in rows),
            more_records=more,
        )
    return fit_records(result, _json_size)


def describe_invalid_query(error: ValidationError) -> str:
    """Return one line naming each refused field and why, without its value.

    Args:
        error (ValidationError): From building one of the query models.

    Returns:
        str: For example ``"severity: must be one of Critical, Major, Minor, Trivial"``.
    """
    problems: Iterable[tuple[str, str]] = (
        (".".join(str(part) for part in item["loc"]), item["msg"].removeprefix("Value error, "))
        for item in error.errors(include_url=False, include_input=False, include_context=False)
    )
    return "; ".join(f"{name}: {why}" if name else why for name, why in problems)
