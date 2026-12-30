"""The question file and the baseline file of the retrieval evaluation."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Final, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

if TYPE_CHECKING:
    from pathlib import Path

QuestionClass = Literal["why-blocked", "file-history", "decision", "similar-finding"]
QUESTION_CLASSES: Final[tuple[QuestionClass, ...]] = get_args(QuestionClass)
SystemName = Literal["filters-newest", "lexical-bm25"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class QuestionFilters(_Model):
    """Structured filters that narrow the records before anything is ranked.

    Attributes:
        kind: Only findings, or only pull request titles.
        pr: Only this pull request.
        exclude_pr: Every pull request but this one.
        path: This file, or everything under this directory.
        state: Ledger state of the finding.
        outcome: What became of the finding's thread.
    """

    kind: Literal["finding", "pull_request"] | None = None
    pr: int | None = None
    exclude_pr: int | None = None
    path: str | None = None
    state: str | None = None
    outcome: str | None = None


class RelevantRecord(_Model):
    """A record that belongs in the answer: ``pr`` or ``pr#fingerprint``."""

    key: Annotated[str, Field(pattern=r"^[1-9][0-9]*(#[0-9a-f]{1,64})?$")]
    grade: Literal[1, 2]


class Question(_Model):
    """One labelled question. A retired one keeps its row and says why."""

    id: Annotated[str, Field(min_length=1)]
    question_class: Annotated[QuestionClass, Field(alias="class")]
    question: Annotated[str, Field(min_length=1)]
    filters: QuestionFilters = Field(default_factory=QuestionFilters)
    relevant: Annotated[list[RelevantRecord], Field(min_length=1)]
    source_note: Annotated[str, Field(min_length=1)]
    label_status: Literal["agent-drafted", "human-checked"]
    retired: Annotated[str, Field(min_length=1)] | None = None

    @model_validator(mode="after")
    def _keys_are_unique(self) -> Question:
        if len(self.grades) != len(self.relevant):
            msg = "a relevant key appears twice"
            raise ValueError(msg)
        return self

    @property
    def grades(self) -> dict[str, int]:
        """Grades by record key."""
        return {item.key: item.grade for item in self.relevant}


class Score(_Model):
    """A mean over questions and its 95% bootstrap interval."""

    mean: float
    low: float
    high: float


class ScoreSet(_Model):
    """Every metric over one group of questions."""

    questions: int
    recall_at_5: Score
    recall_at_10: Score
    ndcg_at_10: Score
    mrr: Score


class SystemScores(_Model):
    """One system's scores, overall and per question class."""

    overall: ScoreSet
    classes: dict[QuestionClass, ScoreSet]


class SnapshotInfo(_Model):
    """What the run searched. ``findings_with_category`` is a share of all findings."""

    sha256: str
    repository: str
    first_pull: int
    last_pull: int
    pull_requests: int
    findings: int
    findings_with_category: float


class QuestionSetInfo(_Model):
    """What the run asked."""

    sha256: str
    scored: int
    retired: int
    human_checked: int


class MissCounts(_Model):
    """Relevant records the lexical index left out of its first ten, by cause."""

    no_shared_word: int
    no_text: int
    filtered_out: int
    ranked_lower: int


class Condition(_Model):
    """A decision rule and whether these numbers meet it; ``None`` when they cannot say."""

    name: str
    requires: str
    measured: str
    holds: bool | None


class Baseline(_Model):
    """One scored run. ``provisional`` until a person has checked every scored label."""

    schema_version: Literal["1"] = "1"
    provisional: bool
    commit: Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
    seed: int
    snapshot: SnapshotInfo
    questions: QuestionSetInfo
    systems: dict[SystemName, SystemScores]
    misses: MissCounts
    conditions: list[Condition]


def load_questions(path: Path) -> list[Question]:
    """Read and validate a question file.

    Raises:
        ValueError: A line is invalid or repeats an id; the message names the line.
    """
    questions: dict[str, Question] = {}
    for position, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        try:
            question = Question.model_validate_json(line)
        except ValidationError as err:
            msg = f"{path} line {position} is not a valid question: {err}"
            raise ValueError(msg) from err
        if question.id in questions:
            msg = f"{path} line {position} repeats the id {question.id}"
            raise ValueError(msg)
        questions[question.id] = question
    return list(questions.values())
