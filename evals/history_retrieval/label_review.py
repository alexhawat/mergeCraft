"""Hand the retrieval labels to a person through HITL, and take the answers back.

    python -m evals.history_retrieval.label_review export [--class CLASS] [--out FILE]
    python -m evals.history_retrieval.label_review import ANSWERS [--apply]

``export`` writes a HITL source file with one item per question and labelled
record. ``import`` reads HITL's answers and reports what they change in the
question file; it writes only with ``--apply``. Both work offline.

A label is corrected from what the records say, never to raise a score. The
import prints the scores before and after as a record of the effect.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, cast

from evals.history_retrieval import harness
from evals.history_retrieval.schema import QUESTION_CLASSES, Question, QuestionClass
from mergecraft.history.record import HistoryFinding, HistoryRecord, clean_text
from mergecraft.utils.atomic_write import write_text_atomically

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

Row = dict[str, Any]

HITL_DIR: Final[Path] = harness.DATA_DIR / "hitl"
WORKFLOW: Final[Path] = HITL_DIR / "workflow.json"
FOLLOW_UPS: Final[Path] = harness.DATA_DIR / "label_follow_ups.jsonl"
WORKFLOW_ID: Final[str] = "mergecraft-history-labels"
SOURCE_PREFIX: Final[str] = "history-labels"
TEXT_LIMIT: Final[int] = 2_000
REASON_LIMIT: Final[int] = 300
NOTE_LIMIT: Final[int] = 500
BAD_QUESTION: Final[str] = "bad_question"
RULE: Final[str] = (
    "Rule: correct a label from what the records say, never to raise a score. "
    "The scores below record the effect; they are not a target."
)

_HASH_CHARS: Final[int] = 12
_UNCHECKED: Final[str] = "0" * 40
_SOURCE_RE: Final[re.Pattern[str]] = re.compile(r"opening of ([1-9][0-9]*#[0-9a-f]+)")
_ID_LINE_RE: Final[re.Pattern[str]] = re.compile(r"\*\*MC-[0-9a-f]+\*\*")
_TAGS_RE: Final[re.Pattern[str]] = re.compile(r"\*\*[^*]+\*\*( \| \*\*[^*]+\*\*)*")
_CLASS_NAMES: Final[dict[QuestionClass, str]] = {
    "why-blocked": "Why was it blocked",
    "file-history": "History of a file",
    "decision": "A past decision",
    "similar-finding": "Similar finding",
}
_SIMILAR_HEADLINE: Final[str] = "Was this defect raised before, on another pull request?"
_VERDICTS: Final[dict[str, str]] = {
    "request_changes": "requested changes",
    "comment": "only commented",
    "approve": "approved",
}
# What the item shows that a judgement does not depend on.
_NOT_JUDGED: Final[frozenset[str]] = frozenset(
    {"item_id", "content_sha256", "position", "current_label", "label_origin"}
)


@dataclass(frozen=True, slots=True)
class Choice:
    """One answer a person can give for a record, and the grade the harness scores."""

    label: str
    grade: int | None


# Per form field of the workflow: the answer's value, its name on screen and its
# grade. A grade of ``None`` removes the label.
CHOICES: Final[dict[str, dict[str, Choice]]] = {
    "label_similar": {
        "same_issue": Choice("Same issue", 2),
        "related": Choice("Related", 1),
        "not_related": Choice("Not related", None),
    },
    "label_answer": {
        "answers": Choice("Answers the question", 2),
        "background": Choice("Related background", 1),
        "not_relevant": Choice("Not relevant", None),
    },
}


def _choices(question_class: str) -> dict[str, Choice]:
    """Return the answers offered for a question of this class."""
    return CHOICES["label_similar" if question_class == "similar-finding" else "label_answer"]


def _label_name(question_class: str, grade: int) -> str:
    """Return a grade in the words a person sees."""
    return next(item.label for item in _choices(question_class).values() if item.grade == grade)


@dataclass(frozen=True, slots=True)
class Answer:
    """One answer read from HITL. ``person`` only tells people apart and is never written."""

    pair_id: str
    choice: str
    question_problem: str = ""
    missing_record: str = ""
    content_sha256: str | None = None
    workflow_id: str | None = None
    person: str = ""
    submitted_at: str = ""


@dataclass(frozen=True, slots=True)
class Refusal:
    """An answer that was not applied, and why."""

    pair_id: str
    reason: str


@dataclass(slots=True)
class ClassCounts:
    """What one import does to the questions of one class."""

    checked: int = 0
    changed: int = 0
    retired: int = 0


@dataclass(slots=True)
class ImportPlan:
    """The question file after the answers, and everything the report says about it."""

    text: str
    counts: dict[str, ClassCounts]
    changes: list[str] = field(default_factory=list)
    refused: list[Refusal] = field(default_factory=list)
    undecided: dict[str, str] = field(default_factory=dict)
    follow_ups: list[dict[str, str]] = field(default_factory=list)
    answers: int = 0


def load_workflow() -> Row:
    """Return the committed HITL workflow."""
    return cast("Row", json.loads(WORKFLOW.read_bytes()))


def _read_rows(path: Path) -> list[Row]:
    """Read the question file as rows that keep their key order, after validating it."""
    rows = [cast("Row", json.loads(line)) for line in path.read_bytes().splitlines()]
    for position, row in enumerate(rows, start=1):
        try:
            Question.model_validate(row)
        except ValueError as err:
            msg = f"{path} line {position} is not a valid question: {err}"
            raise ValueError(msg) from err
    return rows


def _dump_rows(rows: Iterable[Row]) -> str:
    """Return rows in the question file's format."""
    return "".join(f"{json.dumps(row)}\n" for row in rows)


def _read_records(path: Path) -> list[HistoryRecord]:
    """Read a snapshot."""
    return [HistoryRecord.model_validate_json(line) for line in path.read_bytes().splitlines()]


def _by_key(
    records: Sequence[HistoryRecord],
) -> dict[str, tuple[HistoryRecord, HistoryFinding | None]]:
    """Return every record under the key a label names it by."""
    found: dict[str, tuple[HistoryRecord, HistoryFinding | None]] = {}
    for record in records:
        number = record.pull_request.number
        found[str(number)] = (record, None)
        for finding in record.findings:
            found[f"{number}#{finding.fingerprint}"] = (record, finding)
    return found


def _pull_url(record: HistoryRecord) -> str:
    """Return the pull request's page, built when the record carries no link."""
    number = record.pull_request.number
    return record.pull_request.url or f"https://github.com/{record.repository}/pull/{number}"


def _pull_name(record: HistoryRecord) -> str:
    return f"#{record.pull_request.number} {record.pull_request.title}"


def _pull_state(record: HistoryRecord) -> str:
    pull = record.pull_request
    if pull.merged:
        return f"merged on {pull.merged_at[:10]}" if pull.merged_at else "merged"
    return "closed without merging" if pull.state == "closed" else "open"


def _location(finding: HistoryFinding) -> str | None:
    if not finding.path:
        return None
    return f"{finding.path}:{finding.line}" if finding.line else finding.path


def _bounded(text: str, limit: int = TEXT_LIMIT) -> str:
    """Return untrusted text redacted and cut to ``limit`` characters, marked when cut."""
    cleaned = clean_text(text, limit=limit + 1)
    return cleaned if len(cleaned) <= limit else f"{cleaned[: limit - 1].rstrip()}…"


def _one_line(text: str, limit: int) -> str:
    """Return what a person typed as one redacted line of at most ``limit`` characters."""
    return clean_text(" ".join(text.split()), limit=limit)


def _tags_and_body(text: str) -> tuple[str | None, str | None]:
    """Split a finding's text into the reviewer's tag line and what it says."""
    parts = [part.strip() for part in text.split("\n\n") if part.strip()]
    if parts and _ID_LINE_RE.fullmatch(parts[0]):
        parts = parts[1:]
    tags = None
    if parts and _TAGS_RE.fullmatch(parts[0]):
        tags = " · ".join(tag.strip("* ") for tag in parts[0].split(" | "))
        parts = parts[1:]
    return tags, _bounded("\n\n".join(parts)) or None


def _outcome(finding: HistoryFinding) -> str:
    parts = []
    if finding.outcome:
        reason = f": {finding.outcome_reason}" if finding.outcome_reason else ""
        parts.append(f"{finding.outcome}{reason}")
    if finding.state != "open":
        parts.append(f"the review's ledger marks it {finding.state}")
    return "; ".join(parts) or "not recorded"


def _raised(record: HistoryRecord, finding: HistoryFinding) -> str | None:
    if finding.first_round is None:
        return None
    verdict = next(
        (item.verdict for item in record.rounds if item.round_index == finding.first_round), None
    )
    said = f", which {_VERDICTS[verdict]}" if verdict in _VERDICTS else ""
    return f"in review round {finding.first_round}{said}"


def _shown_record(key: str, record: HistoryRecord, finding: HistoryFinding | None) -> Row:
    """Return what the screen shows of one labelled record."""
    shown: Row = {
        "key": key,
        "kind": "Finding" if finding else "Pull request title",
        "pull_request": _pull_name(record),
        "pull_request_state": _pull_state(record),
        "location": None,
        "tags": None,
        "text": None,
        "text_missing": False,
        "outcome": None,
        "raised": None,
        "url": _pull_url(record),
        "pull_request_url": _pull_url(record),
    }
    if finding:
        tags, body = _tags_and_body(finding.text)
        shown |= {
            "location": _location(finding),
            "tags": tags,
            "text": body,
            "text_missing": body is None,
            "outcome": _outcome(finding),
            "raised": _raised(record, finding),
            "url": finding.url or _pull_url(record),
        }
    return shown


def _scope(filters: Mapping[str, Any]) -> str | None:
    """Return a question's filters as a phrase, or nothing when it searches everything."""
    kinds = {"finding": "findings only", "pull_request": "pull request titles only"}
    phrases = {
        "kind": lambda value: kinds[value],
        "pr": lambda value: f"pull request #{value} only",
        "exclude_pr": lambda value: f"every pull request except #{value}",
        "path": lambda value: f"the file or directory {value}",
        "state": lambda value: f"findings the ledger marks {value}",
        "outcome": lambda value: f"findings whose outcome is {value}",
    }
    parts = [phrases[name](value) for name, value in filters.items() if value is not None]
    return "; ".join(parts) or None


def _source(
    row: Row, records: Mapping[str, tuple[HistoryRecord, HistoryFinding | None]]
) -> Row | None:
    """Return the finding a ``similar-finding`` question was cut from, when its note names it."""
    named = _SOURCE_RE.search(row["source_note"]) if row["class"] == "similar-finding" else None
    if named is None or named.group(1) not in records:
        return None
    record, finding = records[named.group(1)]
    if finding is None:
        return None
    return {
        "pull_request": _pull_name(record),
        "location": _location(finding),
        "url": finding.url or _pull_url(record),
    }


def _content_sha256(item: Row) -> str:
    """Hash what a judgement depends on: the question and the record, not the label."""
    judged = {name: value for name, value in item.items() if name not in _NOT_JUDGED}
    data = json.dumps(judged, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(data.encode()).hexdigest()


def _question_items(
    row: Row, records: Mapping[str, tuple[HistoryRecord, HistoryFinding | None]]
) -> list[Row]:
    """Return one item per labelled record of a question, in the question's order."""
    group: QuestionClass = row["class"]
    similar = group == "similar-finding"
    shared: Row = {
        "question_id": row["id"],
        "question_class": group,
        "class_name": _CLASS_NAMES[group],
        "headline": _SIMILAR_HEADLINE if similar else _bounded(row["question"]),
        "question": _bounded(row["question"]),
        "scope": _scope(row.get("filters", {})),
        "source": _source(row, records),
    }
    checked = row["label_status"] == "human-checked"
    items = []
    for position, label in enumerate(row["relevant"], start=1):
        key: str = label["key"]
        if key not in records:
            msg = f"question {row['id']}: {key} is not in the snapshot"
            raise ValueError(msg)
        item = shared | {
            "record": _shown_record(key, *records[key]),
            "position": f"record {position} of {len(row['relevant'])} for this question",
            "current_label": _label_name(group, label["grade"]),
            "label_origin": "checked by a person"
            if checked
            else "drafted by an agent, not yet checked by a person",
        }
        digest = _content_sha256(item)
        item_id = f"{row['id']}.{key.replace('#', '-')}.{digest[:_HASH_CHARS]}"
        items.append({"item_id": item_id, "content_sha256": digest} | item)
    return items


def build_source(
    questions: Path, snapshot: Path, *, question_class: str | None = None
) -> dict[str, Any]:
    """Build the HITL source file for the questions still in use.

    Args:
        questions (Path): Labelled questions as JSON lines.
        snapshot (Path): History records as JSON lines.
        question_class (str | None, optional): Only this class; every class by default.

    Returns:
        dict[str, Any]: Equal for equal inputs. An item id names the question, the
        record and a hash of what is judged, so an unchanged pair keeps its id.

    Raises:
        ValueError: A question is invalid, or a label names a record the snapshot lacks.
    """
    records = _by_key(_read_records(snapshot))
    rows = [
        row
        for row in _read_rows(questions)
        if row.get("retired") is None and question_class in (None, row["class"])
    ]
    source_id = f"{SOURCE_PREFIX}-{question_class}" if question_class else SOURCE_PREFIX
    repository = next(iter(records.values()))[0].repository if records else ""
    return {
        "schema_version": "1",
        "source_id": source_id,
        "title": f"mergeCraft history retrieval labels: {question_class or 'every class'}",
        "workflow": WORKFLOW_ID,
        "meta": {
            "source_id": source_id,
            "repository": repository,
            "question_class": question_class,
            "questions": len(rows),
            "snapshot_sha256": harness.file_sha256(snapshot),
            "origin_paths": [
                "evals/history_retrieval/questions.jsonl",
                "evals/history_retrieval/snapshot/records.jsonl",
            ],
        },
        "items": [item for row in rows for item in _question_items(row, records)],
    }


def write_source(source: Mapping[str, Any], path: Path) -> None:
    """Write a source file as indented JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomically(path, f"{json.dumps(source, indent=2, ensure_ascii=False)}\n")


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _answer(row: Mapping[str, Any], position: int) -> Answer | None:
    """Read one exported row; ``None`` for a response that is not an answer."""
    if "pair_id" in row:
        return Answer(
            pair_id=_text(row["pair_id"]),
            choice=_text(row.get("label_similar")) or _text(row.get("label_answer")),
            question_problem=_text(row.get("question_problem")),
            missing_record=_text(row.get("missing_record")),
            content_sha256=_text(row.get("content_sha256")),
            # The workflow shape names nobody: each record is one person's current answer.
            person=f"record {position}",
        )
    if "external_id" in row and "answers" in row:
        if row.get("status") != "answered":
            return None
        answers = row["answers"]
        if isinstance(answers, str):
            answers = json.loads(answers)
        return Answer(
            pair_id=_text(row["external_id"]),
            choice=_text(answers.get("label_similar")) or _text(answers.get("label_answer")),
            question_problem=_text(answers.get("question_problem")),
            missing_record=_text(answers.get("missing_record")),
            workflow_id=_text(row.get("workflow_id")),
            person=_text(row.get("user_id")),
            submitted_at=_text(row.get("submitted_at")),
        )
    msg = f"row {position} is neither a record of the label workflow nor a raw HITL response"
    raise ValueError(msg)


def _when(answer: Answer) -> datetime:
    """Return when an answer was given; the earliest time when it does not say."""
    try:
        moment = datetime.fromisoformat(answer.submitted_at)
    except ValueError:
        return datetime.min.replace(tzinfo=UTC)
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def read_answers(path: Path) -> list[Answer]:
    """Read HITL's answers, keeping each person's latest answer per item.

    Understands the export of the label workflow as JSON or JSON lines, the raw
    export as JSON or JSON lines (also what the MCP tool ``get_results`` returns),
    and the ``responses.jsonl`` file of the JSON lines sink.

    Raises:
        ValueError: The file is none of those.
    """
    data = path.read_text(encoding="utf-8")
    try:
        document = json.loads(data)
    except json.JSONDecodeError:
        document = [json.loads(line) for line in data.splitlines() if line.strip()]
    if isinstance(document, dict):
        # A file of one JSON line is a row, not an export document.
        wrapped = document.get("labels", document.get("records"))
        document = [document] if wrapped is None else wrapped
    if not isinstance(document, list) or not all(isinstance(row, dict) for row in document):
        msg = f"{path} holds no list of HITL answers"
        raise ValueError(msg)
    latest: dict[tuple[str, str], Answer] = {}
    for position, row in enumerate(document, start=1):
        answer = _answer(row, position)
        if answer is None:
            continue
        slot = (answer.pair_id, answer.person)
        if slot not in latest or _when(answer) >= _when(latest[slot]):
            latest[slot] = answer
    return list(latest.values())


def _refusal(answer: Answer, pairs: Mapping[str, tuple[Row, str, str]]) -> str | None:
    """Return why an answer cannot be applied to the current files, if it cannot."""
    if answer.workflow_id not in (None, WORKFLOW_ID):
        return f"answered under the workflow {answer.workflow_id!r}"
    if answer.pair_id not in pairs:
        return (
            "names no question and record of the current files: the label was already "
            "removed, or the question or record changed since the export"
        )
    row, _, digest = pairs[answer.pair_id]
    if answer.content_sha256 is not None and answer.content_sha256 != digest:
        return "its content hash differs from the current files; export and answer again"
    if answer.choice == BAD_QUESTION:
        if not _one_line(answer.question_problem, REASON_LIMIT):
            return "says the question is bad and gives no reason"
    elif row.get("retired") is not None:
        # A retired question is not exported; only saying again that it is bad is harmless.
        return "labels a question that is retired; a retired question keeps its labels"
    elif answer.choice not in _choices(row["class"]):
        return f"gives the answer {answer.choice!r}, which this class of question does not offer"
    return None


def _decide(row: Row, given: Mapping[str, list[Answer]], plan: ImportPlan) -> Row:
    """Return a question's row after its answers, recording what changed in ``plan``."""
    name, group = row["id"], row["class"]
    counts = plan.counts[group]
    for key, answers in given.items():
        if len({answer.choice for answer in answers}) > 1:
            plan.undecided[name] = f"people gave different answers for {key}"
            return row
    reasons = [
        _one_line(answers[0].question_problem, REASON_LIMIT)
        for answers in given.values()
        if answers[0].choice == BAD_QUESTION
    ]
    if reasons:
        if row.get("retired") is not None:
            return row
        counts.retired += 1
        plan.changes.append(f"{name}  retired: {reasons[0]}")
        return row | {"retired": reasons[0]}
    kept = []
    changes = []
    for label in row["relevant"]:
        key, grade = label["key"], label["grade"]
        if key not in given:
            kept.append(label)
            continue
        choice = _choices(group)[given[key][0].choice]
        if choice.grade is not None:
            kept.append({"key": key, "grade": choice.grade})
        if choice.grade != grade:
            after = choice.label if choice.grade is not None else f"{choice.label}, removed"
            changes.append(f"{name}  {key}  {_label_name(group, grade)} -> {after}")
    if not kept:
        plan.undecided[name] = (
            "every record was judged not to belong; in HITL, retire the question "
            "or name the record that is missing"
        )
        return row
    complete = all(label["key"] in given for label in row["relevant"])
    status = "human-checked" if complete else row["label_status"]
    counts.changed += len(changes)
    counts.checked += complete
    plan.changes += changes
    return row | {"relevant": kept, "label_status": status}


def plan_import(questions: Path, snapshot: Path, answers: Sequence[Answer]) -> ImportPlan:
    """Work out what the answers change, without writing anything.

    A grade follows the answer, a record judged not to belong loses its label, a
    question called bad gets its ``retired`` reason and keeps its labels, and a
    question becomes ``human-checked`` only when every one of its records was
    answered. Nothing is ever added. An answer that does not match the current
    question file and snapshot, or that labels a retired question, is refused and
    listed.

    Args:
        questions (Path): Labelled questions as JSON lines.
        snapshot (Path): History records as JSON lines.
        answers (Sequence[Answer]): What ``read_answers`` returned.

    Returns:
        ImportPlan: The new question file as text, and the report's numbers.

    Raises:
        ValueError: A question is invalid, or a label names a record the snapshot lacks.
    """
    rows = _read_rows(questions)
    records = _by_key(_read_records(snapshot))
    pairs = {
        item["item_id"]: (row, item["record"]["key"], item["content_sha256"])
        for row in rows
        for item in _question_items(row, records)
    }
    plan = ImportPlan(
        text="", counts={name: ClassCounts() for name in QUESTION_CLASSES}, answers=len(answers)
    )
    given: dict[str, dict[str, list[Answer]]] = {}
    notes: dict[str, list[str]] = {}
    for answer in answers:
        if reason := _refusal(answer, pairs):
            plan.refused.append(Refusal(answer.pair_id, reason))
            continue
        row, key, _ = pairs[answer.pair_id]
        given.setdefault(row["id"], {}).setdefault(key, []).append(answer)
        if note := _one_line(answer.missing_record, NOTE_LIMIT):
            notes.setdefault(row["id"], []).append(note)
    plan.refused.sort(key=lambda item: item.pair_id)
    plan.text = _dump_rows(_decide(row, given.get(row["id"], {}), plan) for row in rows)
    plan.follow_ups = [
        {"question_id": row["id"], "missing_record": note}
        for row in rows
        for note in dict.fromkeys(notes.get(row["id"], []))
    ]
    return plan


def _scores(snapshot: Path, questions: Path) -> str:
    return harness.render_report(harness.evaluate(snapshot, questions, commit=_UNCHECKED))


def render_report(plan: ImportPlan, *, before: str, after: str, applied: bool) -> str:
    """Return what an import does, with the scores before and after it."""
    lines = [
        "Applied: the question file was rewritten."
        if applied
        else "Dry run: nothing was written. Run again with --apply to write.",
        RULE,
        "",
        f"{plan.answers} answers read, {len(plan.refused)} refused, "
        f"{len(plan.undecided)} questions left undecided.",
        f"{'class':<17}{'questions checked':>18}{'labels changed':>16}{'retired':>9}",
    ]
    lines += [
        f"{name:<17}{counts.checked:>18}{counts.changed:>16}{counts.retired:>9}"
        for name, counts in plan.counts.items()
    ]
    for title, entries in (
        ("Changes:", plan.changes),
        ("Refused answers, not applied:", [f"{r.pair_id}  {r.reason}" for r in plan.refused]),
        ("Questions left as they were:", [f"{k}  {v}" for k, v in plan.undecided.items()]),
        (
            "Missing records named, for follow-up (nothing was added):",
            [f"{item['question_id']}  {item['missing_record']}" for item in plan.follow_ups],
        ),
    ):
        if entries:
            lines += ["", title, *(f"  {entry}" for entry in entries)]
    lines += ["", "Scores before:", before, "", "Scores after:", after]
    if applied:
        lines += [
            "",
            "Next: write the baseline again, update the README tables, and export again:",
            "  uv run python -m evals.history_retrieval.harness score "
            "--out evals/history_retrieval/baseline.json",
            "  uv run python -m evals.history_retrieval.label_review export",
        ]
    return "\n".join(lines)


def _write_follow_ups(path: Path, follow_ups: Sequence[Mapping[str, str]]) -> None:
    """Add the notes to the follow-up file, once each."""
    known = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    lines = dict.fromkeys([*known, *(json.dumps(item) for item in follow_ups)])
    write_text_atomically(path, "".join(f"{line}\n" for line in lines))


def run_import(
    answers: Path, questions: Path, snapshot: Path, follow_ups: Path, *, apply: bool
) -> str:
    """Report what the answers change and, with ``apply``, write it.

    Raises:
        ValueError: A file is invalid.
    """
    plan = plan_import(questions, snapshot, read_answers(answers))
    before = _scores(snapshot, questions)
    with tempfile.TemporaryDirectory() as directory:
        candidate = Path(directory) / "questions.jsonl"
        candidate.write_text(plan.text, encoding="utf-8")
        after = _scores(snapshot, candidate)
    if apply:
        if plan.text != questions.read_text(encoding="utf-8"):
            write_text_atomically(questions, plan.text)
        if plan.follow_ups:
            _write_follow_ups(follow_ups, plan.follow_ups)
    return render_report(plan, before=before, after=after, applied=apply)


def main(argv: list[str] | None = None) -> int:
    """Run one command."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export", help="write the HITL source files")
    export.add_argument("--class", dest="question_class", choices=QUESTION_CLASSES)
    export.add_argument("--out", type=Path, help="with --class: write here instead")
    load = commands.add_parser("import", help="report what HITL's answers change")
    load.add_argument("answers", type=Path, help="a HITL export or a sink's responses.jsonl")
    load.add_argument("--apply", action="store_true", help="write the question file")
    load.add_argument("--follow-ups", type=Path, default=FOLLOW_UPS)
    for command in (export, load):
        command.add_argument("--snapshot", type=Path, default=harness.SNAPSHOT)
        command.add_argument("--questions", type=Path, default=harness.QUESTIONS)
    args = parser.parse_args(argv)

    if args.command == "import":
        report = run_import(
            args.answers, args.questions, args.snapshot, args.follow_ups, apply=args.apply
        )
        sys.stdout.write(f"{report}\n")
        return 0
    if args.out and not args.question_class:
        parser.error("--out needs --class")
    for name in [args.question_class] if args.question_class else QUESTION_CLASSES:
        source = build_source(args.questions, args.snapshot, question_class=name)
        out = args.out or HITL_DIR / f"{name}.source.json"
        write_source(source, out)
        sys.stdout.write(f"wrote {out} ({len(source['items'])} items)\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
