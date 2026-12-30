"""Score the review-history index on a frozen snapshot and labelled questions.

    python -m evals.history_retrieval.harness score [--out baseline.json]
    python -m evals.history_retrieval.harness misses
    python -m evals.history_retrieval.harness freeze RECORDS OUT

Every command works offline: the index is built from the snapshot in a
temporary directory. The committed baseline is only ever written, never read.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
import sys
import tempfile
from collections import Counter
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal

from evals.history_retrieval.metrics import (
    bootstrap_mean_interval,
    ndcg_at_k,
    recall_at_k,
    reciprocal_rank,
)
from evals.history_retrieval.schema import (
    QUESTION_CLASSES,
    Baseline,
    Condition,
    MissCounts,
    Question,
    QuestionFilters,
    QuestionSetInfo,
    Score,
    ScoreSet,
    SnapshotInfo,
    SystemName,
    SystemScores,
    load_questions,
)
from mergecraft.history.index import build_index_from_records, open_index
from mergecraft.history.record import HistoryRecord
from mergecraft.utils.atomic_write import write_text_atomically

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable, Iterator, Mapping, Sequence

DATA_DIR: Final[Path] = Path(__file__).resolve().parent
SNAPSHOT: Final[Path] = DATA_DIR / "snapshot" / "records.jsonl"
QUESTIONS: Final[Path] = DATA_DIR / "questions.jsonl"
SEED: Final[int] = 1379
# The most records a history search may return, so the deepest rank that counts.
_DEPTH: Final[int] = 50
_CUTOFF: Final[int] = 10
_DIGITS: Final[int] = 4

SHADOW_MIN_SIMILAR_RECALL_5: Final[float] = 0.60
HYBRID_MAX_RECALL_10: Final[float] = 0.85
HYBRID_MAX_SIMILAR_NDCG_10: Final[float] = 0.70
HYBRID_MIN_GAP_SHARE: Final[float] = 0.5
HYBRID_MIN_GAIN_POINTS: Final[int] = 5

# Column weights: title, path, text, replies.
_WEIGHTS: Final[str] = "2.0, 4.0, 1.0, 0.5"
_FROM: Final[str] = """
SELECT history_fts.pr_number AS pr_number, history_fts.fingerprint AS fingerprint
FROM history_fts
JOIN pull_request ON pull_request.number = history_fts.pr_number
LEFT JOIN finding ON finding.pr_number = history_fts.pr_number
    AND finding.fingerprint = history_fts.fingerprint
"""
_WHERE: Final[str] = """
(:kind IS NULL OR history_fts.kind = :kind)
AND (:pr IS NULL OR history_fts.pr_number = :pr)
AND (:exclude_pr IS NULL OR history_fts.pr_number <> :exclude_pr)
AND (:path IS NULL OR finding.path = :path
    OR substr(finding.path, 1, length(:path) + 1) = :path || '/')
AND (:state IS NULL OR finding.state = :state)
AND (:outcome IS NULL OR finding.outcome = :outcome)
"""
_NEWEST: Final[str] = """
coalesce(pull_request.merged_at, pull_request.updated_at) DESC,
history_fts.pr_number DESC, history_fts.fingerprint
"""
_NEWEST_SQL: Final[str] = f"{_FROM} WHERE {_WHERE} ORDER BY {_NEWEST} LIMIT :depth"
_LEXICAL_SQL: Final[str] = (
    f"{_FROM} WHERE history_fts MATCH :match AND {_WHERE} "
    f"ORDER BY bm25(history_fts, {_WEIGHTS}), {_NEWEST} LIMIT :depth"
)

_WORD_RE: Final[re.Pattern[str]] = re.compile(r"[^\W_]+")
_COMMON_WORDS: Final[frozenset[str]] = frozenset(
    _WORD_RE.findall(
        "about after all also and any are been before but can could did does for from had has have "
        "how into its more not now one only our out over same should some such than that the their "
        "them then there these they this those two was way were what when where which who why will "
        "with would you"
    )
)

MissCause = Literal["no-shared-word", "no-text", "filtered-out", "ranked-lower"]


@dataclass(frozen=True, slots=True)
class Miss:
    """A relevant record missing from the lexical index's first ten results."""

    question: str
    key: str
    cause: MissCause


def file_sha256(path: Path) -> str:
    """Return the SHA-256 of a file's bytes."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


@contextmanager
def snapshot_index(snapshot: Path, index_path: Path) -> Iterator[sqlite3.Connection]:
    """Build an index from a records file and open it read-only."""
    build_index_from_records(snapshot, index_path)
    with closing(open_index(index_path)) as connection:
        yield connection


def _keys(
    connection: sqlite3.Connection, sql: str, filters: QuestionFilters, **values: str | int
) -> list[str]:
    """Run one ranking query and return record keys in order."""
    rows = connection.execute(sql, filters.model_dump() | values)
    return [
        f"{row['pr_number']}#{row['fingerprint']}" if row["fingerprint"] else str(row["pr_number"])
        for row in rows
    ]


def rank_newest(
    connection: sqlite3.Connection, filters: QuestionFilters, *, depth: int = _DEPTH
) -> list[str]:
    """Return the records the filters leave, newest pull request first."""
    return _keys(connection, _NEWEST_SQL, filters, depth=depth)


def rank_lexical(
    connection: sqlite3.Connection, text: str, filters: QuestionFilters, *, depth: int = _DEPTH
) -> list[str]:
    """Return the records the filters leave that share a word with ``text``, by bm25.

    Each word is passed as a quoted string, so nothing in a question is query
    syntax. One shared word is enough: a question in a sentence rarely has every
    word in the record that answers it.
    """
    words = dict.fromkeys(_WORD_RE.findall(text))
    if not words:
        return []
    match = " OR ".join(f'"{word}"' for word in words)
    return _keys(connection, _LEXICAL_SQL, filters, match=match, depth=depth)


def _known_keys(connection: sqlite3.Connection) -> set[str]:
    """Return the key of every record in the index."""
    count = connection.execute("SELECT count(*) FROM history_fts").fetchone()[0]
    return set(rank_newest(connection, QuestionFilters(), depth=count))


def _live_questions(
    connection: sqlite3.Connection, questions: Sequence[Question]
) -> list[Question]:
    """Return the questions to score, after checking every label of every question."""
    known = _known_keys(connection)
    for question in questions:
        if unknown := sorted(question.grades.keys() - known):
            msg = f"question {question.id}: {', '.join(unknown)} is not in the snapshot"
            raise ValueError(msg)
    return [question for question in questions if question.retired is None]


def _score_set(ranked: Sequence[tuple[Question, list[str]]], *, seed: int) -> ScoreSet:
    """Average every metric over questions and bound each mean."""

    def score(metric: Callable[[Sequence[str], Mapping[str, int]], float]) -> Score:
        values = [metric(keys, question.grades) for question, keys in ranked]
        low, high = bootstrap_mean_interval(values, seed=seed)
        return Score(
            mean=round(sum(values) / len(values), _DIGITS),
            low=round(low, _DIGITS),
            high=round(high, _DIGITS),
        )

    return ScoreSet(
        questions=len(ranked),
        recall_at_5=score(lambda keys, grades: recall_at_k(keys, grades, 5)),
        recall_at_10=score(lambda keys, grades: recall_at_k(keys, grades, 10)),
        ndcg_at_10=score(lambda keys, grades: ndcg_at_k(keys, grades, 10)),
        mrr=score(reciprocal_rank),
    )


def _score_system(ranked: Sequence[tuple[Question, list[str]]], *, seed: int) -> SystemScores:
    """Score one system overall and for each class that has questions."""
    groups = {
        name: [pair for pair in ranked if pair[0].question_class == name]
        for name in QUESTION_CLASSES
    }
    return SystemScores(
        overall=_score_set(ranked, seed=seed),
        classes={name: _score_set(group, seed=seed) for name, group in groups.items() if group},
    )


def _content_words(text: str) -> set[str]:
    """Return the words of ``text`` that carry meaning."""
    words = {word.casefold() for word in _WORD_RE.findall(text)}
    return {word for word in words if len(word) > 2} - _COMMON_WORDS


def _record_texts(connection: sqlite3.Connection) -> dict[str, tuple[str, str]]:
    """Return, by record key, everything searchable and the record's own statement."""
    return {
        f"{row['pr_number']}#{row['fingerprint']}"
        if row["fingerprint"]
        else str(row["pr_number"]): (
            " ".join((row["title"], row["path"], row["text"], row["replies"])),
            row["title"] or row["text"],
        )
        for row in connection.execute("SELECT * FROM history_fts")
    }


def _misses(connection: sqlite3.Connection, questions: Sequence[Question]) -> list[Miss]:
    """Explain every relevant record the lexical index left out of its first ten."""
    texts = _record_texts(connection)
    missed: list[Miss] = []
    for question in questions:
        found = rank_lexical(connection, question.question, question.filters, depth=_CUTOFF)
        allowed = set(rank_newest(connection, question.filters, depth=len(texts)))
        for key in sorted(question.grades.keys() - set(found)):
            searchable, statement = texts[key]
            cause: MissCause = "ranked-lower"
            if key not in allowed:
                cause = "filtered-out"
            elif not statement:
                cause = "no-text"
            elif not _content_words(question.question) & _content_words(searchable):
                cause = "no-shared-word"
            missed.append(Miss(question.id, key, cause))
    return missed


def find_misses(snapshot: Path, questions: Path) -> list[Miss]:
    """Return the lexical index's misses on a snapshot and a question file."""
    with (
        tempfile.TemporaryDirectory() as directory,
        snapshot_index(snapshot, Path(directory) / "index.sqlite3") as connection,
    ):
        return _misses(connection, _live_questions(connection, load_questions(questions)))


def hybrid_proposal_holds(
    *, recall_at_10: float, similar_ndcg_at_10: float, vocabulary_gap: int, misses: int
) -> bool:
    """Whether low scores come mostly from questions and records sharing no word."""
    low = recall_at_10 < HYBRID_MAX_RECALL_10 or similar_ndcg_at_10 < HYBRID_MAX_SIMILAR_NDCG_10
    return low and misses > 0 and vocabulary_gap / misses >= HYBRID_MIN_GAP_SHARE


def _conditions(lexical: SystemScores, causes: Mapping[MissCause, int]) -> list[Condition]:
    """Report which decision rules these numbers meet. Nothing here enforces one."""
    recall_10 = lexical.overall.recall_at_10.mean
    similar = lexical.classes.get("similar-finding")
    misses = sum(causes.values())
    gap = causes.get("no-shared-word", 0)
    return [
        Condition(
            name="precedent-shadow",
            requires=(
                f"similar-finding Recall@5 of the lexical index is at least "
                f"{SHADOW_MIN_SIMILAR_RECALL_5:.2f}"
            ),
            measured=f"{similar.recall_at_5.mean:.4f}" if similar else "no such question",
            holds=similar.recall_at_5.mean >= SHADOW_MIN_SIMILAR_RECALL_5 if similar else None,
        ),
        Condition(
            name="hybrid-proposal",
            requires=(
                f"overall Recall@10 below {HYBRID_MAX_RECALL_10:.2f}, or similar-finding nDCG@10 "
                f"below {HYBRID_MAX_SIMILAR_NDCG_10:.2f}; and at least half of the misses share "
                "no content word with their record"
            ),
            measured=(
                f"{recall_10:.4f}; {similar.ndcg_at_10.mean:.4f}; {gap} of {misses} misses"
                if similar
                else "no such question"
            ),
            holds=(
                hybrid_proposal_holds(
                    recall_at_10=recall_10,
                    similar_ndcg_at_10=similar.ndcg_at_10.mean,
                    vocabulary_gap=gap,
                    misses=misses,
                )
                if similar
                else None
            ),
        ),
        Condition(
            name="hybrid-candidate",
            requires=(
                f"a candidate raises overall Recall@10 by at least {HYBRID_MIN_GAIN_POINTS} "
                "points, with the paired interval above zero, on the host and sending no text out"
            ),
            measured="no candidate exists",
            holds=None,
        ),
    ]


def evaluate(snapshot: Path, questions: Path, *, commit: str, seed: int = SEED) -> Baseline:
    """Run both systems over every live question.

    Args:
        snapshot (Path): History records as JSON lines.
        questions (Path): Labelled questions as JSON lines.
        commit (str): Full SHA of the code being measured, recorded as given.
        seed (int, optional): Seed of the bootstrap intervals.

    Returns:
        Baseline: Equal for equal inputs.

    Raises:
        ValueError: A question is invalid, or a label names a record the snapshot lacks.
    """
    asked = load_questions(questions)
    with (
        tempfile.TemporaryDirectory() as directory,
        snapshot_index(snapshot, Path(directory) / "index.sqlite3") as connection,
    ):
        live = _live_questions(connection, asked)
        ranked: dict[SystemName, list[tuple[Question, list[str]]]] = {
            "filters-newest": [(item, rank_newest(connection, item.filters)) for item in live],
            "lexical-bm25": [
                (item, rank_lexical(connection, item.question, item.filters)) for item in live
            ],
        }
        causes = Counter(miss.cause for miss in _misses(connection, live))
        first, last, pulls = connection.execute(
            "SELECT min(number), max(number), count(*) FROM pull_request"
        ).fetchone()
        findings, categorized = connection.execute(
            "SELECT count(*), count(category) FROM finding"
        ).fetchone()
        repository = connection.execute(
            "SELECT value FROM meta WHERE key = 'repository'"
        ).fetchone()[0]
    systems = {name: _score_system(pairs, seed=seed) for name, pairs in ranked.items()}
    checked = sum(item.label_status == "human-checked" for item in live)
    return Baseline(
        provisional=checked < len(live),
        commit=commit,
        seed=seed,
        snapshot=SnapshotInfo(
            sha256=file_sha256(snapshot),
            repository=repository,
            first_pull=first,
            last_pull=last,
            pull_requests=pulls,
            findings=findings,
            findings_with_category=round(categorized / findings, _DIGITS) if findings else 0.0,
        ),
        questions=QuestionSetInfo(
            sha256=file_sha256(questions),
            scored=len(live),
            retired=len(asked) - len(live),
            human_checked=checked,
        ),
        systems=systems,
        misses=MissCounts(
            no_shared_word=causes["no-shared-word"],
            no_text=causes["no-text"],
            filtered_out=causes["filtered-out"],
            ranked_lower=causes["ranked-lower"],
        ),
        conditions=_conditions(systems["lexical-bm25"], causes),
    )


def write_result(result: Baseline, path: Path) -> None:
    """Write a result as indented JSON."""
    write_text_atomically(path, f"{result.model_dump_json(indent=2)}\n")


def render_report(result: Baseline) -> str:
    """Return a result as text, with every condition and whether it holds."""
    status = "provisional, labels not all checked by a person" if result.provisional else "checked"
    lines = [
        f"{result.questions.scored} questions ({status}), {result.questions.retired} retired; "
        f"{result.snapshot.pull_requests} pull requests, {result.snapshot.findings} findings",
        f"{'system':<16}{'class':<17}{'n':>3}  {'R@5':>6}{'R@10':>7}{'nDCG@10':>9}{'MRR':>7}",
    ]
    for name, system in result.systems.items():
        for group, scores in [("overall", system.overall), *system.classes.items()]:
            lines.append(
                f"{name:<16}{group:<17}{scores.questions:>3}  {scores.recall_at_5.mean:>6.3f}"
                f"{scores.recall_at_10.mean:>7.3f}{scores.ndcg_at_10.mean:>9.3f}"
                f"{scores.mrr.mean:>7.3f}"
            )
    verdicts = {True: "holds", False: "does not hold", None: "not measurable"}
    lines += [
        f"{item.name}: {verdicts[item.holds]} (measured {item.measured}). Requires {item.requires}."
        for item in result.conditions
    ]
    return "\n".join(lines)


def freeze_snapshot(source: Path, target: Path) -> None:
    """Copy a records file without the replies people wrote.

    Loading a record redacts it again, so the copy passes the redactor whatever
    wrote the source.
    """
    lines: list[str] = []
    for line in source.read_text(encoding="utf-8").splitlines():
        record = HistoryRecord.model_validate_json(line)
        for finding in record.findings:
            finding.replies = [item for item in finding.replies if item.author_kind == "publisher"]
        lines.append(f"{record.model_dump_json()}\n")
    target.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomically(target, "".join(lines))


def _head_commit() -> str:
    """Return the checked-out commit."""
    done = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=DATA_DIR, check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def main(argv: list[str] | None = None) -> int:
    """Run one harness command."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    score = commands.add_parser("score", help="score both systems and report the conditions")
    misses = commands.add_parser("misses", help="explain each relevant record that was missed")
    for command in (score, misses):
        command.add_argument("--snapshot", type=Path, default=SNAPSHOT)
        command.add_argument("--questions", type=Path, default=QUESTIONS)
    score.add_argument("--commit", help="measured commit; the checked-out one by default")
    score.add_argument("--seed", type=int, default=SEED)
    score.add_argument("--out", type=Path, help="also write the result here as JSON")
    freeze = commands.add_parser("freeze", help="copy a records file without human replies")
    freeze.add_argument("records", type=Path)
    freeze.add_argument("out", type=Path)
    args = parser.parse_args(argv)

    if args.command == "freeze":
        freeze_snapshot(args.records, args.out)
        return 0
    if args.command == "misses":
        for miss in find_misses(args.snapshot, args.questions):
            sys.stdout.write(f"{miss.question}\t{miss.key}\t{miss.cause}\n")
        return 0
    result = evaluate(
        args.snapshot, args.questions, commit=args.commit or _head_commit(), seed=args.seed
    )
    if args.out:
        write_result(result, args.out)
    sys.stdout.write(f"{render_report(result)}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
