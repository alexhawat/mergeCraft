"""The retrieval harness on a small synthetic history, without any network."""

from __future__ import annotations

import importlib
import importlib.util
import json
from typing import TYPE_CHECKING, Any

import pytest

from mergecraft.history.record import (
    FindingReply,
    HistoryFinding,
    HistoryRecord,
    PullRequestPart,
    ReviewRound,
)

if TYPE_CHECKING:
    from pathlib import Path


class _Lazy:
    """Load the module on first use, so a missing one fails an assertion."""

    def __init__(self, dotted: str) -> None:
        self._dotted = dotted

    def __getattr__(self, name: str) -> Any:
        assert _exists(self._dotted), f"{self._dotted} is not implemented"
        return getattr(importlib.import_module(self._dotted), name)


def _exists(dotted: str) -> bool:
    package, _, _ = dotted.rpartition(".")
    return bool(importlib.util.find_spec(package) and importlib.util.find_spec(dotted))


harness: Any = _Lazy("evals.history_retrieval.harness")
schema: Any = _Lazy("evals.history_retrieval.schema")
pytestmark = pytest.mark.xfail(reason="pending: retrieval harness", strict=False)

COMMIT = "c" * 40
CLASSES = ("why-blocked", "file-history", "decision", "similar-finding")
TOPICS = (
    ("src/retry.py", "The retry budget is never reset."),
    ("src/cache.py", "Cache keys ignore the tenant."),
    ("src/upload.py", "Uploads follow a symlink out of the workspace."),
    ("src/cache.py", "Eviction drops the newest entry first."),
    ("src/login.py", "An expired session is still accepted."),
    ("docs/setup.md", "The install command names a removed flag."),
)


def _fingerprint(number: int) -> str:
    return f"{number:024x}"


def _record(number: int) -> HistoryRecord:
    """Return pull request ``number``: 1-6 hold one finding each, 7-12 a title only."""
    findings = []
    if number <= len(TOPICS):
        path, text = TOPICS[number - 1]
        findings = [
            HistoryFinding(
                fingerprint=_fingerprint(number),
                path=path,
                text=text,
                state="open",
                outcome="fixed" if number % 2 else "ignored",
                replies=[
                    FindingReply(author_login="dev", author_kind="human", text="zebra"),
                    FindingReply(author_login="bot", author_kind="publisher", text="Fixed."),
                ],
            )
        ]
    return HistoryRecord(
        repository="acme/demo",
        synced_at="2026-01-20T00:00:00Z",
        pull_request=PullRequestPart(
            number=number,
            title="feat: rotate signing keys" if number == 8 else f"chore: change {number}",
            state="closed",
            merged=True,
            merged_at=f"2026-01-{number:02d}T00:00:00Z",
        ),
        rounds=[ReviewRound(review_id=number, round_index=1, verdict="comment")],
        findings=findings,
    )


def _question(name: str, group: str, text: str, relevant: dict[str, int], **filters: Any) -> Any:
    return {
        "id": name,
        "class": group,
        "question": text,
        "filters": filters,
        "relevant": [{"key": key, "grade": grade} for key, grade in relevant.items()],
        "source_note": "synthetic",
        "label_status": "agent-drafted",
    }


def _key(number: int) -> str:
    return f"{number}#{_fingerprint(number)}"


QUESTIONS = [
    _question("w1", "why-blocked", "Which change left an expired session valid?", {_key(5): 2}),
    _question("w2", "why-blocked", "What was wrong with uploads?", {_key(3): 2}),
    _question("f1", "file-history", "Cache tenant?", {_key(2): 2, _key(4): 1}, path="src/cache.py"),
    _question("d1", "decision", "When did we rotate signing keys?", {"8": 2}),
    _question("s1", "similar-finding", "The retry budget leaks.", {_key(1): 2}, kind="finding"),
    _question("s2", "similar-finding", "zebra", {_key(6): 2}, kind="finding", exclude_pr=1),
]


@pytest.fixture
def snapshot(tmp_path: Path) -> Path:
    path = tmp_path / "records.jsonl"
    path.write_text(
        "".join(f"{_record(number).model_dump_json()}\n" for number in range(1, 13)),
        encoding="utf-8",
    )
    return path


def _write_questions(path: Path, rows: list[Any]) -> Path:
    path.write_text("".join(f"{json.dumps(row)}\n" for row in rows), encoding="utf-8")
    return path


@pytest.fixture
def questions(tmp_path: Path) -> Path:
    return _write_questions(tmp_path / "questions.jsonl", QUESTIONS)


def _evaluate(snapshot: Path, questions: Path) -> Any:
    return harness.evaluate(snapshot, questions, commit=COMMIT, seed=11)


def test_harness_builds_index_offline(snapshot: Path, questions: Path) -> None:
    # The suite's network guard fails the test at teardown on any connection.
    before = sorted(item.name for item in snapshot.parent.iterdir())
    result = _evaluate(snapshot, questions)
    assert result.snapshot.pull_requests == 12
    assert result.snapshot.findings == 6
    assert (result.snapshot.first_pull, result.snapshot.last_pull) == (1, 12)
    assert sorted(item.name for item in snapshot.parent.iterdir()) == before


def test_both_systems_scored_per_class(snapshot: Path, questions: Path) -> None:
    result = _evaluate(snapshot, questions)
    assert set(result.systems) == {"filters-newest", "lexical-bm25"}
    for scores in result.systems.values():
        assert set(scores.classes) == set(CLASSES)
        assert scores.overall.questions == 6
        assert scores.classes["why-blocked"].questions == 2
    lexical = result.systems["lexical-bm25"]
    assert lexical.classes["file-history"].recall_at_5.mean == 1.0
    assert lexical.classes["decision"].mrr.mean == 1.0
    # s2 matches only a reply, which every finding has. Five are left without the
    # excluded pull request, so its record is among the first five.
    assert lexical.classes["similar-finding"].recall_at_5.mean == 1.0
    # Newest first ignores the question, so the title of PR 8 is fifth behind 9-12.
    newest = result.systems["filters-newest"]
    assert newest.classes["decision"].mrr.mean == pytest.approx(1 / 5)
    assert newest.classes["why-blocked"].recall_at_5.mean == 0.0


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ({"path": "src/cache.py"}, {_key(2), _key(4)}),
        ({"path": "src", "outcome": "fixed"}, {_key(1), _key(3), _key(5)}),
        ({"path": "src/cach"}, set()),
        ({"pr": 5}, {_key(5), "5"}),
        ({"kind": "finding", "exclude_pr": 5, "outcome": "fixed"}, {_key(1), _key(3)}),
        ({"state": "deferred"}, set()),
    ],
)
def test_filters_apply_before_ranking(
    snapshot: Path, tmp_path: Path, filters: dict[str, Any], expected: set[str]
) -> None:
    with harness.snapshot_index(snapshot, tmp_path / "index.sqlite3") as connection:
        parsed = schema.QuestionFilters.model_validate(filters)
        assert set(harness.rank_newest(connection, parsed)) == expected
        words = "chore change 5 retry cache tenant eviction uploads session install"
        assert set(harness.rank_lexical(connection, words, parsed)) == expected


@pytest.mark.parametrize("text", ['" OR tenant', "title:tenant*", "NEAR(tenant)", "'; DROP", "?!"])
def test_question_text_is_never_query_syntax(snapshot: Path, tmp_path: Path, text: str) -> None:
    with harness.snapshot_index(snapshot, tmp_path / "index.sqlite3") as connection:
        found = harness.rank_lexical(connection, text, schema.QuestionFilters())
        assert found == ([_key(2)] if "tenant" in text else [])


def test_result_carries_commit_hashes_and_seed(snapshot: Path, questions: Path) -> None:
    result = _evaluate(snapshot, questions)
    assert result.commit == COMMIT
    assert result.seed == 11
    assert result.snapshot.sha256 == harness.file_sha256(snapshot)
    assert result.questions.sha256 == harness.file_sha256(questions)
    assert result.questions.scored == 6
    assert result.questions.retired == 0
    assert result.snapshot.findings_with_category == 0.0
    assert result.provisional is True


def test_human_checked_labels_end_the_provisional_mark(snapshot: Path, tmp_path: Path) -> None:
    rows = [row | {"label_status": "human-checked"} for row in QUESTIONS]
    assert _evaluate(snapshot, _write_questions(tmp_path / "a.jsonl", rows)).provisional is False
    rows[0]["label_status"] = "agent-drafted"
    assert _evaluate(snapshot, _write_questions(tmp_path / "b.jsonl", rows)).provisional is True


def test_same_inputs_give_identical_result_file(
    snapshot: Path, questions: Path, tmp_path: Path
) -> None:
    outputs = [tmp_path / "first.json", tmp_path / "second.json"]
    for output in outputs:
        harness.write_result(_evaluate(snapshot, questions), output)
    assert outputs[0].read_bytes() == outputs[1].read_bytes()
    assert schema.Baseline.model_validate_json(outputs[0].read_bytes()).commit == COMMIT


def test_retired_question_is_counted_and_not_scored(snapshot: Path, tmp_path: Path) -> None:
    rows = [*QUESTIONS, QUESTIONS[0] | {"id": "w3", "retired": "two readings"}]
    result = _evaluate(snapshot, _write_questions(tmp_path / "q.jsonl", rows))
    assert (result.questions.scored, result.questions.retired) == (6, 1)
    assert result.systems["lexical-bm25"].classes["why-blocked"].questions == 2


def test_threshold_report_names_each_condition(snapshot: Path, questions: Path) -> None:
    result = _evaluate(snapshot, questions)
    by_name = {item.name: item for item in result.conditions}
    assert set(by_name) == {"precedent-shadow", "hybrid-proposal", "hybrid-candidate"}
    assert by_name["precedent-shadow"].holds is True
    assert by_name["hybrid-proposal"].holds is False
    assert by_name["hybrid-candidate"].holds is None
    report = harness.render_report(result)
    for item in result.conditions:
        assert item.name in report
        assert item.requires in report


@pytest.mark.parametrize(
    ("recall_10", "similar_ndcg", "gap", "misses", "holds"),
    [
        (0.84, 0.90, 5, 10, True),
        (0.90, 0.69, 5, 10, True),
        (0.84, 0.69, 4, 10, False),
        (0.85, 0.70, 10, 10, False),
        (0.84, 0.90, 0, 0, False),
    ],
)
def test_hybrid_proposal_needs_low_scores_and_a_vocabulary_gap(
    recall_10: float, similar_ndcg: float, gap: int, misses: int, holds: bool
) -> None:
    assert (
        harness.hybrid_proposal_holds(
            recall_at_10=recall_10,
            similar_ndcg_at_10=similar_ndcg,
            vocabulary_gap=gap,
            misses=misses,
        )
        is holds
    )


def test_misses_are_explained(snapshot: Path, tmp_path: Path) -> None:
    rows = [
        _question("gap", "decision", "Sluggish throughput?", {_key(1): 2}),
        _question("out", "file-history", "retry budget", {_key(1): 2}, path="docs"),
        _question("hit", "why-blocked", "retry budget", {_key(1): 2}),
    ]
    found = harness.find_misses(snapshot, _write_questions(tmp_path / "q.jsonl", rows))
    assert [(item.question, item.key, item.cause) for item in found] == [
        ("gap", _key(1), "no-shared-word"),
        ("out", _key(1), "filtered-out"),
    ]


def test_unknown_relevant_key_fails_loudly(snapshot: Path, tmp_path: Path) -> None:
    for key in ("99", f"1#{_fingerprint(2)}"):
        path = _write_questions(
            tmp_path / "q.jsonl", [_question("bad", "decision", "Keys?", {key: 2})]
        )
        with pytest.raises(ValueError, match=r"bad.*not in the snapshot"):
            _evaluate(snapshot, path)


def test_invalid_question_file_names_the_line(snapshot: Path, tmp_path: Path) -> None:
    no_answer = QUESTIONS[0] | {"id": "empty", "relevant": []}
    bad_grade = QUESTIONS[0] | {"id": "grade", "relevant": [{"key": _key(1), "grade": 3}]}
    twice = QUESTIONS[0] | {"id": "twice", "relevant": QUESTIONS[0]["relevant"] * 2}
    for row in (no_answer, bad_grade, twice, QUESTIONS[0]):
        path = _write_questions(tmp_path / "q.jsonl", [QUESTIONS[0], row])
        with pytest.raises(ValueError, match="line 2"):
            _evaluate(snapshot, path)


def test_freeze_drops_human_replies_and_keeps_the_rest(snapshot: Path, tmp_path: Path) -> None:
    target = tmp_path / "frozen" / "records.jsonl"
    harness.freeze_snapshot(snapshot, target)
    frozen = [HistoryRecord.model_validate_json(line) for line in target.read_bytes().splitlines()]
    assert "zebra" not in target.read_text(encoding="utf-8")
    assert len(frozen) == 12
    first = _record(1)
    first.findings[0].replies = first.findings[0].replies[1:]
    assert frozen[0] == first


def test_command_writes_the_result(
    snapshot: Path, questions: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "baseline.json"
    code = harness.main(
        [
            "score",
            *("--snapshot", str(snapshot), "--questions", str(questions)),
            *("--commit", COMMIT, "--out", str(output)),
        ]
    )
    assert code == 0
    assert schema.Baseline.model_validate_json(output.read_bytes()).seed == harness.SEED
    assert "provisional" in capsys.readouterr().out
