"""Revert-proof receipt parser bounds and validation."""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import ValidationError

from mergecraft.ci.revert_proof import (
    RECEIPT_MAX_BYTES,
    RECEIPT_SCHEMA_ID,
    RevertProofReceiptError,
    build_revert_proof_receipt_json,
    junit_xml_to_receipt_tests,
    parse_revert_proof_receipt,
    pass_under_revert_rate,
)
from tests.ci.support_crap import REPO_ROOT

_FIXTURES = REPO_ROOT / "tests" / "analyzers" / "fixtures" / "revert-proof"
BASE = "a" * 40
HEAD = "b" * 40


def _doc(**overrides: Any) -> dict[str, Any]:
    payload = {
        "schema": RECEIPT_SCHEMA_ID,
        "merge_base_sha": BASE,
        "head_sha": HEAD,
        "tests": [
            {
                "id": "tests/test_x.py::test_one",
                "status": "passed",
                "file": "tests/test_x.py",
            }
        ],
    }
    payload.update(overrides)
    return payload


def test_parse_valid_fixture() -> None:
    raw = (_FIXTURES / "weak-pass.json").read_text(encoding="utf-8")
    receipt = parse_revert_proof_receipt(raw)
    assert receipt.head_sha == "b" * 40
    assert len(receipt.tests) == 3


def test_unknown_schema_version_is_rejected() -> None:
    raw = json.dumps(_doc(schema="mergecraft.revert-proof/2"))
    with pytest.raises(RevertProofReceiptError) as err:
        parse_revert_proof_receipt(raw)
    assert err.value.kind == "invalid"


def test_malformed_json_is_rejected() -> None:
    with pytest.raises(RevertProofReceiptError):
        parse_revert_proof_receipt("{not json")


def test_oversized_receipt_is_rejected() -> None:
    blob = "x" * (RECEIPT_MAX_BYTES + 1)
    with pytest.raises(RevertProofReceiptError) as err:
        parse_revert_proof_receipt(blob)
    assert err.value.kind == "oversized"


def test_extra_top_level_key_is_rejected() -> None:
    raw = json.dumps({**_doc(), "extra": True})
    with pytest.raises(RevertProofReceiptError):
        parse_revert_proof_receipt(raw)


@pytest.mark.parametrize(
    ("passed", "total", "expected"),
    [(0, 0, None), (1, 2, 0.5), (3, 3, 1.0)],
)
def test_pass_under_revert_rate(passed: int, total: int, expected: float | None) -> None:
    assert pass_under_revert_rate(passed, total) == expected


def test_junit_fixture_builds_receipt_rows_matching_parser() -> None:
    xml_text = (_FIXTURES / "pytest-junit.xml").read_text(encoding="utf-8")
    junit_rows = junit_xml_to_receipt_tests(xml_text)
    assert len(junit_rows) == 3
    json_doc = build_revert_proof_receipt_json(
        merge_base_sha=BASE, head_sha=HEAD, junit_xml=xml_text
    )
    receipt = parse_revert_proof_receipt(json_doc)
    assert len(receipt.tests) == 3
    by_id = {row.id: row.status for row in receipt.tests}
    assert by_id["tests/test_mod.py::test_watch"] == "passed"
    assert by_id["tests/test_mod.py::test_fails_under_revert"] == "failed"
    assert by_id["tests/test_other.py::test_unchanged"] == "passed"


def test_malformed_junit_is_rejected() -> None:
    with pytest.raises(RevertProofReceiptError) as err:
        junit_xml_to_receipt_tests("<not-xml")
    assert err.value.kind == "invalid"


def test_hostile_junit_dtd_is_rejected() -> None:
    hostile = (
        '<?xml version="1.0"?>'
        '<!DOCTYPE testsuite [<!ENTITY xxe "x">]>'
        '<testsuite><testcase name="t" file="f.py"/></testsuite>'
    )
    with pytest.raises(RevertProofReceiptError) as err:
        junit_xml_to_receipt_tests(hostile)
    assert err.value.kind == "invalid"


def test_receipt_model_forbids_unknown_test_fields() -> None:
    from mergecraft.ci.revert_proof import RevertProofTest

    with pytest.raises(ValidationError):
        RevertProofTest.model_validate(
            {"id": "x", "status": "passed", "unexpected": True}, strict=True
        )
