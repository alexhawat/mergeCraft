"""The recorded contract answers: byte identity, version, models, no secrets.

The contract 1 cases are recorded on the base. The contract 2 cases and the
regenerated ``contract.json`` arrive with the reconciliation wave that runs
``make hosted-contract``; until then their tests are marked for that wave.
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from tests.friend.hosted.contract_cases import (
    CASES,
    CONTRACT_2_CASES,
    CONTRACT_DIR,
    record,
)

CREDENTIAL_SHAPES = re.compile(
    r"(?:sk-[A-Za-z0-9]{10,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,}|Bearer\s+[A-Za-z0-9._-]{20,})"
)


def test_recorded_answers_are_byte_identical(hosted_client: Any) -> None:
    files = record(hosted_client)
    assert sorted(files)
    missing = sorted(name for name in files if not (CONTRACT_DIR / name).is_file())
    assert missing == []
    differing = sorted(
        name for name, data in files.items() if (CONTRACT_DIR / name).read_bytes() != data
    )
    assert differing == []


@pytest.mark.xfail(reason="green after W3", strict=True)
@pytest.mark.parametrize("case", CONTRACT_2_CASES, ids=lambda case: case.name)
def test_contract_two_answers_are_byte_identical(hosted_client: Any, case: Any) -> None:
    files = record(hosted_client, (case,))
    missing = sorted(name for name in files if not (CONTRACT_DIR / name).is_file())
    assert missing == []
    differing = sorted(
        name for name, data in files.items() if (CONTRACT_DIR / name).read_bytes() != data
    )
    assert differing == []


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.name)
def test_every_case_has_a_request_and_an_answer_file(case: Any) -> None:
    missing = [
        f"{case.name}.{kind}.json"
        for kind in ("request", "answer")
        if not (CONTRACT_DIR / "compute" / f"{case.name}.{kind}.json").is_file()
    ]
    assert missing == []


@pytest.mark.xfail(reason="green after W3", strict=True)
@pytest.mark.parametrize("case", CONTRACT_2_CASES, ids=lambda case: case.name)
def test_every_contract_two_case_has_a_request_and_an_answer_file(case: Any) -> None:
    missing = [
        f"{case.name}.{kind}.json"
        for kind in ("request", "answer")
        if not (CONTRACT_DIR / "compute" / f"{case.name}.{kind}.json").is_file()
    ]
    assert missing == []


def test_no_recorded_file_holds_a_credential_shaped_value() -> None:
    answers = sorted((CONTRACT_DIR / "compute").glob("*.answer.json"))
    # The scan covers the recorded answers too, so it runs once they exist.
    assert len(answers) >= len(CASES)
    hits = [
        path.name
        for path in sorted(CONTRACT_DIR.rglob("*.json"))
        if CREDENTIAL_SHAPES.search(path.read_text(encoding="utf-8")) is not None
    ]
    assert hits == []


def test_the_contract_directory_holds_only_recorded_files() -> None:
    names = {path.name for path in (CONTRACT_DIR / "compute").glob("*.json")}
    cases = (*CASES, *CONTRACT_2_CASES)
    expected = {f"{case.name}.request.json" for case in cases} | {
        f"{case.name}.answer.json" for case in cases
    }
    unexpected = names - expected
    assert unexpected == set()
