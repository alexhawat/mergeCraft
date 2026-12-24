"""Case provenance, licence and exclusion rules for the campaign case list.

The list is the operator's selection record: every included case names its
pull request, commits, licence and sampling slot, and every excluded candidate
keeps a written reason. Validation runs before any review so the cases cannot
be chosen after the results are seen.

Synthetic fixtures only: ``tests/evals/fixtures/synthetic_campaign/``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from tests.evals.fixtures.synthetic_campaign import build


def _document(tmp_path: Path) -> dict[str, Any]:
    from mergecraft.evals.campaign import BenchmarkCampaignManifest

    campaign = build(tmp_path)
    manifest = BenchmarkCampaignManifest.model_validate_json(campaign.manifest_path.read_bytes())
    document = json.loads(campaign.case_list_path.read_text(encoding="utf-8"))
    assert _included_ids(document) == {case.case_id for case in manifest.cases}
    return document


def _entry(document: dict[str, Any], case_id: str) -> dict[str, Any]:
    return next(row for row in document["cases"] if row["case_id"] == case_id)


def _included_ids(document: dict[str, Any]) -> set[str]:
    return {
        row["case_id"]
        for row in document["cases"]
        if row["provenance"].get("excluded_reason") is None
    }


def test_a_valid_case_list_passes_with_counts_by_class(tmp_path: Path) -> None:
    from evals.campaign_cases import validate_case_list

    document = _document(tmp_path)
    report = validate_case_list(document, manifest_case_ids=_included_ids(document))
    assert (report.clean, report.defective, report.excluded) == (4, 4, 1)


def test_a_defective_case_without_a_fix_commit_is_refused(tmp_path: Path) -> None:
    from evals.campaign_cases import validate_case_list

    document = _document(tmp_path)
    _entry(document, "synthetic-case-001")["provenance"]["fix_commit_url"] = None
    with pytest.raises(ValueError, match="fix_commit_url"):
        validate_case_list(document)


def test_a_copyleft_licence_is_refused(tmp_path: Path) -> None:
    from evals.campaign_cases import validate_case_list

    document = _document(tmp_path)
    _entry(document, "synthetic-case-005")["provenance"]["licence_spdx"] = "GPL-3.0-only"
    with pytest.raises(ValueError, match="licence"):
        validate_case_list(document)


def test_an_unpinned_pull_url_is_refused(tmp_path: Path) -> None:
    from evals.campaign_cases import validate_case_list

    document = _document(tmp_path)
    _entry(document, "synthetic-case-006")["provenance"]["pull_url"] = (
        "https://github.com/voorbeeld-zeta/pull/1/files"
    )
    with pytest.raises(ValueError, match="pull_url"):
        validate_case_list(document)


def test_a_duplicate_pull_request_is_refused(tmp_path: Path) -> None:
    from evals.campaign_cases import validate_case_list

    document = _document(tmp_path)
    donor = _entry(document, "synthetic-case-006")["provenance"]
    duplicate = _entry(document, "synthetic-case-005")["provenance"]
    duplicate["source_repo"] = donor["source_repo"]
    duplicate["pull_url"] = donor["pull_url"]
    duplicate["licence_url"] = donor["licence_url"]
    with pytest.raises(ValueError, match="duplicate"):
        validate_case_list(document)


def test_an_excluded_case_present_in_the_manifest_is_refused(tmp_path: Path) -> None:
    from evals.campaign_cases import validate_case_list

    document = _document(tmp_path)
    with pytest.raises(ValueError, match="excluded"):
        validate_case_list(
            document,
            manifest_case_ids=_included_ids(document) | {"synthetic-case-900"},
        )


def test_a_non_synthetic_id_in_a_synthetic_list_is_refused(tmp_path: Path) -> None:
    from evals.campaign_cases import validate_case_list

    document = _document(tmp_path)
    _entry(document, "synthetic-case-007")["case_id"] = "case-007"
    with pytest.raises(ValueError, match="synthetic"):
        validate_case_list(document)


def test_one_repository_may_not_supply_more_than_a_quarter_of_a_class(
    tmp_path: Path,
) -> None:
    from evals.campaign_cases import validate_case_list

    document = _document(tmp_path)
    first = _entry(document, "synthetic-case-001")["provenance"]
    second = _entry(document, "synthetic-case-002")["provenance"]
    second["source_repo"] = first["source_repo"]
    second["pull_url"] = first["pull_url"].replace("/pull/1", "/pull/2")
    second["licence_url"] = first["licence_url"]
    second["fix_commit_url"] = first["fix_commit_url"].replace(
        first["head_sha"], second["head_sha"]
    )
    with pytest.raises(ValueError, match="repository"):
        validate_case_list(document)


def test_a_branch_name_as_the_fix_commit_is_refused(tmp_path: Path) -> None:
    from evals.campaign_cases import validate_case_list

    document = _document(tmp_path)
    _entry(document, "synthetic-case-001")["provenance"]["fix_commit_url"] = (
        "https://github.com/example-org/example-001/commit/main"
    )
    with pytest.raises(ValueError, match="fix_commit_url"):
        validate_case_list(document)


def test_an_omitted_excluded_reason_is_treated_as_included(tmp_path: Path) -> None:
    from evals.adjudication_pair import blank_sheet
    from evals.campaign_cases import validate_case_list

    campaign = build(tmp_path)
    document = json.loads(campaign.case_list_path.read_text(encoding="utf-8"))
    for entry in document["cases"]:
        entry["provenance"].pop("excluded_reason", None)
    report = validate_case_list(document, manifest_case_ids=_included_ids(document))
    assert (report.clean, report.defective, report.excluded) == (5, 4, 0)
    sheet = blank_sheet(campaign.case_list_path, "rater-a")
    assert "rater-a" in sheet


def test_a_manifest_case_cannot_be_excluded(tmp_path: Path) -> None:
    from pydantic import ValidationError

    from mergecraft.evals.campaign import BenchmarkCampaignManifest

    campaign = build(tmp_path)
    manifest = json.loads(campaign.manifest_path.read_text(encoding="utf-8"))
    manifest["cases"][0]["provenance"]["excluded_reason"] = "copyleft licence found on review"
    with pytest.raises(ValidationError, match="excluded case"):
        BenchmarkCampaignManifest.model_validate(manifest)
