"""Exporting the retrieval labels for a person to check, and importing the answers."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from evals.history_retrieval import label_review, schema
from jsonschema import Draft202012Validator

from mergecraft.history.record import HistoryFinding, HistoryRecord, PullRequestPart, ReviewRound

if TYPE_CHECKING:
    from pathlib import Path

REVIEWER = "reviewer-" + "zeta"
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


def _key(number: int) -> str:
    return f"{number}#{_fingerprint(number)}"


def _record(number: int) -> HistoryRecord:
    """Return pull request ``number``: 1-6 hold one finding each, 7-12 a title only."""
    findings = []
    if number <= len(TOPICS):
        path, text = TOPICS[number - 1]
        findings = [
            HistoryFinding(
                fingerprint=_fingerprint(number),
                path=path,
                line=number * 10,
                text=f"**MC-{number:06x}**\n\n**Correctness** | **Major**\n\n{text}",
                # Pull request 2 keeps no link, as a finding known only from the ledger.
                url=""
                if number == 2
                else f"https://github.com/acme/demo/pull/{number}#discussion_r{number}",
                state="open",
                outcome="fixed" if number % 2 else "ignored",
                outcome_reason="thread resolved" if number % 2 else "merged with thread still open",
                first_round=1,
                last_round=1,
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
            url=f"https://github.com/acme/demo/pull/{number}",
        ),
        rounds=[ReviewRound(review_id=number, round_index=1, verdict="request_changes")],
        findings=findings,
    )


def _question(name: str, group: str, text: str, relevant: dict[str, int], **filters: Any) -> Any:
    row = {"id": name, "class": group, "question": text}
    if filters:
        row["filters"] = filters
    return row | {
        "relevant": [{"key": key, "grade": grade} for key, grade in relevant.items()],
        "source_note": f"Text is the opening of {_key(1)}. Synthetic labels."
        if group == "similar-finding"
        else "Synthetic labels for a test.",
        "label_status": "agent-drafted",
    }


QUESTIONS = [
    _question("w1", "why-blocked", "What was wrong with uploads?", {_key(3): 2, "3": 1}),
    _question("f1", "file-history", "Cache tenant?", {_key(2): 2, _key(4): 1}, path="src/cache.py"),
    _question("d1", "decision", "When did we rotate signing keys?", {"8": 2}),
    _question(
        "s1",
        "similar-finding",
        "The retry budget leaks.",
        {_key(5): 2, _key(6): 1},
        kind="finding",
        exclude_pr=1,
    ),
]


@pytest.fixture
def snapshot(tmp_path: Path) -> Path:
    path = tmp_path / "records.jsonl"
    path.write_text(
        "".join(f"{_record(number).model_dump_json()}\n" for number in range(1, 13)),
        encoding="utf-8",
    )
    return path


@pytest.fixture
def questions(tmp_path: Path) -> Path:
    path = tmp_path / "questions.jsonl"
    path.write_text("".join(f"{json.dumps(row)}\n" for row in QUESTIONS), encoding="utf-8")
    return path


def _items(questions: Path, snapshot: Path, group: str | None = None) -> dict[str, Any]:
    source = label_review.build_source(questions, snapshot, question_class=group)
    return {f"{item['question_id']}/{item['record']['key']}": item for item in source["items"]}


def _rows(path: Path) -> dict[str, Any]:
    return {
        row["id"]: row for row in map(json.loads, path.read_text(encoding="utf-8").splitlines())
    }


def _labels(row: Any) -> dict[str, int]:
    return {item["key"]: item["grade"] for item in row["relevant"]}


def _workflow_record(item: Any, choice: str, **extra: str) -> Any:
    """Return one record of the workflow-shaped export for ``item``."""
    field = "label_similar" if item["question_class"] == "similar-finding" else "label_answer"
    other = "label_answer" if field == "label_similar" else "label_similar"
    return {
        "pair_id": item["item_id"],
        "content_sha256": item["content_sha256"],
        "question_id": item["question_id"],
        "record_key": item["record"]["key"],
        field: choice,
        other: None,
        "question_problem": extra.get("question_problem"),
        "missing_record": extra.get("missing_record"),
    }


def _raw_row(item: Any, choice: str, *, at: str = "2026-02-01T10:00:00Z", **extra: Any) -> Any:
    """Return one raw response row, as the raw export and the JSONL sink write it."""
    field = "label_similar" if item["question_class"] == "similar-finding" else "label_answer"
    answers = {field: choice} | {
        key: extra[key] for key in ("question_problem", "missing_record") if key in extra
    }
    return {
        "op_id": f"op-{item['item_id']}-{at}",
        "source_id": "history-labels",
        "external_id": item["item_id"],
        "item_revision": 1,
        "workflow_id": label_review.WORKFLOW_ID,
        "workflow_version": 1,
        "user_id": extra.get("user", REVIEWER),
        "status": extra.get("status", "answered"),
        "answers": answers,
        "note": None,
        "flagged": False,
        "active_ms": 1200,
        "served_at": at,
        "submitted_at": at,
    }


def _export_file(tmp_path: Path, records: list[Any]) -> Path:
    path = tmp_path / "answers.json"
    path.write_text(json.dumps({"schema_version": "1", "labels": records}), encoding="utf-8")
    return path


def _sink_file(tmp_path: Path, rows: list[Any]) -> Path:
    path = tmp_path / "responses.jsonl"
    path.write_text("".join(f"{json.dumps(row)}\n" for row in rows), encoding="utf-8")
    return path


def _plan(questions: Path, snapshot: Path, answers: Path) -> label_review.ImportPlan:
    return label_review.plan_import(questions, snapshot, label_review.read_answers(answers))


def test_export_makes_one_item_per_question_and_record(questions: Path, snapshot: Path) -> None:
    source = label_review.build_source(questions, snapshot)
    assert source["workflow"] == label_review.WORKFLOW_ID
    assert [(item["question_id"], item["record"]["key"]) for item in source["items"]] == [
        (row["id"], label["key"]) for row in QUESTIONS for label in row["relevant"]
    ]
    assert len({item["item_id"] for item in source["items"]}) == 7


def test_export_is_deterministic_and_filters_by_class(
    questions: Path, snapshot: Path, tmp_path: Path
) -> None:
    out = tmp_path / "similar.source.json"
    command = ["export", "--questions", str(questions), "--snapshot", str(snapshot)]
    assert label_review.main([*command, "--class", "similar-finding", "--out", str(out)]) == 0
    first = out.read_bytes()
    assert label_review.main([*command, "--class", "similar-finding", "--out", str(out)]) == 0
    assert out.read_bytes() == first
    source = json.loads(first)
    assert source["source_id"] == "history-labels-similar-finding"
    assert {item["question_class"] for item in source["items"]} == {"similar-finding"}
    everything = _items(questions, snapshot)
    assert [item["item_id"] for item in source["items"]] == [
        item["item_id"] for item in everything.values() if item["question_id"] == "s1"
    ]


def test_export_shows_the_record_in_words(questions: Path, snapshot: Path) -> None:
    items = _items(questions, snapshot)
    finding = items[f"s1/{_key(5)}"]
    assert finding["headline"] != finding["question"] == "The retry budget leaks."
    assert finding["source"] == {
        "pull_request": "#1 chore: change 1",
        "location": "src/retry.py:10",
        "url": "https://github.com/acme/demo/pull/1#discussion_r1",
    }
    assert finding["scope"] == "findings only; every pull request except #1"
    assert finding["record"] == {
        "key": _key(5),
        "kind": "Finding",
        "pull_request": "#5 chore: change 5",
        "pull_request_state": "merged on 2026-01-05",
        "location": "src/login.py:50",
        "tags": "Correctness · Major",
        "text": "An expired session is still accepted.",
        "text_missing": False,
        "outcome": "fixed: thread resolved",
        "raised": "in review round 1, which requested changes",
        "url": "https://github.com/acme/demo/pull/5#discussion_r5",
        "pull_request_url": "https://github.com/acme/demo/pull/5",
    }
    assert (finding["current_label"], items[f"s1/{_key(6)}"]["current_label"]) == (
        "Same issue",
        "Related",
    )
    title = items["d1/8"]
    assert title["headline"] == title["question"]
    assert title["record"]["kind"] == "Pull request title"
    assert title["record"]["pull_request"] == "#8 feat: rotate signing keys"
    assert title["record"]["url"] == "https://github.com/acme/demo/pull/8"
    assert (title["current_label"], items["w1/3"]["current_label"]) == (
        "Answers the question",
        "Related background",
    )
    assert title["source"] is None
    assert title["scope"] is None


def test_export_builds_a_link_for_a_record_without_one(questions: Path, snapshot: Path) -> None:
    record = _items(questions, snapshot)[f"f1/{_key(2)}"]["record"]
    assert record["url"] == "https://github.com/acme/demo/pull/2"


def test_export_never_shows_a_grade_number_or_a_search_result(
    questions: Path, snapshot: Path
) -> None:
    workflow = label_review.load_workflow()
    shown = json.dumps([workflow["display"], workflow["question"], workflow["form"]]).lower()
    assert "grade" not in shown
    for item in _items(questions, snapshot).values():
        assert not {"grade", "rank", "score", "source_note"} & set(_flat_keys(item))
        assert "grade" not in json.dumps(item).lower()


def _flat_keys(value: Any) -> list[str]:
    if not isinstance(value, dict):
        return []
    return [*value, *(key for inner in value.values() for key in _flat_keys(inner))]


def test_export_bounds_untrusted_text(tmp_path: Path, snapshot: Path) -> None:
    path = tmp_path / "questions.jsonl"
    row = _question("f2", "file-history", "word " * 900, {_key(1): 2})
    path.write_text(json.dumps(row) + "\n", encoding="utf-8")
    item = _items(path, snapshot)[f"f2/{_key(1)}"]
    assert len(item["question"]) == label_review.TEXT_LIMIT
    assert item["question"].endswith("…")
    assert len(item["record"]["text"]) <= label_review.TEXT_LIMIT


def test_exported_items_fit_the_committed_workflow(questions: Path, snapshot: Path) -> None:
    validator = Draft202012Validator(label_review.load_workflow()["item"]["schema"])
    for item in label_review.build_source(questions, snapshot)["items"]:
        assert list(validator.iter_errors(item)) == []


def test_workflow_choices_are_the_ones_the_import_understands() -> None:
    fields = {field["name"]: field for field in label_review.load_workflow()["form"]["fields"]}
    for name, choices in label_review.CHOICES.items():
        assert [option["value"] for option in fields[name]["options"]] == [*choices, "bad_question"]
        assert [option["label"] for option in fields[name]["options"]][:3] == [
            choice.label for choice in choices.values()
        ]
        assert all(option["help"] for option in fields[name]["options"])


def test_round_trip_from_workflow_export(questions: Path, snapshot: Path, tmp_path: Path) -> None:
    items = _items(questions, snapshot)
    answers = _export_file(
        tmp_path,
        [
            _workflow_record(items[f"s1/{_key(5)}"], "related"),
            _workflow_record(items[f"s1/{_key(6)}"], "not_related"),
            _workflow_record(items[f"w1/{_key(3)}"], "answers"),
            _workflow_record(items["w1/3"], "answers"),
            _workflow_record(items["d1/8"], "answers"),
        ],
    )
    plan = _plan(questions, snapshot, answers)
    questions.write_text(plan.text, encoding="utf-8")
    rows = _rows(questions)
    assert _labels(rows["s1"]) == {_key(5): 1}
    assert _labels(rows["w1"]) == {_key(3): 2, "3": 2}
    assert _labels(rows["d1"]) == {"8": 2}
    assert [rows[name]["label_status"] for name in ("s1", "w1", "d1", "f1")] == [
        "human-checked",
        "human-checked",
        "human-checked",
        "agent-drafted",
    ]
    assert rows["f1"] == QUESTIONS[1]
    assert plan.refused == []
    assert len(schema.load_questions(questions)) == 4


def test_round_trip_from_raw_export_and_sink_lines(
    questions: Path, snapshot: Path, tmp_path: Path
) -> None:
    items = _items(questions, snapshot)
    rows = [
        _raw_row(items[f"f1/{_key(2)}"], "background", at="2026-02-01T10:00:00Z"),
        # The same person answers again: the later answer is the current one.
        _raw_row(items[f"f1/{_key(2)}"], "answers", at="2026-02-01T11:00:00Z"),
        _raw_row(items[f"f1/{_key(4)}"], "answers", at="2026-02-01T10:30:00Z"),
        _raw_row(items["d1/8"], "answers", status="skipped"),
    ]
    sink = _plan(questions, snapshot, _sink_file(tmp_path, rows))
    raw = tmp_path / "raw.json"
    raw.write_text(json.dumps({"records": rows[1:]}), encoding="utf-8")
    assert _plan(questions, snapshot, raw).text == sink.text
    questions.write_text(sink.text, encoding="utf-8")
    result = _rows(questions)
    assert _labels(result["f1"]) == {_key(2): 2, _key(4): 2}
    assert result["f1"]["label_status"] == "human-checked"
    assert result["d1"] == QUESTIONS[2]


def test_answers_that_do_not_match_the_current_file_are_refused(
    questions: Path, snapshot: Path, tmp_path: Path
) -> None:
    items = _items(questions, snapshot)
    stale_hash = _workflow_record(items["d1/8"], "background") | {"content_sha256": "0" * 64}
    unknown = _workflow_record(items["w1/3"], "not_relevant") | {"pair_id": "w1.3.000000000000"}
    plan = _plan(questions, snapshot, _export_file(tmp_path, [stale_hash, unknown]))
    assert plan.text == questions.read_text(encoding="utf-8")
    assert sorted(item.pair_id for item in plan.refused) == [
        items["d1/8"]["item_id"],
        "w1.3.000000000000",
    ]


def test_answers_given_before_the_question_changed_are_refused(
    questions: Path, snapshot: Path, tmp_path: Path
) -> None:
    before = _items(questions, snapshot)["d1/8"]
    changed = [
        row | {"question": "Who rotated the keys?"} if row["id"] == "d1" else row
        for row in QUESTIONS
    ]
    questions.write_text("".join(f"{json.dumps(row)}\n" for row in changed), encoding="utf-8")
    assert _items(questions, snapshot)["d1/8"]["item_id"] != before["item_id"]
    plan = _plan(questions, snapshot, _sink_file(tmp_path, [_raw_row(before, "background")]))
    assert plan.text == questions.read_text(encoding="utf-8")
    assert [item.pair_id for item in plan.refused] == [before["item_id"]]


def test_answers_for_another_workflow_are_refused(
    questions: Path, snapshot: Path, tmp_path: Path
) -> None:
    row = _raw_row(_items(questions, snapshot)["d1/8"], "background") | {"workflow_id": "other"}
    plan = _plan(questions, snapshot, _sink_file(tmp_path, [row]))
    assert plan.text == questions.read_text(encoding="utf-8")
    assert len(plan.refused) == 1


def test_partial_answers_leave_the_question_agent_drafted(
    questions: Path, snapshot: Path, tmp_path: Path
) -> None:
    items = _items(questions, snapshot)
    answers = _export_file(tmp_path, [_workflow_record(items[f"s1/{_key(6)}"], "same_issue")])
    plan = _plan(questions, snapshot, answers)
    questions.write_text(plan.text, encoding="utf-8")
    row = _rows(questions)["s1"]
    assert _labels(row) == {_key(5): 2, _key(6): 2}
    assert row["label_status"] == "agent-drafted"


def test_a_bad_question_is_retired_with_its_reason(
    questions: Path, snapshot: Path, tmp_path: Path
) -> None:
    items = _items(questions, snapshot)
    answers = _export_file(
        tmp_path,
        [
            _workflow_record(
                items[f"s1/{_key(5)}"],
                "bad_question",
                question_problem="The text is a  fragment\nthat names no defect.",
            )
        ],
    )
    plan = _plan(questions, snapshot, answers)
    questions.write_text(plan.text, encoding="utf-8")
    row = _rows(questions)["s1"]
    assert row["retired"] == "The text is a fragment that names no defect."
    assert _labels(row) == _labels(QUESTIONS[3])
    assert row["label_status"] == "agent-drafted"
    assert [item.retired is None for item in schema.load_questions(questions)].count(False) == 1
    assert (
        label_review.build_source(questions, snapshot, question_class="similar-finding")["items"]
        == []
    )


def test_a_label_for_a_retired_question_is_refused(
    questions: Path, snapshot: Path, tmp_path: Path
) -> None:
    items = _items(questions, snapshot)
    retired = [
        row | {"retired": "Names no defect."} if row["id"] == "s1" else row for row in QUESTIONS
    ]
    questions.write_text("".join(f"{json.dumps(row)}\n" for row in retired), encoding="utf-8")
    answers = [
        _raw_row(items[f"s1/{_key(5)}"], "related"),
        _raw_row(items[f"s1/{_key(6)}"], "not_related"),
    ]
    plan = _plan(questions, snapshot, _sink_file(tmp_path, answers))
    assert plan.text == questions.read_text(encoding="utf-8")
    assert sorted(item.pair_id for item in plan.refused) == sorted(
        item["item_id"] for name, item in items.items() if name.startswith("s1/")
    )
    assert plan.counts["similar-finding"] == label_review.ClassCounts()

    # Calling it bad again is not an error and changes nothing.
    again = _raw_row(
        items[f"s1/{_key(5)}"], "bad_question", question_problem="Still names no defect."
    )
    repeat = _plan(questions, snapshot, _sink_file(tmp_path, [again]))
    assert repeat.text == questions.read_text(encoding="utf-8")
    assert repeat.refused == []


def test_a_bad_question_without_a_reason_is_refused(
    questions: Path, snapshot: Path, tmp_path: Path
) -> None:
    item = _items(questions, snapshot)["d1/8"]
    plan = _plan(questions, snapshot, _sink_file(tmp_path, [_raw_row(item, "bad_question")]))
    assert plan.text == questions.read_text(encoding="utf-8")
    assert len(plan.refused) == 1


def test_people_who_disagree_change_nothing(
    questions: Path, snapshot: Path, tmp_path: Path
) -> None:
    item = _items(questions, snapshot)["d1/8"]
    rows = [_raw_row(item, "answers"), _raw_row(item, "background", user="reviewer-eta")]
    plan = _plan(questions, snapshot, _sink_file(tmp_path, rows))
    assert plan.text == questions.read_text(encoding="utf-8")
    assert plan.undecided == {"d1": "people gave different answers for 8"}


def test_a_question_left_without_records_changes_nothing(
    questions: Path, snapshot: Path, tmp_path: Path
) -> None:
    item = _items(questions, snapshot)["d1/8"]
    plan = _plan(
        questions, snapshot, _export_file(tmp_path, [_workflow_record(item, "not_relevant")])
    )
    assert plan.text == questions.read_text(encoding="utf-8")
    assert "d1" in plan.undecided


def test_a_missing_record_is_noted_and_never_added(
    questions: Path, snapshot: Path, tmp_path: Path
) -> None:
    item = _items(questions, snapshot)["d1/8"]
    record = _workflow_record(item, "answers", missing_record="Pull request 9 also rotated keys.")
    plan = _plan(questions, snapshot, _export_file(tmp_path, [record]))
    assert plan.follow_ups == [
        {"question_id": "d1", "missing_record": "Pull request 9 also rotated keys."}
    ]
    assert _labels(_rows_of(plan.text)["d1"]) == {"8": 2}


def _rows_of(text: str) -> dict[str, Any]:
    return {row["id"]: row for row in map(json.loads, text.splitlines())}


def test_import_is_a_dry_run_until_apply(
    questions: Path, snapshot: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    items = _items(questions, snapshot)
    rows = [
        _raw_row(items[f"s1/{_key(5)}"], "related", missing_record="See pull request 9."),
        _raw_row(items[f"s1/{_key(6)}"], "not_related"),
    ]
    answers = _sink_file(tmp_path, rows)
    notes = tmp_path / "follow-ups.jsonl"
    command = [
        "import",
        str(answers),
        "--questions",
        str(questions),
        "--snapshot",
        str(snapshot),
        "--follow-ups",
        str(notes),
    ]
    before = questions.read_bytes()
    assert label_review.main(command) == 0
    report = capsys.readouterr().out
    assert questions.read_bytes() == before
    assert not notes.exists()
    assert "Dry run" in report
    assert "from what the records say, never to raise a score" in report
    assert "similar-finding" in report
    assert "before" in report
    assert "after" in report

    assert label_review.main([*command, "--apply"]) == 0
    assert _labels(_rows(questions)["s1"]) == {_key(5): 1}
    assert _rows(questions)["s1"]["label_status"] == "human-checked"
    assert json.loads(notes.read_text(encoding="utf-8")) == {
        "question_id": "s1",
        "missing_record": "See pull request 9.",
    }
    written = questions.read_text(encoding="utf-8") + notes.read_text(encoding="utf-8")
    assert REVIEWER not in written + capsys.readouterr().out

    # The same answers again find nothing left to change.
    applied = questions.read_bytes()
    assert label_review.main([*command, "--apply"]) == 0
    assert questions.read_bytes() == applied
    assert len(notes.read_text(encoding="utf-8").splitlines()) == 1


def test_report_counts_checked_changed_and_retired(
    questions: Path, snapshot: Path, tmp_path: Path
) -> None:
    items = _items(questions, snapshot)
    answers = _export_file(
        tmp_path,
        [
            _workflow_record(items[f"s1/{_key(5)}"], "related"),
            _workflow_record(items[f"s1/{_key(6)}"], "related"),
            _workflow_record(
                items["d1/8"], "bad_question", question_problem="Nothing here records a rotation."
            ),
        ],
    )
    plan = _plan(questions, snapshot, answers)
    assert plan.counts["similar-finding"] == label_review.ClassCounts(checked=1, changed=1)
    assert plan.counts["decision"] == label_review.ClassCounts(retired=1)
    assert plan.counts["why-blocked"] == label_review.ClassCounts()
