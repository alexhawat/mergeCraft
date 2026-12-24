"""Frozen campaign cases and the manifest that pins them.

Module: mergecraft.evals.campaign
Depends: pydantic

Exports:
    Classes:
        CampaignCaseProvenance — Where a case came from and why it was selected.
        CampaignCase — One patch-bearing campaign case.
        DetectionLabelCasePin — The exact patch/baseline pair a receipt pins.
        BenchmarkCampaignManifest — Frozen inputs and budget for one campaign.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

_SHA256_PATTERN = r"^[0-9a-f]{64}$"
_COMMIT_PATTERN = r"^[0-9a-f]{40}$"
_SAFE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")
_SAFE_REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")

#: Per-case languages a campaign records so the results page can show coverage.
LANGUAGES: frozenset[str] = frozenset(
    {
        "Python",
        "JavaScript",
        "TypeScript",
        "Go",
        "Rust",
        "Ruby",
        "Java",
        "Kotlin",
        "C",
        "C++",
        "Other",
    }
)

# D3's permissive-licence allow-list. Patches and pre-patch context are
# redistributed with the campaign, so a copyleft case is excluded by policy.
ALLOWED_CASE_LICENCES: frozenset[str] = frozenset(
    {"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC", "MPL-2.0"}
)


class CampaignCaseProvenance(BaseModel):
    """Where one campaign case came from and why it was selected.

    The frozen before-running record: a case without a pinned pull request,
    an allowed licence, a sampling slot and (for a defect) the fixing commit is
    not a campaign case.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    source_repo: str
    pull_url: str
    base_sha: str = Field(pattern=_COMMIT_PATTERN)
    head_sha: str = Field(pattern=_COMMIT_PATTERN)
    fix_commit_url: str | None = None
    licence_spdx: str
    licence_url: str
    selected_by: str
    case_class: Literal["clean", "defective"] = Field(alias="class")
    language: str | None = None
    excluded_reason: str | None = None

    @model_validator(mode="after")
    def _complete_provenance(self) -> Self:
        if _SAFE_REPO_RE.fullmatch(self.source_repo) is None:
            raise ValueError("provenance source_repo must be one owner/name pair")
        expected_pull = f"https://github.com/{self.source_repo}/pull/"
        number = self.pull_url.removeprefix(expected_pull)
        if not self.pull_url.startswith(expected_pull) or not number.isdigit():
            raise ValueError(
                "provenance pull_url must be a pinned https://github.com/<owner>/<repo>/pull/<n> URL"
            )
        if self.licence_spdx not in ALLOWED_CASE_LICENCES:
            raise ValueError(
                f"provenance licence {self.licence_spdx!r} is outside the permissive allow-list"
            )
        if not self.licence_url.startswith(f"https://github.com/{self.source_repo}/"):
            raise ValueError("provenance licence_url must live in the source repository")
        if not self.selected_by.startswith("sample:"):
            raise ValueError("provenance selected_by must name a recorded sample slot")
        if self.case_class == "defective" and not self.fix_commit_url:
            raise ValueError("provenance fix_commit_url is required for a defective case")
        if self.case_class == "clean" and self.fix_commit_url:
            raise ValueError("provenance fix_commit_url is only valid for a defective case")
        if self.fix_commit_url is not None and not re.fullmatch(
            rf"https://github\.com/{re.escape(self.source_repo)}/commit/[0-9a-f]{{40}}",
            self.fix_commit_url,
        ):
            raise ValueError(
                "provenance fix_commit_url must pin a full commit in the source repository"
            )
        if self.language is not None and self.language not in LANGUAGES:
            raise ValueError(f"provenance language {self.language!r} is not a known language")
        return self


class CampaignCase(BaseModel):
    """One independently adjudicated patch-bearing case."""

    model_config = ConfigDict(extra="forbid")

    case_id: str
    patch_path: str
    patch_sha256: str = Field(pattern=_SHA256_PATTERN)
    baseline_path: str
    baseline_sha256: str = Field(pattern=_SHA256_PATTERN)
    closed_world: bool
    label_status: Literal["independently_adjudicated"]
    provenance: CampaignCaseProvenance

    @model_validator(mode="after")
    def _paths_are_relative(self) -> Self:
        for value in (self.patch_path, self.baseline_path):
            path = Path(value)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError("campaign artifact paths must be confined relative paths")
        if not self.case_id.strip():
            raise ValueError("case_id must not be empty")
        return self


class BenchmarkCampaignManifest(BaseModel):
    """Frozen operator-owned inputs and budget for one no-retry campaign."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0.0"]
    synthetic: bool = False
    campaign_id: str
    corpus_commit: str = Field(pattern=_COMMIT_PATTERN)
    cases: list[CampaignCase]
    detection_label_receipt_path: str
    detection_label_receipt_sha256: str = Field(pattern=_SHA256_PATTERN)
    # How the campaign is scored (D6): the deterministic location scorer on
    # closed-world, two-rater labels by default, or a calibrated model judge.
    # The judge-calibration receipt is required only for "judge".
    scoring: Literal["location", "judge"] = "location"
    judge_calibration_receipt_path: str | None = None
    judge_calibration_receipt_sha256: str | None = Field(default=None, pattern=_SHA256_PATTERN)
    models: list[str]
    model_pins: dict[str, str]
    per_review_timeout_seconds: int = Field(gt=0)
    per_review_token_limit: int = Field(gt=0)
    per_review_cost_budget_usd: float = Field(gt=0.0, allow_inf_nan=False)
    retry_limit: Literal[0]
    expected_case_count: int = Field(gt=0)
    total_campaign_spend_ceiling_usd: float = Field(gt=0.0, allow_inf_nan=False)

    @model_validator(mode="after")
    def _validate_campaign(self) -> Self:
        if _SAFE_ID_RE.fullmatch(self.campaign_id) is None:
            raise ValueError("campaign_id must be one safe path component")
        if len(self.models) != 2 or len(set(self.models)) != 2:
            raise ValueError("campaign requires exactly two distinct model slugs")
        providers: list[str] = []
        for model in self.models:
            provider, separator, model_id = model.partition("/")
            if not separator or not provider or not model_id:
                raise ValueError("campaign models must be full provider/model slugs")
            providers.append(provider)
        if len(set(providers)) != 2:
            raise ValueError("campaign models must use two distinct providers")
        if set(self.model_pins) != set(self.models) or any(
            not pin.strip() for pin in self.model_pins.values()
        ):
            raise ValueError("model_pins must provide an immutable identity for each model")
        if any(self.model_pins[model] != model for model in self.models):
            raise ValueError(
                "each requested model slug must directly name its declared immutable pin"
            )
        case_ids = [case.case_id for case in self.cases]
        if not case_ids or len(case_ids) != len(set(case_ids)):
            raise ValueError("campaign cases must be non-empty with unique IDs")
        excluded = [case.case_id for case in self.cases if case.provenance.excluded_reason]
        if excluded:
            raise ValueError(
                "an excluded case must not appear in the campaign manifest: " + ", ".join(excluded)
            )
        if self.expected_case_count != len(self.cases):
            raise ValueError("expected_case_count must equal the frozen case count")
        for value in (
            self.detection_label_receipt_path,
            self.judge_calibration_receipt_path,
        ):
            if value is None:
                continue
            path = Path(value)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError("receipt paths must be confined relative paths")
        if self.scoring == "judge" and (
            self.judge_calibration_receipt_path is None
            or self.judge_calibration_receipt_sha256 is None
        ):
            raise ValueError("judge scoring requires a judge calibration receipt")
        if self.scoring == "location" and self.judge_calibration_receipt_path is not None:
            raise ValueError("location scoring must not claim a judge calibration receipt")
        if self.reserved_spend_usd > self.total_campaign_spend_ceiling_usd:
            raise ValueError("conservative campaign reservation exceeds the spend ceiling")
        return self

    @property
    def reserved_spend_usd(self) -> float:
        """Worst-case reservation for exactly two no-retry provider runs."""
        return len(self.models) * self.expected_case_count * self.per_review_cost_budget_usd
