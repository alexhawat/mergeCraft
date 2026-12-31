"""Validated detection-case records for the live detection eval."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Final, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from mergecraft.config.yaml_unique import safe_load_bounded
from mergecraft.evals.finding_rows import normalize_finding_path

DetectionCaseKind = Literal["bug", "clean"]
SCHEMA_VERSION: Final[int] = 1
CASE_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")


class BugLocation(BaseModel):
    """File and line range for a defect introduced by the incident PR."""

    model_config = ConfigDict(extra="forbid")

    path: str
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)

    @field_validator("path")
    @classmethod
    def _path_normalized(cls, value: str) -> str:
        normalized = normalize_finding_path(value)
        if not normalized:
            raise ValueError("path must be non-empty")
        if ".." in Path(normalized).parts:
            raise ValueError("path must not contain '..' segments")
        return normalized

    @model_validator(mode="after")
    def _lines_ordered(self) -> BugLocation:
        if self.end_line < self.start_line:
            raise ValueError("end_line must be >= start_line")
        return self


class DetectionCaseRecord(BaseModel):
    """One replayable detection case mined or added by an operator."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = SCHEMA_VERSION
    case_id: str
    kind: DetectionCaseKind
    repo: str = Field(min_length=3, description="owner/name on GitHub.")
    pr_number: int = Field(ge=1)
    merge_sha: str = Field(min_length=7)
    fix_or_revert_sha: str | None = Field(
        default=None,
        description="Repair or revert commit for bug cases; null for clean cases.",
    )
    locations: list[BugLocation] = Field(default_factory=list)
    human_confirmed: bool = False
    mined_at: str | None = None
    notes: str = ""

    @field_validator("case_id")
    @classmethod
    def _case_id_shape(cls, value: str) -> str:
        if not CASE_ID_RE.fullmatch(value):
            msg = "case_id must match [a-z0-9][a-z0-9._-]{0,127}"
            raise ValueError(msg)
        return value

    @field_validator("merge_sha", "fix_or_revert_sha")
    @classmethod
    def _sha_hex(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().lower()
        if not re.fullmatch(r"[0-9a-f]{7,40}", cleaned):
            raise ValueError("git sha must be 7-40 hex characters")
        return cleaned

    @model_validator(mode="after")
    def _kind_invariants(self) -> DetectionCaseRecord:
        if self.kind == "bug":
            if not self.fix_or_revert_sha:
                raise ValueError("bug cases require fix_or_revert_sha")
            if not self.locations:
                raise ValueError("bug cases require at least one location")
        else:
            if self.fix_or_revert_sha is not None:
                raise ValueError("clean cases must not set fix_or_revert_sha")
            if self.locations:
                raise ValueError("clean cases must not carry bug locations")
        return self


def case_file_for(case_id: str, cases_dir: Path) -> Path:
    return cases_dir / f"{case_id}.yaml"


def load_case_file(path: Path) -> DetectionCaseRecord:
    raw: Any = safe_load_bounded(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        msg = f"case file must be a mapping: {path}"
        raise TypeError(msg)
    return DetectionCaseRecord.model_validate(raw)


def dump_case_file(case: DetectionCaseRecord, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = case.model_dump(mode="json")
    path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")


__all__ = [
    "SCHEMA_VERSION",
    "BugLocation",
    "DetectionCaseKind",
    "DetectionCaseRecord",
    "case_file_for",
    "dump_case_file",
    "load_case_file",
]
