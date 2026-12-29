"""Who may settle a disagreement between the two raters, and how it is written down.

Rater and resolver names are compared without regard to letter case or
surrounding space. ``agreed_by`` is a list of names: both raters when one of
them resolves, the named third person otherwise. Each case freezes a receipt
the way ``adjudication-freeze`` does.

Synthetic fixtures only: ``tests/evals/fixtures/synthetic_campaign/``.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from tests.evals.fixtures.synthetic_campaign import RATER_A, RATER_B, SyntheticCampaign, build

_THIRD = "Third Person"
_A_UPPER = RATER_A.upper()


def _settle(tmp_path: Path, resolved_by: Any, agreed_by: Any) -> SyntheticCampaign:
    """A campaign whose disputed cases are settled as given."""
    campaign = build(tmp_path)
    resolution = json.loads(campaign.resolution_path.read_text(encoding="utf-8"))
    resolution["resolved_by"] = resolved_by
    for entry in resolution["cases"].values():
        if entry["discussion"]:
            entry["agreed_by"] = agreed_by
    campaign.resolution_path.write_text(json.dumps(resolution), encoding="utf-8")
    return campaign


def _freeze(campaign: SyntheticCampaign) -> str:
    """Freeze the receipt, load it as the gate does, and return its label status."""
    from evals.adjudication_pair import freeze_receipt

    from mergecraft.evals.publication import BenchmarkCampaignManifest, load_label_receipt

    output = campaign.root / "receipts" / "frozen.json"
    freeze_receipt(
        manifest_path=campaign.manifest_path,
        cases_path=campaign.case_list_path,
        labels_a=campaign.label_paths[0],
        labels_b=campaign.label_paths[1],
        resolution_path=campaign.resolution_path,
        output_path=output,
        slack=3,
    )
    manifest = BenchmarkCampaignManifest.model_validate_json(campaign.manifest_path.read_bytes())
    pinned = manifest.model_copy(
        update={
            "detection_label_receipt_path": "receipts/frozen.json",
            "detection_label_receipt_sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
        }
    )
    return load_label_receipt(pinned, manifest_root=campaign.root).label_status


def _rename_rater_b(campaign: SyntheticCampaign, name: str) -> None:
    labels = json.loads(campaign.label_paths[1].read_text(encoding="utf-8"))
    labels["rater"] = name
    campaign.label_paths[1].write_text(json.dumps(labels), encoding="utf-8")


@pytest.mark.parametrize(
    ("resolved_by", "agreed_by"),
    [
        (_THIRD, [_THIRD]),
        (_THIRD, [" third person "]),
        (_THIRD, [RATER_A, RATER_B]),
        (_THIRD, [RATER_A, RATER_B, _THIRD]),
        ([_THIRD], [_THIRD]),
    ],
)
def test_a_third_person_settles_independently(
    tmp_path: Path, resolved_by: Any, agreed_by: list[str]
) -> None:
    assert _freeze(_settle(tmp_path, resolved_by, agreed_by)) == "independently_adjudicated"


def test_both_raters_settle_jointly(tmp_path: Path) -> None:
    assert _freeze(_settle(tmp_path, RATER_A, [RATER_B, RATER_A])) == "jointly_adjudicated"


@pytest.mark.parametrize(
    "resolved_by", [_A_UPPER, f" {RATER_A.title()} ", [_A_UPPER], f"{_A_UPPER} and {_THIRD}"]
)
def test_a_rater_in_another_letter_case_settles_jointly(tmp_path: Path, resolved_by: Any) -> None:
    campaign = _settle(tmp_path, resolved_by, [_A_UPPER, RATER_B.title()])
    assert _freeze(campaign) == "jointly_adjudicated"


@pytest.mark.parametrize("resolved_by", [_A_UPPER, RATER_A.title(), RATER_A.replace("a", "\uff41")])
def test_one_rater_alone_is_refused_in_any_letter_case(tmp_path: Path, resolved_by: str) -> None:
    campaign = _settle(tmp_path, resolved_by, [resolved_by])
    with pytest.raises(ValueError, match="both raters"):
        _freeze(campaign)


@pytest.mark.parametrize(
    ("resolved_by", "agreed_by", "message"),
    [
        (RATER_A, f"{RATER_A} decided; {RATER_B} disagreed", "must be a list of names"),
        (RATER_A, f"{RATER_A}, {RATER_B}", "must be a list of names"),
        (RATER_A, {RATER_A: True, RATER_B: True}, "must be a list of names"),
        (RATER_A, [RATER_A, RATER_B, 1], "must be a list of names"),
        (RATER_A, [f"{RATER_A} decided; {RATER_B} disagreed"], "expected only"),
        (RATER_A, [RATER_A, RATER_B, _THIRD], "expected only"),
        (RATER_A, [RATER_A, RATER_B, ""], "expected only"),
        (RATER_A, [RATER_A, RATER_B, _A_UPPER], "more than once"),
        (_THIRD, _THIRD, "must be a list of names"),
        (_THIRD, ["Somebody Else"], "expected only"),
        (_THIRD, [RATER_A], "the resolver or both raters"),
    ],
)
def test_agreed_by_holds_only_the_names_of_those_who_agreed(
    tmp_path: Path, resolved_by: str, agreed_by: Any, message: str
) -> None:
    campaign = _settle(tmp_path, resolved_by, agreed_by)
    with pytest.raises(ValueError, match=message):
        _freeze(campaign)


@pytest.mark.parametrize("resolved_by", [{"name": RATER_A}, [_THIRD, 1], 7])
def test_a_resolver_that_is_not_a_name_is_refused(tmp_path: Path, resolved_by: Any) -> None:
    campaign = _settle(tmp_path, resolved_by, [_THIRD])
    with pytest.raises(ValueError, match="must name who resolved"):
        _freeze(campaign)


def test_label_sets_of_one_rater_in_two_letter_cases_are_not_frozen(tmp_path: Path) -> None:
    campaign = _settle(tmp_path, _THIRD, [_THIRD])
    _rename_rater_b(campaign, _A_UPPER)
    with pytest.raises(ValueError, match="two distinct raters"):
        _freeze(campaign)


def test_label_sets_of_one_rater_in_two_letter_cases_are_not_compared(tmp_path: Path) -> None:
    campaign = build(tmp_path)
    _rename_rater_b(campaign, _A_UPPER)
    output = tmp_path / "template.json"
    command = [sys.executable, "-m", "evals.adjudication_pair", "compare"]
    result = subprocess.run(
        [*command, *map(str, campaign.label_paths), str(output)],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 1
    assert "two distinct raters" in result.stderr
    assert not output.exists()


def test_a_receipt_of_one_rater_in_two_letter_cases_is_refused(tmp_path: Path) -> None:
    from mergecraft.evals.labelling import DetectionLabelReceipt

    payload = json.loads(build(tmp_path).receipt_path.read_text(encoding="utf-8"))
    payload["raters"] = [RATER_A, _A_UPPER]
    payload["label_sets"][_A_UPPER] = payload["label_sets"].pop(RATER_B)
    with pytest.raises(ValueError, match="two distinct raters"):
        DetectionLabelReceipt.model_validate(payload)


@pytest.mark.parametrize(
    "name",
    [
        "n/a",
        "@NA",
        "None",
        "nobody",
        "TBD",
        "TBD!",
        "(T/B/D)",
        "not applicable",
        "Not-Applicable?",
        "unassigned",
        "“UNASSIGNED”",
        "n/a!",
        "t\u200bbd",
        "todo",
        "unknown",
        "anonymous",
        "-",
        "?",
        "x",
        "123",
        "a7",
        "\u200b",
        "@-",
    ],
)
def test_resolver_requires_a_person(tmp_path: Path, name: str) -> None:
    campaign = _settle(tmp_path, name, [name])
    with pytest.raises(ValueError, match="resolved_by"):
        _freeze(campaign)


@pytest.mark.parametrize(
    "alias",
    [
        "@" + RATER_A,
        RATER_A.replace("-", "_"),
        RATER_A.replace("-", ". "),
        RATER_A[:3] + "\u200d" + RATER_A[3:],
    ],
)
def test_rater_alias_cannot_supply_a_second_label_set(tmp_path: Path, alias: str) -> None:
    campaign = _settle(tmp_path, _THIRD, [_THIRD])
    _rename_rater_b(campaign, alias)
    with pytest.raises(ValueError, match="two distinct raters"):
        _freeze(campaign)


@pytest.mark.parametrize("name", ["TBD-Smith", "O’Neil", "@unknown42"])
def test_resolver_can_have_punctuation_or_a_placeholder_prefix(tmp_path: Path, name: str) -> None:
    assert _freeze(_settle(tmp_path, name, [name])) == "independently_adjudicated"


def test_resolver_and_agreement_use_the_same_name_key(tmp_path: Path) -> None:
    assert (
        _freeze(_settle(tmp_path, "@Third.Person", ["third_person"])) == "independently_adjudicated"
    )


def test_all_resolvers_must_be_named_even_with_a_joint_settlement(tmp_path: Path) -> None:
    campaign = _settle(tmp_path, [RATER_A, "tbd"], [RATER_A, RATER_B])
    with pytest.raises(ValueError, match="resolved_by"):
        _freeze(campaign)


@pytest.mark.parametrize("separator", ["-", "_", ".", " "])
def test_distinct_resolver_can_share_a_rater_name_prefix(tmp_path: Path, separator: str) -> None:
    name = f"{RATER_A}{separator}Smith"
    assert _freeze(_settle(tmp_path, name, [name])) == "independently_adjudicated"


@pytest.mark.parametrize("connector", [" and ", " & ", ", ", " + "])
def test_joint_phrase_matches_the_whole_normalized_name(tmp_path: Path, connector: str) -> None:
    names = f"{_THIRD}{connector}@{RATER_A.replace('-', '_')}"
    assert _freeze(_settle(tmp_path, names, [RATER_A, RATER_B])) == "jointly_adjudicated"
