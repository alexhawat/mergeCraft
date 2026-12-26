"""Paired boundary corpus schema, validation and pairing for split-review rollout."""

from __future__ import annotations

import ast
import importlib.util
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final, cast

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from evals.labeled_pr_accuracy.schema import LabeledCase, validate_case_anchors

_SPLIT_REVIEW: Any = None


def _split_review() -> Any:
    global _SPLIT_REVIEW
    if _SPLIT_REVIEW is None:
        path = Path(__file__).resolve().parents[2] / "scripts" / "split_review.py"
        spec = importlib.util.spec_from_file_location("_rollout_split_review", path)
        if spec is None or spec.loader is None:
            raise RolloutValidationError("cannot load scripts/split_review.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        _SPLIT_REVIEW = module
    return _SPLIT_REVIEW


SCHEMA_VERSION: Final[int] = 1
MIN_BOUNDARY_CHANGES: Final[int] = 40
REPETITIONS_PER_CHANGE: Final[int] = 3
REQUIRED_ARMS: Final[tuple[str, ...]] = ("single", "split_no_integration", "full_split")
BOUNDARY_CATEGORIES: Final[tuple[str, ...]] = (
    "stale_caller",
    "removed_authorization",
    "incompatible_migration",
    "renamed_configuration",
)
SEVERE_SEVERITIES: Final[frozenset[str]] = frozenset({"Critical", "Major"})
SEVERE_RECALL_MARGIN: Final[float] = 0.05
BOUNDARY_RECALL_MIN: Final[float] = 0.90
MIN_PROMOTION_DAYS: Final[int] = 14
QUALITY_SOURCE_SYNTHETIC: Final[str] = "synthetic_fixture"
QUALITY_SOURCE_RECORDED: Final[str] = "recorded_live"
QUALITY_KIND: Final[str] = "mergecraft-split-rollout-quality"
RECORD_KIND: Final[str] = "mergecraft-split-rollout-record"
_ROLLOUT_RECORD_NAME: Final[str] = "rollout_record.json"
_SHA: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{40}$")
_IMAGE_DIGEST: Final[re.Pattern[str]] = re.compile(r"^sha256:[0-9a-f]{64}$")
_BINDING_FIELDS: Final[tuple[str, ...]] = (
    "model",
    "harness",
    "harness_version",
    "action_image",
    "coverage_implementation",
)


class RolloutValidationError(ValueError):
    """The paired boundary corpus, observations or record are not usable."""


class EnforcedCut(BaseModel):
    """The split cut a boundary case must cross."""

    model_config = ConfigDict(extra="forbid")

    parts: int = Field(default=2, ge=2, le=20)
    seed_part: int = Field(ge=1)
    neighbor_path: str
    neighbor_part: int = Field(ge=1)

    @field_validator("neighbor_path")
    @classmethod
    def _neighbor_path(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized or ".." in Path(normalized).parts:
            raise ValueError("neighbor_path must be a repository-relative path")
        return normalized


class BoundaryCase(LabeledCase):
    """One synthetic paired boundary change with its seeded metadata."""

    category: str
    seeded_interaction: str
    consumer_line: int = Field(ge=1)
    diagnosis_terms: list[list[str]] = Field(min_length=2)
    enforced_cut: EnforcedCut
    unchanged_reader: str | None = None

    @field_validator("unchanged_reader")
    @classmethod
    def _unchanged_reader_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized or ".." in Path(normalized).parts:
            raise ValueError("unchanged_reader must be a repository-relative path")
        return normalized

    @field_validator("category")
    @classmethod
    def _known_category(cls, value: str) -> str:
        if value not in BOUNDARY_CATEGORIES:
            msg = f"category must be one of {BOUNDARY_CATEGORIES!r}, got {value!r}"
            raise ValueError(msg)
        return value

    @field_validator("seeded_interaction")
    @classmethod
    def _interaction(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("seeded_interaction must be non-empty")
        return value.strip()

    @model_validator(mode="after")
    def _boundary_metadata(self) -> BoundaryCase:
        if self.clean:
            raise ValueError("boundary case must seed a defect, not a clean change")
        if len(self.expected_findings) != 1:
            raise ValueError("each boundary case describes exactly one seeded interaction")
        for group in self.diagnosis_terms:
            if not group or any(
                not re.fullmatch(r"[a-z0-9_]+(?: [a-z0-9_]+){0,2}", term) for term in group
            ):
                raise ValueError("each diagnosis alternative needs one to three lowercase words")
        if any(finding.severity not in SEVERE_SEVERITIES for finding in self.expected_findings):
            raise ValueError("boundary seeded findings must be severe (Critical or Major)")
        return self


class BoundaryCorpus(BaseModel):
    """Versioned synthetic paired boundary corpus."""

    model_config = ConfigDict(extra="forbid")

    version: int
    default_line_slack: int = Field(default=3, ge=0)
    cases: list[BoundaryCase]

    @field_validator("version")
    @classmethod
    def _version(cls, value: int) -> int:
        if value != SCHEMA_VERSION:
            msg = f"unsupported boundary corpus version {value}; expected {SCHEMA_VERSION}"
            raise ValueError(msg)
        return value

    @model_validator(mode="after")
    def _unique_ids(self) -> BoundaryCorpus:
        seen: set[str] = set()
        for case in self.cases:
            if case.id in seen:
                msg = f"duplicate boundary case id {case.id!r}"
                raise ValueError(msg)
            seen.add(case.id)
        return self


def boundary_corpus_path() -> Path:
    return Path(__file__).resolve().parent / "cases" / "rollout_boundary_cases.yaml"


def load_boundary_corpus(path: Path | None = None) -> BoundaryCorpus:
    target = path or boundary_corpus_path()
    raw: Any = yaml.safe_load(target.read_text(encoding="utf-8"))
    return BoundaryCorpus.model_validate(raw)


def _case_part_owners(case: BoundaryCase) -> dict[str, set[int]]:
    try:
        planned = _split_review().plan_parts(case.diff, case.enforced_cut.parts)
    except Exception as err:
        msg = f"{case.id}: cannot cut the diff for validation: {err}"
        raise RolloutValidationError(msg) from err
    owners: dict[str, set[int]] = {}
    for part in planned:
        number = int(part["part"])
        for path, _start, _end in part["rows"]:
            owners.setdefault(str(path), set()).add(number)
    return owners


def _apply_unified_diff(case_id: str, path: str, lines: list[str], base_text: str) -> str:
    base_lines = base_text.splitlines(keepends=True)
    index = 1
    hunks = 0
    cursor = 0
    output: list[str] = []
    while index < len(lines):
        line = lines[index]
        if not line.startswith("@@"):
            index += 1
            continue
        hunk = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line)
        if hunk is None:
            msg = f"{case_id}: malformed hunk header applying {path}"
            raise RolloutValidationError(msg)
        old_start = int(hunk.group(1))
        old_count = int(hunk.group(2) or "1")
        new_start = int(hunk.group(3))
        new_count = int(hunk.group(4) or "1")
        if old_count < 0 or new_count < 0:
            msg = f"{case_id}: negative hunk line count applying {path}"
            raise RolloutValidationError(msg)
        if old_count > 0 and old_start < 1:
            msg = f"{case_id}: hunk old start is out of bounds applying {path}"
            raise RolloutValidationError(msg)
        if new_count > 0 and new_start < 1:
            msg = f"{case_id}: hunk new start is out of bounds applying {path}"
            raise RolloutValidationError(msg)
        old_index = old_start - 1 if old_count > 0 else old_start
        if old_index < cursor:
            msg = f"{case_id}: overlapping or out-of-order hunks applying {path}"
            raise RolloutValidationError(msg)
        if old_index > len(base_lines) or old_index + old_count > len(base_lines):
            msg = f"{case_id}: hunk old range is out of bounds applying {path}"
            raise RolloutValidationError(msg)
        expected_new_index = len(output) + (old_index - cursor)
        if new_start - 1 != expected_new_index and not (
            new_count == 0 and new_start == expected_new_index
        ):
            msg = f"{case_id}: hunk new offset does not match output applying {path}"
            raise RolloutValidationError(msg)
        output.extend(base_lines[cursor:old_index])
        cursor = old_index
        index += 1
        hunk_output: list[str] = []
        old_seen = 0
        new_seen = 0
        while index < len(lines) and not lines[index].startswith("@@"):
            entry = lines[index]
            index += 1
            if entry.startswith("\\"):
                continue
            if entry.startswith(" "):
                if cursor >= len(base_lines) or base_lines[cursor] != entry[1:]:
                    msg = (
                        f"{case_id}: diff does not apply to recorded base file {path} "
                        f"(context mismatch at line {cursor + 1})"
                    )
                    raise RolloutValidationError(msg)
                cursor += 1
                old_seen += 1
                new_seen += 1
                hunk_output.append(entry[1:])
            elif entry.startswith("-"):
                if cursor >= len(base_lines) or base_lines[cursor] != entry[1:]:
                    msg = (
                        f"{case_id}: diff does not apply to recorded base file {path} "
                        f"(removed line mismatch at line {cursor + 1})"
                    )
                    raise RolloutValidationError(msg)
                cursor += 1
                old_seen += 1
            elif entry.startswith("+"):
                new_seen += 1
                hunk_output.append(entry[1:])
            else:
                msg = f"{case_id}: malformed hunk body line applying {path}"
                raise RolloutValidationError(msg)
        if old_seen != old_count or new_seen != new_count:
            msg = (
                f"{case_id}: hunk line counts do not match header applying {path} "
                f"(old {old_seen}/{old_count}, new {new_seen}/{new_count})"
            )
            raise RolloutValidationError(msg)
        output.extend(hunk_output)
        hunks += 1
    if hunks == 0:
        msg = f"{case_id}: diff has no hunks applying {path}"
        raise RolloutValidationError(msg)
    output.extend(base_lines[cursor:])
    return "".join(output)


def boundary_postimages(case: BoundaryCase) -> dict[str, str]:
    """Apply the validated patch to the base files, retaining unchanged readers."""
    files = {item.path: item.content for item in case.files}
    sections = re.split(r"(?m)^diff --git ", case.diff)[1:]
    if not sections:
        msg = f"{case.id}: diff has no changed file sections"
        raise RolloutValidationError(msg)
    changed_paths: set[str] = set()
    for section in sections:
        lines = section.splitlines(keepends=True)
        match = re.search(r" b/(\S+)", lines[0])
        if match is None:
            msg = f"{case.id}: diff header does not name a changed path"
            raise RolloutValidationError(msg)
        path = match.group(1)
        if not path or path.startswith("/") or "\\" in path or ".." in Path(path).parts:
            msg = f"{case.id}: diff path {path!r} is not a safe repository-relative path"
            raise RolloutValidationError(msg)
        changed_paths.add(path)
        if path not in files:
            msg = f"{case.id}: changed path {path!r} has no recorded base file content"
            raise RolloutValidationError(msg)
        patched = _apply_unified_diff(case.id, path, lines, files[path])
        if patched == files[path]:
            msg = f"{case.id}: diff leaves changed path {path!r} unchanged"
            raise RolloutValidationError(msg)
        files[path] = patched
    if case.unchanged_reader is not None and case.unchanged_reader in changed_paths:
        msg = f"{case.id}: unchanged reader {case.unchanged_reader!r} is changed in the diff"
        raise RolloutValidationError(msg)
    return files


def validate_boundary_case(case: BoundaryCase) -> None:
    """Reject a case whose seeded defect does not cross the enforced cut."""
    files = boundary_postimages(case)
    try:
        validate_case_anchors(case)
    except ValueError as err:
        msg = f"{case.id}: {err}"
        raise RolloutValidationError(msg) from err
    owners = _case_part_owners(case)
    cut = case.enforced_cut
    seed_path = case.expected_findings[0].path
    if seed_path == cut.neighbor_path:
        msg = f"{case.id}: seeded defect does not cross the enforced cut (same file)"
        raise RolloutValidationError(msg)
    seed_problems = [
        finding.id
        for finding in case.expected_findings
        if owners.get(finding.path) != {cut.seed_part}
    ]
    if seed_problems:
        msg = (
            f"{case.id}: seeded findings {seed_problems} are not wholly owned by "
            f"part {cut.seed_part} of the enforced cut"
        )
        raise RolloutValidationError(msg)
    if owners.get(cut.neighbor_path) != {cut.neighbor_part}:
        msg = (
            f"{case.id}: neighbor {cut.neighbor_path!r} is not owned by part "
            f"{cut.neighbor_part} of the enforced cut"
        )
        raise RolloutValidationError(msg)
    if cut.seed_part == cut.neighbor_part:
        msg = f"{case.id}: seeded defect stays inside one part of the enforced cut"
        raise RolloutValidationError(msg)
    consumer = case.unchanged_reader or cut.neighbor_path
    if consumer in files and case.consumer_line > len(files[consumer].splitlines()):
        raise RolloutValidationError(f"{case.id}: consumer anchor outside postimage")
    if case.unchanged_reader is not None:
        if case.unchanged_reader not in {item.path for item in case.files}:
            msg = (
                f"{case.id}: unchanged reader {case.unchanged_reader!r} is not "
                "recorded in the case files"
            )
            raise RolloutValidationError(msg)
        if case.unchanged_reader in owners:
            msg = f"{case.id}: unchanged reader {case.unchanged_reader!r} is changed in the diff"
            raise RolloutValidationError(msg)

    for item in case.files:
        if not item.path.endswith(".py"):
            continue
        for stage, source in (("base", item.content), ("postimage", files[item.path])):
            try:
                ast.parse(source, filename=item.path)
            except SyntaxError as exc:
                msg = f"{case.id}: invalid Python {stage} in {item.path} at line {exc.lineno}"
                raise RolloutValidationError(msg) from exc


def validate_boundary_corpus(corpus: BoundaryCorpus) -> None:
    """Validate the corpus size, distinct changes, categories and enforced cuts."""
    cases = corpus.cases
    if len(cases) < MIN_BOUNDARY_CHANGES:
        msg = (
            f"paired boundary corpus needs at least {MIN_BOUNDARY_CHANGES} distinct "
            f"changes, got {len(cases)}"
        )
        raise RolloutValidationError(msg)
    ids = [case.id for case in cases]
    if len(set(ids)) != len(ids):
        raise RolloutValidationError("paired boundary corpus repeats a change id")
    diffs = [case.diff for case in cases]
    if len(set(diffs)) != len(diffs):
        raise RolloutValidationError("paired boundary corpus repeats a change diff")
    normalized = [
        re.sub(
            r"\d+",
            "#",
            "\n".join(
                [
                    case.diff,
                    case.seeded_interaction,
                    *[f"{item.path}\n{item.content}" for item in case.files],
                ]
            ),
        )
        for case in cases
    ]
    if len(set(normalized)) != len(normalized):
        raise RolloutValidationError(
            "paired boundary corpus repeats a renamed clone after digit normalization"
        )
    seed_paths = [case.expected_findings[0].path for case in cases if case.expected_findings]
    if len(set(seed_paths)) != len(seed_paths):
        raise RolloutValidationError("paired boundary corpus repeats a seeded location")
    missing_categories = sorted(set(BOUNDARY_CATEGORIES) - {case.category for case in cases})
    if missing_categories:
        msg = f"paired boundary corpus is missing categories: {missing_categories}"
        raise RolloutValidationError(msg)
    if not any(
        item.category == "incompatible_migration" and item.unchanged_reader is not None
        for item in cases
    ):
        raise RolloutValidationError(
            "paired boundary corpus needs an incompatible migration broken by an unchanged reader"
        )
    for case in cases:
        validate_boundary_case(case)


def plan_pairs(corpus: BoundaryCorpus) -> list[dict[str, Any]]:
    """Return the planned change/repetition pair slots for all three arms."""
    validate_boundary_corpus(corpus)
    pairs: list[dict[str, Any]] = []
    for case in corpus.cases:
        for repetition in range(1, REPETITIONS_PER_CHANGE + 1):
            pairs.append(
                {
                    "pair_id": f"{case.id}:rep{repetition}",
                    "change_id": case.id,
                    "repetition": repetition,
                    "arms": list(REQUIRED_ARMS),
                    "eligibility": "planned",
                }
            )
    return pairs


def _normalize_binding(value: Any, *, where: str) -> dict[str, str]:
    if not isinstance(value, Mapping):
        msg = f"{where} binding must be a mapping"
        raise RolloutValidationError(msg)
    try:
        normalized = cast("dict[str, str]", _split_review().normalize_binding(value))
    except Exception as err:
        msg = f"{where} binding is invalid: {err}"
        raise RolloutValidationError(msg) from err
    if not _IMAGE_DIGEST.fullmatch(normalized["action_image"]):
        msg = f"{where} binding action_image must be a sha256 digest"
        raise RolloutValidationError(msg)
    return normalized


def _require_bool(row: Mapping[str, Any], key: str, where: str) -> bool:
    value = row.get(key)
    if not isinstance(value, bool):
        msg = f"{where}.{key} must be a boolean"
        raise RolloutValidationError(msg)
    return value
