"""Validated fixture schema for the labeled PR accuracy corpus."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Final

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from mergecraft.evals.finding_rows import normalize_finding_path
from mergecraft.review_taxonomy import FINDING_CATEGORIES, FINDING_SEVERITIES

SCHEMA_VERSION: Final[int] = 1


class FileContext(BaseModel):
    """Pre-patch file snapshot shipped with a case for reviewer context."""

    model_config = ConfigDict(extra="forbid")

    path: str
    content: str

    @field_validator("path")
    @classmethod
    def _path_non_empty(cls, value: str) -> str:
        normalized = normalize_finding_path(value)
        if not normalized:
            raise ValueError("path must be non-empty")
        if ".." in Path(normalized).parts:
            raise ValueError("path must not contain '..' segments")
        return normalized


class GroundTruthFinding(BaseModel):
    """One labeled issue the reviewer should locate."""

    model_config = ConfigDict(extra="forbid")

    id: str
    path: str
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    title: str = ""
    severity: str
    category: str

    @field_validator("path")
    @classmethod
    def _path_non_empty(cls, value: str) -> str:
        normalized = normalize_finding_path(value)
        if not normalized:
            raise ValueError("path must be non-empty")
        if ".." in Path(normalized).parts:
            raise ValueError("path must not contain '..' segments")
        return normalized

    @field_validator("severity")
    @classmethod
    def _severity_known(cls, value: str) -> str:
        if value not in FINDING_SEVERITIES:
            msg = f"severity must be one of {FINDING_SEVERITIES!r}, got {value!r}"
            raise ValueError(msg)
        return value

    @field_validator("category")
    @classmethod
    def _category_known(cls, value: str) -> str:
        if value not in FINDING_CATEGORIES:
            msg = f"category must be one of {FINDING_CATEGORIES!r}, got {value!r}"
            raise ValueError(msg)
        return value

    @model_validator(mode="after")
    def _line_order(self) -> GroundTruthFinding:
        if self.end_line < self.start_line:
            raise ValueError("end_line must be >= start_line")
        return self


class LabeledCase(BaseModel):
    """One synthetic PR: diff, optional before-files, and expected findings."""

    model_config = ConfigDict(extra="forbid")

    id: str
    title: str
    clean: bool = False
    files: list[FileContext] = Field(default_factory=list)
    diff: str
    expected_findings: list[GroundTruthFinding] = Field(default_factory=list)

    @model_validator(mode="after")
    def _clean_consistency(self) -> LabeledCase:
        if self.clean and self.expected_findings:
            raise ValueError("clean cases must not declare expected_findings")
        if not self.clean and not self.expected_findings:
            raise ValueError("non-clean cases must declare at least one expected_finding")
        if not self.diff.strip():
            raise ValueError("diff must be non-empty")
        return self


class CorpusManifest(BaseModel):
    """Top-level dataset file validated at load time."""

    model_config = ConfigDict(extra="forbid")

    version: int
    default_line_slack: int = Field(default=3, ge=0)
    cases: list[LabeledCase]

    @field_validator("version")
    @classmethod
    def _version_supported(cls, value: int) -> int:
        if value != SCHEMA_VERSION:
            msg = f"unsupported corpus version {value}; expected {SCHEMA_VERSION}"
            raise ValueError(msg)
        return value

    @model_validator(mode="after")
    def _unique_case_ids(self) -> CorpusManifest:
        seen: set[str] = set()
        for case in self.cases:
            if case.id in seen:
                raise ValueError(f"duplicate case id {case.id!r}")
            seen.add(case.id)
        return self


def corpus_path() -> Path:
    return Path(__file__).resolve().parent / "cases" / "corpus.yaml"


def load_corpus(path: Path | None = None) -> CorpusManifest:
    target = path or corpus_path()
    raw: Any = yaml.safe_load(target.read_text(encoding="utf-8"))
    return CorpusManifest.model_validate(raw)


def replay_dir() -> Path:
    return Path(__file__).resolve().parent / "replay"


def head_added_lines(diff: str) -> dict[str, set[int]]:
    """Map each post-image path to line numbers touched by ``+`` hunks."""
    current_file: str | None = None
    new_line = 0
    by_path: dict[str, set[int]] = {}
    for line in diff.splitlines():
        if line.startswith("+++ b/"):
            current_file = line[6:].strip()
            by_path.setdefault(current_file, set())
            new_line = 0
            continue
        if current_file is None:
            continue
        if line.startswith("@@"):
            match = re.search(r"\+(\d+)", line)
            new_line = int(match.group(1)) - 1 if match else 0
            continue
        if line.startswith("+"):
            new_line += 1
            by_path[current_file].add(new_line)
        elif line.startswith(" "):
            new_line += 1
    return by_path


def validate_case_anchors(case: LabeledCase) -> None:
    """Bug-case labels must overlap a ``+`` line in the case diff (post-image)."""
    if case.clean:
        return
    added = head_added_lines(case.diff)
    for finding in case.expected_findings:
        path_lines = added.get(finding.path, set())
        if not path_lines:
            msg = f"{case.id}: no added lines for path {finding.path!r}"
            raise ValueError(msg)
        span = set(range(finding.start_line, finding.end_line + 1))
        if not span.intersection(path_lines):
            msg = (
                f"{case.id}: expected finding {finding.id!r} lines "
                f"{finding.start_line}-{finding.end_line} do not touch added diff lines"
            )
            raise ValueError(msg)


def validate_corpus_anchors(corpus: CorpusManifest) -> None:
    for case in corpus.cases:
        validate_case_anchors(case)
