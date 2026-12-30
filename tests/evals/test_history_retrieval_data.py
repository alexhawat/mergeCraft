"""The committed retrieval snapshot, questions and baseline hold together."""

from __future__ import annotations

import json
from collections import Counter
from typing import TYPE_CHECKING

from evals.history_retrieval import harness, label_review, schema
from jsonschema import Draft202012Validator
from tests.ci.workflow_support import REPO_ROOT

from mergecraft.analyzers.redact import redact_secrets
from mergecraft.history.record import HistoryRecord

if TYPE_CHECKING:
    from evals.history_retrieval.schema import Baseline, Question

DATA = REPO_ROOT / "evals" / "history_retrieval"
SNAPSHOT = DATA / "snapshot" / "records.jsonl"
QUESTIONS = DATA / "questions.jsonl"
BASELINE = DATA / "baseline.json"
CLASSES = {"why-blocked", "file-history", "decision", "similar-finding"}


def _records() -> list[HistoryRecord]:
    assert SNAPSHOT.is_file(), "the snapshot is not committed"
    return [HistoryRecord.model_validate_json(line) for line in SNAPSHOT.read_bytes().splitlines()]


def _questions() -> list[Question]:
    assert QUESTIONS.is_file(), "the question set is not committed"
    return schema.load_questions(QUESTIONS)


def _baseline() -> Baseline:
    assert BASELINE.is_file(), "the baseline is not committed"
    return schema.Baseline.model_validate_json(BASELINE.read_bytes())


def test_questions_validate_and_meet_class_minimums() -> None:
    live = [item for item in _questions() if item.retired is None]
    counts = Counter(item.question_class for item in live)
    assert set(counts) == CLASSES
    assert len(live) >= 60
    assert min(counts.values()) >= 12
    assert all(len(item.source_note) >= 20 for item in live)


def test_every_relevant_key_exists_in_snapshot() -> None:
    keys = {str(item.pull_request.number) for item in _records()} | {
        f"{item.pull_request.number}#{finding.fingerprint}"
        for item in _records()
        for finding in item.findings
    }
    unknown = {label.key for item in _questions() for label in item.relevant} - keys
    assert not unknown


def test_snapshot_has_no_human_reply_text() -> None:
    replies = [
        reply for item in _records() for finding in item.findings for reply in finding.replies
    ]
    assert [reply for reply in replies if reply.author_kind == "human"] == []


def test_snapshot_passes_redactor_unchanged() -> None:
    lines = SNAPSHOT.read_bytes().splitlines() if SNAPSHOT.is_file() else []
    assert lines, "the snapshot is not committed"
    for line in lines:
        stored = json.loads(line)
        assert json.loads(HistoryRecord.model_validate(stored).model_dump_json()) == stored
        texts = [stored["pull_request"]["title"]] + [item["text"] for item in stored["findings"]]
        assert [redact_secrets(text) for text in texts] == texts


def test_baseline_hashes_match_committed_inputs() -> None:  # honesty: allow text-only data
    baseline = _baseline()
    assert baseline.snapshot.sha256 == harness.file_sha256(SNAPSHOT)
    assert baseline.questions.sha256 == harness.file_sha256(QUESTIONS)


def test_baseline_reproduces_from_committed_inputs() -> None:  # honesty: allow text-only data
    committed = _baseline()
    again = harness.evaluate(SNAPSHOT, QUESTIONS, commit=committed.commit, seed=committed.seed)
    assert again == committed


def test_baseline_is_provisional_until_checked() -> None:  # honesty: allow text-only data
    baseline = _baseline()
    drafted = [
        item.id
        for item in _questions()
        if item.retired is None and item.label_status == "agent-drafted"
    ]
    assert baseline.provisional is bool(drafted)


def test_readme_table_shows_the_baseline() -> None:  # honesty: allow text-only data
    rows = [
        f"| `{name}` | {group} | {scores.questions} | "
        + " | ".join(
            f"{item.mean:.2f} ({item.low:.2f}–{item.high:.2f})"
            for item in (scores.recall_at_5, scores.recall_at_10, scores.ndcg_at_10, scores.mrr)
        )
        + " |"
        for name, system in _baseline().systems.items()
        for group, scores in [("overall", system.overall), *system.classes.items()]
    ]
    text = (DATA / "README.md").read_text(encoding="utf-8")
    assert len(rows) == 10
    assert [row for row in rows if row not in text] == []


def test_label_check_sources_match_committed_inputs() -> None:  # honesty: allow text-only data
    names = sorted(CLASSES)
    expected = {
        name: label_review.build_source(QUESTIONS, SNAPSHOT, question_class=name) for name in names
    }
    committed = {
        name: json.loads((label_review.HITL_DIR / f"{name}.source.json").read_bytes())
        for name in names
    }
    stale = [name for name in names if committed[name] != expected[name]]
    assert stale == [], "run make -C evals history-labels-export"
    labels = Counter(
        item.question_class for item in _questions() if item.retired is None for _ in item.relevant
    )
    assert {name: len(source["items"]) for name, source in expected.items()} == labels


def test_label_check_items_fit_the_workflow() -> None:
    validator = Draft202012Validator(label_review.load_workflow()["item"]["schema"])
    items = label_review.build_source(QUESTIONS, SNAPSHOT)["items"]
    assert len(items) >= 60
    assert [error.message for item in items for error in validator.iter_errors(item)] == []


def test_label_check_links_open_this_repository() -> None:
    items = label_review.build_source(QUESTIONS, SNAPSHOT)["items"]
    similar = [item for item in items if item["question_class"] == "similar-finding"]
    assert len(similar) >= 12
    assert [item["item_id"] for item in similar if not item["source"]] == []
    links = [
        link
        for item in items
        for link in (
            item["record"]["url"],
            item["record"]["pull_request_url"],
            *([item["source"]["url"]] if item["source"] else []),
        )
    ]
    prefix = "https://github.com/alexhawat/mergeCraft/pull/"
    assert len(links) >= 2 * len(items)
    assert [link for link in links if not link.startswith(prefix)] == []
