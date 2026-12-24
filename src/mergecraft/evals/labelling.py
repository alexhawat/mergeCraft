"""Two independent label sets, their agreement, and the frozen receipt.

Module: mergecraft.evals.labelling
Depends: mergecraft.evals.artifacts, mergecraft.evals.campaign, mergecraft.evals.scoring

Exports:
    Classes:
        DetectionLabelCasePin — The exact patch/baseline pair a receipt pins.
        DetectionLabelReceipt — One rater (1.0.0) or two raters (1.1.0).
        LabelAgreement — Case-class κ and location agreement.
        LabelResolutionPin — The written resolution, pinned by content hash.
        LabelSet — One rater's complete, independently written label set.
        LabelSetCase — One rater's label for one case.
        LabelSetPin — One rater's label file, pinned by content hash.
    Functions:
        compute_label_agreement — Agreement between two label sets.
        load_label_receipt — Load and validate a publishable two-rater receipt.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from mergecraft.evals.artifacts import resolve_verified

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    from mergecraft.evals.campaign import BenchmarkCampaignManifest
from mergecraft.evals.scoring import DEFAULT_LINE_SLACK, load_baseline_issues

_SHA256_PATTERN = r"^[0-9a-f]{64}$"
_COMMIT_PATTERN = r"^[0-9a-f]{40}$"
_LOCATION_RE = re.compile(r"(?P<path>[^:\s][^:]*):(?P<line>[0-9]+)\Z")


class DetectionLabelCasePin(BaseModel):
    """Human-reviewed interpretation of one exact patch/baseline pair."""

    model_config = ConfigDict(extra="forbid")

    patch_sha256: str = Field(pattern=_SHA256_PATTERN)
    baseline_sha256: str = Field(pattern=_SHA256_PATTERN)
    closed_world: bool


class LabelSetPin(BaseModel):
    """One rater's independent label file, pinned by content hash."""

    model_config = ConfigDict(extra="forbid")

    path: str
    sha256: str = Field(pattern=_SHA256_PATTERN)


class LabelResolutionPin(BaseModel):
    """The written resolution of every disagreement, pinned by content hash."""

    model_config = ConfigDict(extra="forbid")

    path: str
    sha256: str = Field(pattern=_SHA256_PATTERN)


class LabelAgreement(BaseModel):
    """Agreement between the two independent label sets."""

    model_config = ConfigDict(extra="forbid")

    case_kappa: float = Field(allow_inf_nan=False)
    location_agreement: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)


class LabelSetCase(BaseModel):
    """One rater's label for one case: its class and the lines it implicates."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    case_class: Literal["clean", "defective"] = Field(alias="class")
    locations: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _locations_are_paths(self) -> Self:
        for location in self.locations:
            if _LOCATION_RE.fullmatch(location) is None:
                raise ValueError(f"label location {location!r} is not path:line")
        return self


class LabelSet(BaseModel):
    """One rater's complete, independently written label set."""

    model_config = ConfigDict(extra="forbid")

    synthetic: bool = False
    rater: str
    labeled_at: AwareDatetime
    cases: dict[str, LabelSetCase]

    @model_validator(mode="after")
    def _complete_label_set(self) -> Self:
        if not self.rater.strip() or not self.cases:
            raise ValueError("a label set needs a rater and at least one case")
        return self


class DetectionLabelReceipt(BaseModel):
    """Independent decision that the exact campaign case hashes are eligible.

    Schema ``1.0.0`` records one adjudicator and stays readable. Schema
    ``1.1.0`` records two independent raters, pins each rater's label file and
    the written resolution, and carries the agreement computed from them;
    publication refuses ``1.0.0``.
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0.0", "1.1.0"]
    synthetic: bool = False
    corpus_commit: str = Field(pattern=_COMMIT_PATTERN)
    case_hashes: dict[str, DetectionLabelCasePin]
    label_status: Literal["independently_adjudicated"]
    adjudicated_at: AwareDatetime | None = None
    # 1.0.0 only.
    adjudicator_login: str | None = None
    # 1.1.0 only.
    raters: list[str] | None = None
    label_sets: dict[str, LabelSetPin] | None = None
    agreement: LabelAgreement | None = None
    resolution: LabelResolutionPin | None = None

    @model_validator(mode="after")
    def _complete_receipt(self) -> Self:
        if not self.case_hashes or self.adjudicated_at is None:
            raise ValueError("label receipt requires cases and an adjudication time")
        if self.schema_version == "1.0.0":
            if not (self.adjudicator_login or "").strip():
                raise ValueError("label receipt requires an adjudicator identity")
            return self
        if self.raters is None or len(self.raters) != 2:
            raise ValueError("label receipt 1.1.0 requires exactly two raters")
        if len(set(self.raters)) != 2 or any(not rater.strip() for rater in self.raters):
            raise ValueError("label receipt requires two distinct raters")
        if self.label_sets is None or set(self.label_sets) != set(self.raters):
            raise ValueError("label receipt requires one pinned label set per rater")
        if self.agreement is None or self.resolution is None:
            raise ValueError("label receipt requires agreement and a written resolution")
        return self


def _as_label_set(document: LabelSet | Mapping[str, Any]) -> LabelSet:
    return document if isinstance(document, LabelSet) else LabelSet.model_validate(document)


LabelSetInput = LabelSet | Mapping[str, Any]


def compute_label_agreement(
    raters: Mapping[str, LabelSetInput] | tuple[LabelSetInput, LabelSetInput],
    *,
    slack: int,
) -> LabelAgreement:
    """Compute Cohen's κ on case class and the location agreement between two raters.

    Args:
        raters: Either a mapping of rater login → label-set document, or the
            two label sets (a ``LabelSet`` or its decoded document).
        slack: Campaign line slack for a location match.

    Returns:
        LabelAgreement: Case-class κ and the location agreement.

    Raises:
        ValueError: Not exactly two label sets, mismatched case sets, or a
            malformed ``path:line`` location.
    """
    if isinstance(raters, Mapping):
        if len(raters) != 2:
            raise ValueError("agreement needs exactly two label sets")
        first, second = (_as_label_set(document) for document in raters.values())
    else:
        if len(raters) != 2:
            raise ValueError("agreement needs exactly two label sets")
        first, second = (_as_label_set(document) for document in raters)
    if set(first.cases) != set(second.cases):
        raise ValueError("label sets must cover the same case ids")
    case_ids = sorted(first.cases)
    if not case_ids:
        raise ValueError("label sets must not be empty")

    first_classes = {case_id: first.cases[case_id].case_class for case_id in case_ids}
    second_classes = {case_id: second.cases[case_id].case_class for case_id in case_ids}
    observed = sum(
        1 for case_id in case_ids if first_classes[case_id] == second_classes[case_id]
    ) / len(case_ids)
    chance = sum(
        (sum(1 for label in first_classes.values() if label == name) / len(case_ids))
        * (sum(1 for label in second_classes.values() if label == name) / len(case_ids))
        for name in ("clean", "defective")
    )
    kappa = 1.0 if chance == 1.0 else (observed - chance) / (1 - chance)

    def parsed(label_set: LabelSet, case_id: str) -> list[tuple[str, int]]:
        return [
            (match.group("path"), int(match.group("line")))
            for location in label_set.cases[case_id].locations
            if (match := _LOCATION_RE.fullmatch(location)) is not None
        ]

    matched = 0
    total = 0
    for case_id in case_ids:
        own = parsed(first, case_id)
        theirs = parsed(second, case_id)
        total += len(own) + len(theirs)
        matched += sum(
            1
            for path, line in own
            if any(
                other_path == path and abs(other_line - line) <= slack
                for other_path, other_line in theirs
            )
        )
        matched += sum(
            1
            for path, line in theirs
            if any(
                other_path == path and abs(other_line - line) <= slack
                for other_path, other_line in own
            )
        )
    return LabelAgreement(
        case_kappa=kappa,
        location_agreement=1.0 if total == 0 else matched / total,
    )


def _validate_label_receipt(
    manifest: BenchmarkCampaignManifest,
    receipt: DetectionLabelReceipt,
) -> None:
    if receipt.corpus_commit != manifest.corpus_commit:
        raise ValueError("detection-label receipt corpus commit mismatch")
    expected = {
        case.case_id: DetectionLabelCasePin(
            patch_sha256=case.patch_sha256,
            baseline_sha256=case.baseline_sha256,
            closed_world=case.closed_world,
        )
        for case in manifest.cases
    }
    if receipt.case_hashes != expected:
        raise ValueError("detection-label receipt case hashes do not match the manifest")


def load_label_receipt(
    manifest: BenchmarkCampaignManifest,
    *,
    manifest_root: Path,
    first_run_at: datetime | None = None,
    slack: int = DEFAULT_LINE_SLACK,
) -> DetectionLabelReceipt:
    """Load and validate the publishable two-rater label receipt.

    Args:
        manifest: The campaign manifest that pins the receipt.
        manifest_root: Directory the manifest's relative paths resolve under.
        first_run_at: Timestamp of the first campaign run, when known; a label
            file written after it is refused.
        slack: Campaign line slack for the location agreement.

    Returns:
        DetectionLabelReceipt: The validated ``1.1.0`` receipt.

    Raises:
        ValueError: The receipt is ``1.0.0``, the case hashes disagree, a label
            set or the resolution is missing or invalid, agreement does not
            recompute, or a label file post-dates the first run.
    """
    label_path = resolve_verified(
        manifest_root,
        manifest.detection_label_receipt_path,
        manifest.detection_label_receipt_sha256,
    )
    receipt = DetectionLabelReceipt.model_validate_json(label_path.read_text(encoding="utf-8"))
    if receipt.schema_version == "1.0.0":
        raise ValueError(
            "detection-label receipt schema 1.0.0 is not publishable; re-adjudicate with two raters"
        )
    _validate_label_receipt(manifest, receipt)
    assert receipt.raters is not None
    assert receipt.label_sets is not None
    assert receipt.agreement is not None
    assert receipt.resolution is not None

    label_sets: dict[str, LabelSet] = {}
    for rater in receipt.raters:
        pin = receipt.label_sets[rater]
        path = resolve_verified(manifest_root, pin.path, pin.sha256)
        label_set = LabelSet.model_validate_json(path.read_text(encoding="utf-8"))
        if label_set.rater != rater:
            raise ValueError(f"label set for {rater} names rater {label_set.rater!r}")
        if set(label_set.cases) != set(receipt.case_hashes):
            raise ValueError(f"label set for {rater} does not cover the campaign cases")
        if first_run_at is not None and label_set.labeled_at > first_run_at:
            raise ValueError(f"label set for {rater} was written after the first run")
        label_sets[rater] = label_set

    computed = compute_label_agreement(
        (label_sets[receipt.raters[0]], label_sets[receipt.raters[1]]), slack=slack
    )
    if not math.isclose(receipt.agreement.case_kappa, computed.case_kappa, abs_tol=1e-9):
        raise ValueError("label agreement does not match the two label sets")
    if not math.isclose(
        receipt.agreement.location_agreement, computed.location_agreement, abs_tol=1e-9
    ):
        raise ValueError("label agreement does not match the two label sets")

    resolution_path = resolve_verified(
        manifest_root, receipt.resolution.path, receipt.resolution.sha256
    )
    resolution = json.loads(resolution_path.read_text(encoding="utf-8"))
    if not isinstance(resolution, dict):
        raise ValueError("the written resolution must be a JSON object")
    if not str(resolution.get("resolved_by") or "").strip():
        raise ValueError("the written resolution must name who resolved the disagreements")
    if not str(resolution.get("resolved_at") or "").strip():
        raise ValueError("the written resolution must record when it was resolved")
    entries = resolution.get("cases")
    if not isinstance(entries, dict) or not set(receipt.case_hashes) <= set(entries):
        raise ValueError("the written resolution must resolve every campaign case")
    for extra_id in set(entries) - set(receipt.case_hashes):
        if not entries[extra_id].get("excluded"):
            raise ValueError(f"resolution names an unknown or excluded case: {extra_id}")

    baselines = {
        case.case_id: resolve_verified(manifest_root, case.baseline_path, case.baseline_sha256)
        for case in manifest.cases
    }
    first_login, second_login = receipt.raters
    for case_id in sorted(receipt.case_hashes):
        entry = entries[case_id]
        first_label = label_sets[first_login].cases[case_id]
        second_label = label_sets[second_login].cases[case_id]
        agrees = first_label == second_label
        final = entry.get("final")
        if final is None:
            raise ValueError(f"resolution for {case_id} has no final label")
        if not isinstance(final, dict):
            raise ValueError(f"resolution for {case_id} has a malformed final label")
        final_class = final.get("class")
        raw_locations = final.get("locations", [])
        if final_class not in ("clean", "defective") or not isinstance(raw_locations, list):
            raise ValueError(f"resolution for {case_id} has a malformed final label")
        if not agrees:
            if not str(entry.get("discussion") or "").strip():
                raise ValueError(f"resolution is missing a disagreement for {case_id}")
            if not entry.get("agreed_by") or not str(entry.get("date") or "").strip():
                raise ValueError(f"resolution for {case_id} must record who agreed and when")
        issues = load_baseline_issues(json.loads(baselines[case_id].read_text(encoding="utf-8")))
        expected_locations = sorted(f"{issue.path}:{issue.start_line}" for issue in issues)
        final_locations = sorted(str(location) for location in raw_locations)
        expected_class = "defective" if issues else "clean"
        if final_locations != expected_locations or final_class != expected_class:
            raise ValueError(f"resolution for {case_id} does not match the frozen baseline")
        resolved = (final_class, final_locations)
        first_resolved = (
            first_label.case_class,
            sorted(first_label.locations),
        )
        second_resolved = (
            second_label.case_class,
            sorted(second_label.locations),
        )
        if resolved not in (first_resolved, second_resolved):
            raise ValueError(f"resolution for {case_id} does not match either rater's label")
        if agrees and resolved != first_resolved:
            raise ValueError(f"resolution for {case_id} does not match the agreed labels")
    return receipt


__all__ = [
    "DetectionLabelCasePin",
    "DetectionLabelReceipt",
    "LabelAgreement",
    "LabelResolutionPin",
    "LabelSet",
    "LabelSetCase",
    "LabelSetInput",
    "LabelSetPin",
    "compute_label_agreement",
    "load_label_receipt",
]
