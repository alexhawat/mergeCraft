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
        LabelSeal — One sealed file: its canonical hash and when it was sealed.
        LabelSeals — The seals the campaign records before its first run.
    Functions:
        rater_key — A person's name in the form names are compared in.
        canonical_sha256 — SHA-256 of a JSON document's canonical form.
        compute_label_agreement — Agreement between two label sets.
        seal_labels — Seal a receipt's label sets and resolution.
        verify_seal_content — Refuse a sealed file whose content changed.
        load_label_receipt — Load and validate a publishable two-rater receipt.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from mergecraft.evals.artifacts import resolve_verified

if TYPE_CHECKING:
    from datetime import datetime

    from mergecraft.evals.campaign import BenchmarkCampaignManifest
from mergecraft.evals.scoring import DEFAULT_LINE_SLACK, load_baseline_issues

_SHA256_PATTERN = r"^[0-9a-f]{64}$"
_COMMIT_PATTERN = r"^[0-9a-f]{40}$"
_LOCATION_RE = re.compile(r"(?P<path>[^:\s][^:]*):(?P<line>[0-9]+)\Z")
LabelStatus = Literal["independently_adjudicated", "jointly_adjudicated", "unanimous"]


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


class LabelSeal(BaseModel):
    """One sealed file: its canonical-content hash and when it was sealed."""

    model_config = ConfigDict(extra="forbid")

    path: str
    sha256: str = Field(pattern=_SHA256_PATTERN)
    sealed_at: AwareDatetime


class LabelSeals(BaseModel):
    """The seals a campaign records before its first run.

    ``label_sets`` and ``resolution`` seal the files the label receipt pins.
    ``addendum`` seals at most one later resolution file: it names the sealed
    resolution's hash in ``amends`` and settles only cases where the two sealed
    label sets differ.
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0.0"] = "1.0.0"
    label_sets: dict[str, LabelSeal]
    resolution: LabelSeal
    addendum: LabelSeal | None = None


def canonical_sha256(path: Path) -> str:
    """Return the SHA-256 of a JSON file re-serialised with sorted keys and compact separators."""
    document = json.loads(path.read_text(encoding="utf-8"))
    text = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class LabelAgreement(BaseModel):
    """Agreement between the two independent label sets."""

    model_config = ConfigDict(extra="forbid")

    case_kappa: float = Field(allow_inf_nan=False)
    location_agreement: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    # Observed case-class agreement before discussion. Optional so receipts
    # written before this field existed stay readable.
    raw_agreement: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)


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
    label_status: LabelStatus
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
        if len({rater_key(rater) for rater in self.raters}) != 2 or any(
            not rater_key(rater) for rater in self.raters
        ):
            raise ValueError("label receipt requires two distinct raters")
        if self.label_sets is None or set(self.label_sets) != set(self.raters):
            raise ValueError("label receipt requires one pinned label set per rater")
        if self.agreement is None or self.resolution is None:
            raise ValueError("label receipt requires agreement and a written resolution")
        return self


def rater_key(name: str) -> str:
    """Compare campaign names consistently across receipts and agreements."""
    text = unicodedata.normalize("NFKC", name).casefold()
    visible = "".join(
        char for char in text if char.isspace() or unicodedata.category(char) not in {"Cc", "Cf"}
    )
    return re.sub(r"[\s_.-]+", " ", visible.strip().lstrip("@")).strip()


_PLACEHOLDERS = frozenset(
    {"na", "none", "nobody", "tbd", "todo", "unknown", "anonymous", "notapplicable", "unassigned"}
)


def _mentions_rater(name: str, rater: str) -> bool:
    """Whether ``name`` is ``rater``, or a phrase such as ``a and b`` that names them."""
    target = rater_key(rater)
    key = rater_key(name)
    if key == target:
        return True
    # Compare complete participants. A surname separator is not a list boundary.
    participants = re.split(r"\s+(?:and|with)\s+|[,;&+/]", key)
    return any(rater_key(part) == target for part in participants)


def _resolver_names(resolved_by: Any) -> list[str]:
    """Return the names in ``resolved_by``, one name or a list of names."""
    names = resolved_by if isinstance(resolved_by, list) else [resolved_by]
    if not names or any(not isinstance(name, str) or not name.strip() for name in names):
        raise ValueError("the written resolution must name who resolved the disagreements")
    for name in names:
        key = rater_key(name)
        # Ignore punctuation only for whole-placeholder matches, never for identity.
        compact = "".join(
            char for char in key if char != " " and not unicodedata.category(char).startswith("P")
        )
        if sum(char.isalpha() for char in key) < 2 or compact in _PLACEHOLDERS:
            raise ValueError(
                "resolved_by must name a person with at least two letters, not a placeholder"
            )
    return names


def label_status_for_resolver(
    resolved_by: Any,
    raters: tuple[str, str] | list[str],
    *,
    unanimous: bool = False,
) -> LabelStatus:
    """Return the label status a settlement by ``resolved_by`` earns.

    When the two label sets agree on every case there was no disagreement to
    settle: ``unanimous``. Otherwise, when ``resolved_by`` names one of the two
    raters (or both) in any letter case, the raters settled the disagreement
    themselves: ``jointly_adjudicated``. Any other resolver is a third person:
    ``independently_adjudicated``.

    Raises:
        ValueError: There was a disagreement and ``resolved_by`` names nobody.
    """
    if unanimous:
        return "unanimous"
    jointly = any(
        _mentions_rater(name, rater) for name in _resolver_names(resolved_by) for rater in raters
    )
    return "jointly_adjudicated" if jointly else "independently_adjudicated"


def _check_agreed_by(
    case_id: str, agreed_by: Any, *, resolved_by: Any, raters: tuple[str, str]
) -> None:
    """Refuse an ``agreed_by`` that is not the names of the people who settled the case.

    Both raters must be listed when a rater resolves. A third person who
    resolves is listed alone or with both raters; the two raters may also be
    listed without the resolver.
    """
    rater_resolves = label_status_for_resolver(resolved_by, raters) == "jointly_adjudicated"
    people = list(raters) if rater_resolves else [*raters, *_resolver_names(resolved_by)]
    expected = ", ".join(repr(name) for name in people)
    if not isinstance(agreed_by, list) or any(not isinstance(name, str) for name in agreed_by):
        raise ValueError(
            f"agreed_by for {case_id} must be a list of names, each one of: {expected}"
        )
    allowed = {rater_key(name) for name in people}
    listed: set[str] = set()
    for name in agreed_by:
        key = rater_key(name)
        if key not in allowed:
            raise ValueError(f"agreed_by for {case_id} holds {name!r}; expected only: {expected}")
        if key in listed:
            raise ValueError(f"agreed_by for {case_id} names {name!r} more than once")
        listed.add(key)
    rater_keys = {rater_key(rater) for rater in raters}
    if rater_keys <= listed:
        return
    if rater_resolves:
        raise ValueError(
            f"resolution for {case_id} must record both raters in agreed_by "
            "when a rater resolves it"
        )
    if not allowed - rater_keys <= listed:
        raise ValueError(f"agreed_by for {case_id} must list the resolver or both raters")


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
        raw_agreement=observed,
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


def _receipt_for_sealing(
    manifest: BenchmarkCampaignManifest, manifest_root: Path
) -> DetectionLabelReceipt:
    label_path = resolve_verified(
        manifest_root,
        manifest.detection_label_receipt_path,
        manifest.detection_label_receipt_sha256,
    )
    receipt = DetectionLabelReceipt.model_validate_json(label_path.read_text(encoding="utf-8"))
    if receipt.label_sets is None or receipt.resolution is None:
        raise ValueError("only a two-rater receipt with a written resolution can be sealed")
    return receipt


def seal_labels(
    manifest: BenchmarkCampaignManifest, *, manifest_root: Path, sealed_at: datetime
) -> LabelSeals:
    """Seal the label sets and the resolution the manifest's receipt pins.

    Args:
        manifest: The campaign manifest.
        manifest_root: Directory the manifest's relative paths resolve under.
        sealed_at: The sealing time; the campaign passes the time before its
            first review attempt.

    Returns:
        LabelSeals: One seal per label set and one for the resolution.
    """
    receipt = _receipt_for_sealing(manifest, manifest_root)
    assert receipt.label_sets is not None
    assert receipt.resolution is not None
    label_sets = {
        rater: LabelSeal(
            path=pin.path,
            sha256=canonical_sha256(resolve_verified(manifest_root, pin.path, pin.sha256)),
            sealed_at=sealed_at,
        )
        for rater, pin in receipt.label_sets.items()
    }
    resolution_path = resolve_verified(
        manifest_root, receipt.resolution.path, receipt.resolution.sha256
    )
    return LabelSeals(
        label_sets=label_sets,
        resolution=LabelSeal(
            path=receipt.resolution.path,
            sha256=canonical_sha256(resolution_path),
            sealed_at=sealed_at,
        ),
    )


def _sealed_path(manifest_root: Path, seal: LabelSeal, what: str) -> Path:
    """Resolve a sealed file under ``manifest_root`` and check its canonical hash."""
    path = manifest_root / seal.path
    candidate = Path(seal.path)
    if (
        candidate.is_absolute()
        or ".." in candidate.parts
        or path.is_symlink()
        or not path.is_file()
    ):
        raise ValueError(f"{what} named by its seal is missing")
    try:
        digest = canonical_sha256(path)
    except ValueError as exc:
        raise ValueError(f"{what} named by its seal is not JSON") from exc
    if digest != seal.sha256:
        raise ValueError(f"{what} does not match its seal")
    return path


def verify_seal_content(seals: LabelSeals, *, manifest_root: Path) -> None:
    """Refuse when a sealed label set, resolution or addendum changed since sealing.

    Raises:
        ValueError: A sealed file is missing or its canonical hash drifted.
    """
    for rater, seal in sorted(seals.label_sets.items()):
        _sealed_path(manifest_root, seal, f"label set for {rater}")
    _sealed_path(manifest_root, seals.resolution, "the written resolution")
    if seals.addendum is not None:
        _sealed_path(manifest_root, seals.addendum, "the resolution addendum")


def _sealed_entries(
    receipt: DetectionLabelReceipt,
    resolution: dict[str, Any],
    label_sets: dict[str, LabelSet],
    seals: LabelSeals,
    *,
    manifest_root: Path,
    first_run_at: datetime | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Check the seals against the receipt.

    Returns every sealed resolution entry, and the resolver of each entry the
    addendum settles.
    """
    assert receipt.raters is not None
    assert receipt.label_sets is not None
    assert receipt.resolution is not None
    if set(seals.label_sets) != set(receipt.raters):
        raise ValueError("the label seals do not name the receipt's raters")
    for rater in receipt.raters:
        seal = seals.label_sets[rater]
        if seal.path != receipt.label_sets[rater].path:
            raise ValueError(f"label set for {rater} is not the sealed file")
    if seals.resolution.path != receipt.resolution.path:
        raise ValueError("the written resolution is not the sealed file")
    verify_seal_content(seals, manifest_root=manifest_root)
    if first_run_at is not None:
        for rater, seal in sorted(seals.label_sets.items()):
            if seal.sealed_at >= first_run_at:
                raise ValueError(f"label set for {rater} was not sealed before the first run")
        if seals.resolution.sealed_at >= first_run_at:
            raise ValueError("the written resolution was not sealed before the first run")
    entries = dict(resolution.get("cases") or {})
    if seals.addendum is None:
        return entries, {}
    addendum = json.loads((manifest_root / seals.addendum.path).read_text(encoding="utf-8"))
    if not isinstance(addendum, dict) or addendum.get("amends") != seals.resolution.sha256:
        raise ValueError("the resolution addendum does not name the sealed resolution")
    if seals.addendum.sealed_at < seals.resolution.sealed_at:
        raise ValueError("the resolution addendum was sealed before the resolution it amends")
    late = addendum.get("cases")
    if not isinstance(late, dict) or not late:
        raise ValueError("the resolution addendum resolves no case")
    late_resolver = addendum.get("resolved_by")
    late_status = label_status_for_resolver(late_resolver, receipt.raters)
    if receipt.label_status == "independently_adjudicated" and late_status != receipt.label_status:
        raise ValueError("label receipt label_status does not match the addendum resolver")
    first_login, second_login = receipt.raters
    for case_id, entry in sorted(late.items()):
        if case_id in entries:
            raise ValueError(f"the resolution addendum re-resolves {case_id}")
        first = label_sets[first_login].cases.get(case_id)
        second = label_sets[second_login].cases.get(case_id)
        if first is None or second is None or first == second:
            raise ValueError(
                "the resolution addendum may only settle cases where the two sealed label "
                f"sets differ: {case_id}"
            )
        entries[case_id] = entry
    return entries, dict.fromkeys(late, late_resolver)


def load_label_receipt(
    manifest: BenchmarkCampaignManifest,
    *,
    manifest_root: Path,
    first_run_at: datetime | None = None,
    slack: int = DEFAULT_LINE_SLACK,
    seals: LabelSeals | None = None,
) -> DetectionLabelReceipt:
    """Load and validate the publishable two-rater label receipt.

    Args:
        manifest: The campaign manifest that pins the receipt.
        manifest_root: Directory the manifest's relative paths resolve under.
        first_run_at: Timestamp of the first campaign run, when known; a label
            file written after it is refused.
        slack: Campaign line slack for the location agreement.
        seals: The seals the campaign recorded. When given, each label set and
            the resolution must match its seal, every seal must predate
            ``first_run_at``, and a case the sealed resolution leaves open may
            only be settled by the sealed addendum.

    Returns:
        DetectionLabelReceipt: The validated ``1.1.0`` receipt.

    Raises:
        ValueError: The receipt is ``1.0.0``, the case hashes disagree, a label
            set or the resolution is missing or invalid, a disagreement was not
            settled by both raters or a third person, agreement does not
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
    if receipt.agreement.raw_agreement is not None:
        assert computed.raw_agreement is not None
        if not math.isclose(receipt.agreement.raw_agreement, computed.raw_agreement, abs_tol=1e-9):
            raise ValueError("label agreement does not match the two label sets")

    resolution_path = resolve_verified(
        manifest_root, receipt.resolution.path, receipt.resolution.sha256
    )
    resolution = json.loads(resolution_path.read_text(encoding="utf-8"))
    if not isinstance(resolution, dict):
        raise ValueError("the written resolution must be a JSON object")
    resolved_by = resolution.get("resolved_by")
    all_agreed = all(
        label_sets[receipt.raters[0]].cases[case_id] == label_sets[receipt.raters[1]].cases[case_id]
        for case_id in receipt.case_hashes
    )
    if all_agreed:
        if receipt.label_status != "unanimous":
            raise ValueError(
                "label receipt label_status must be unanimous when the raters agreed on every case"
            )
    else:
        if not str(resolution.get("resolved_at") or "").strip():
            raise ValueError("the written resolution must record when it was resolved")
        expected_status = label_status_for_resolver(resolved_by, receipt.raters)
        if receipt.label_status != expected_status:
            raise ValueError("label receipt label_status does not match the resolution resolver")
    entries = resolution.get("cases")
    if not isinstance(entries, dict):
        raise ValueError("the written resolution must resolve every campaign case")
    late_resolvers: dict[str, Any] = {}
    if seals is not None:
        entries, late_resolvers = _sealed_entries(
            receipt,
            resolution,
            label_sets,
            seals,
            manifest_root=manifest_root,
            first_run_at=first_run_at,
        )
        unsealed = sorted(set(receipt.case_hashes) - set(entries))
        if unsealed:
            raise ValueError(f"resolution for {unsealed[0]} is not under the seal")
    if not set(receipt.case_hashes) <= set(entries):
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
            agreed_by = entry.get("agreed_by")
            if not agreed_by or not str(entry.get("date") or "").strip():
                raise ValueError(f"resolution for {case_id} must record who agreed and when")
            _check_agreed_by(
                case_id,
                agreed_by,
                resolved_by=late_resolvers.get(case_id, resolved_by),
                raters=(first_login, second_login),
            )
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
    "LabelSeal",
    "LabelSeals",
    "LabelSet",
    "LabelSetCase",
    "LabelSetInput",
    "LabelSetPin",
    "LabelStatus",
    "canonical_sha256",
    "compute_label_agreement",
    "label_status_for_resolver",
    "load_label_receipt",
    "rater_key",
    "seal_labels",
    "verify_seal_content",
]
