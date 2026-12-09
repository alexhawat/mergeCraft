"""Validated fixture schema for the labeled PR accuracy corpus."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Final

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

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
        normalized = value.strip().lstrip("./")
        if not normalized:
            raise ValueError("path must be non-empty")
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
        normalized = value.strip().lstrip("./")
        if not normalized:
            raise ValueError("path must be non-empty")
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
