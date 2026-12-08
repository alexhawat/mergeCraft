"""Validate the campaign case list before any review runs.

The list records every sampled candidate, including the ones that were
excluded and why. Validation proves the campaign can be published from it: each
case carries provenance and an allowed licence, each defect names its fixing
commit, no pull request or excluded case is reused, and no single repository
supplies more than a quarter of a class.

Module: evals.campaign_cases
Depends: mergecraft.evals.publication, pydantic

Exports:
    Classes:
        CampaignCaseList — One frozen case-selection document.
        CaseListEntry — One candidate and its provenance.
        CaseListReport — Included counts by class and excluded count.
    Functions:
        validate_case_list — Refuse an unpublishable list with a named reason.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from mergecraft.evals import publication  # noqa: TC001 — pydantic reads the annotation at runtime

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

# D2's comparative claim needs at least this many distinct cases of each class;
# the release gate reports a smaller campaign as below the bar, and a list may
# still describe one. The bar itself has one owner: the release check.

_MAX_REPOSITORY_SHARE = 0.25


class CaseListEntry(BaseModel):
    """One candidate case and its frozen provenance."""

    model_config = ConfigDict(extra="forbid")

    case_id: str
    provenance: publication.CampaignCaseProvenance

    @model_validator(mode="after")
    def _shape(self) -> CaseListEntry:
        if not self.case_id.strip():
            raise ValueError("case list entry needs a case_id")
        return self


class CampaignCaseList(BaseModel):
    """The operator's frozen case selection, included and excluded."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0.0"]
    synthetic: bool = False
    campaign_id: str
    cases: list[CaseListEntry] = Field(min_length=1)


class CaseListReport(BaseModel):
    """The validated list's included case counts and exclusion count."""

    model_config = ConfigDict(extra="forbid")

    clean: int
    defective: int
    excluded: int


def validate_case_list(
    document: Mapping[str, Any] | CampaignCaseList,
    *,
    manifest_case_ids: Collection[str] | None = None,
) -> CaseListReport:
    """Validate one case list, optionally against the manifest's case set.

    Args:
        document: The decoded case-list document, or a parsed one.
        manifest_case_ids: Case ids frozen in the campaign manifest, when known.

    Returns:
        CaseListReport: Included counts by class and the excluded count.

    Raises:
        ValueError: The list is unpublishable; the message names the rule.
    """

    parsed = (
        document
        if isinstance(document, CampaignCaseList)
        else CampaignCaseList.model_validate(document)
    )
    if parsed.synthetic:
        foreign = [
            entry.case_id for entry in parsed.cases if not entry.case_id.startswith("synthetic-")
        ]
        if foreign:
            raise ValueError(
                "a synthetic case list requires synthetic- case ids; found: " + ", ".join(foreign)
            )
    ids = [entry.case_id for entry in parsed.cases]
    duplicates = sorted(case_id for case_id, count in Counter(ids).items() if count > 1)
    if duplicates:
        raise ValueError("duplicate case id: " + ", ".join(duplicates))

    included = [entry for entry in parsed.cases if entry.provenance.excluded_reason is None]
    excluded = [entry for entry in parsed.cases if entry.provenance.excluded_reason is not None]
    for entry in excluded:
        if not (entry.provenance.excluded_reason or "").strip():
            raise ValueError(f"excluded case {entry.case_id} needs a written reason")

    pulled: Counter[str] = Counter(entry.provenance.pull_url for entry in included)
    duplicate_pulls = sorted(url for url, count in pulled.items() if count > 1)
    if duplicate_pulls:
        raise ValueError("duplicate pull request in the case list: " + ", ".join(duplicate_pulls))

    counts: Counter[str] = Counter(entry.provenance.case_class for entry in included)
    if not counts["clean"] or not counts["defective"]:
        raise ValueError("a campaign needs both clean and defect-bearing cases")
    for case_class, class_count in counts.items():
        repos: Counter[str] = Counter(
            entry.provenance.source_repo
            for entry in included
            if entry.provenance.case_class == case_class
        )
        over = [
            repo for repo, count in repos.items() if count > _MAX_REPOSITORY_SHARE * class_count
        ]
        if over:
            raise ValueError(
                f"repository supplies more than a quarter of the {case_class} class: "
                + ", ".join(sorted(over))
            )

    if manifest_case_ids is not None:
        manifest = set(manifest_case_ids)
        excluded_ids = {entry.case_id for entry in excluded}
        present = sorted(excluded_ids & manifest)
        if present:
            raise ValueError("excluded case present in the manifest: " + ", ".join(present))
        included_ids = {entry.case_id for entry in included}
        if manifest != included_ids:
            raise ValueError(
                "manifest case set does not match the included cases: "
                f"missing {sorted(included_ids - manifest)}, "
                f"unlisted {sorted(manifest - included_ids)}"
            )

    return CaseListReport(
        clean=counts["clean"], defective=counts["defective"], excluded=len(excluded)
    )


def _manifest_ids(path: Path) -> set[str]:
    """Case ids frozen in a campaign manifest."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    return {str(case["case_id"]) for case in payload["cases"]}


def _main(argv: list[str] | None = None) -> int:
    """Expose the validator as ``python -m evals.campaign_cases``."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("command", choices=["validate"])
    parser.add_argument("cases", type=Path)
    parser.add_argument("--manifest", type=Path, default=None)
    args = parser.parse_args(argv)
    try:
        report = validate_case_list(
            json.loads(args.cases.read_text(encoding="utf-8")),
            manifest_case_ids=_manifest_ids(args.manifest) if args.manifest else None,
        )
    except (OSError, ValueError, KeyError) as exc:
        sys.stderr.write(f"case list refused: {exc}\n")
        return 1
    sys.stdout.write(json.dumps(report.model_dump(mode="json"), sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
