"""The committed retrieval snapshot, questions and baseline hold together."""

from __future__ import annotations

import importlib
import importlib.util
import json
from collections import Counter
from typing import Any

import pytest
from tests.ci.workflow_support import REPO_ROOT

from mergecraft.analyzers.redact import redact_secrets
from mergecraft.history.record import HistoryRecord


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
pytestmark = pytest.mark.xfail(reason="pending: committed retrieval data", strict=False)

DATA = REPO_ROOT / "evals" / "history_retrieval"
SNAPSHOT = DATA / "snapshot" / "records.jsonl"
QUESTIONS = DATA / "questions.jsonl"
BASELINE = DATA / "baseline.json"
CLASSES = {"why-blocked", "file-history", "decision", "similar-finding"}


def _records() -> list[HistoryRecord]:
    assert SNAPSHOT.is_file(), "the snapshot is not committed"
    return [HistoryRecord.model_validate_json(line) for line in SNAPSHOT.read_bytes().splitlines()]


def _questions() -> list[Any]:
    assert QUESTIONS.is_file(), "the question set is not committed"
    questions: list[Any] = schema.load_questions(QUESTIONS)
    return questions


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
    lines = SNAPSHOT.read_text(encoding="utf-8").splitlines() if SNAPSHOT.is_file() else []
    assert lines, "the snapshot is not committed"
    for line in lines:
        stored = json.loads(line)
        assert json.loads(HistoryRecord.model_validate(stored).model_dump_json()) == stored
        texts = [stored["pull_request"]["title"]] + [item["text"] for item in stored["findings"]]
        assert [redact_secrets(text) for text in texts] == texts


def test_baseline_hashes_match_committed_inputs() -> None:
    assert BASELINE.is_file(), "the baseline is not committed"
    baseline = schema.Baseline.model_validate_json(BASELINE.read_bytes())
    assert baseline.snapshot.sha256 == harness.file_sha256(SNAPSHOT)
    assert baseline.questions.sha256 == harness.file_sha256(QUESTIONS)


def test_baseline_reproduces_from_committed_inputs() -> None:
    assert BASELINE.is_file(), "the baseline is not committed"
    committed = schema.Baseline.model_validate_json(BASELINE.read_bytes())
    again = harness.evaluate(SNAPSHOT, QUESTIONS, commit=committed.commit, seed=committed.seed)
    assert again == committed


def test_baseline_is_provisional_until_every_label_is_checked() -> None:
    assert BASELINE.is_file(), "the baseline is not committed"
    baseline = schema.Baseline.model_validate_json(BASELINE.read_bytes())
    drafted = [item.id for item in _questions() if item.label_status == "agent-drafted"]
    assert baseline.provisional is bool(drafted)
