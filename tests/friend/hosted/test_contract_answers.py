"""The recorded contract answers: byte identity, version, models, no secrets.

Marked RED for the wave that records the answers (``make hosted-contract`` in
the reconciliation wave).
"""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from tests.friend.hosted.contract_cases import (
    CASES,
    CONTRACT_DIR,
    document_bytes,
    record,
)

pytestmark = pytest.mark.xfail(reason="green after W4", strict=True)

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


def test_every_case_has_a_request_and_an_answer_file() -> None:
    missing = [
        f"{case.name}.{kind}.json"
        for case in CASES
        for kind in ("request", "answer")
        if not (CONTRACT_DIR / "compute" / f"{case.name}.{kind}.json").is_file()
    ]
    assert missing == []


def test_contract_json_equals_the_constant() -> None:
    from mergecraft.friend.hosted import CONTRACT_VERSION

    assert (CONTRACT_DIR / "contract.json").read_bytes() == document_bytes(
        {"contract": CONTRACT_VERSION}
    )


def test_my_ci_copy_was_recorded_under_the_same_contract_number() -> None:
    from mergecraft.friend.hosted import CONTRACT_VERSION

    documents = sorted((CONTRACT_DIR / "my-ci").glob("*.json"))
    assert documents
    bad = [
        path.name
        for path in documents
        if json.loads(path.read_text(encoding="utf-8")).get("contract") != CONTRACT_VERSION
    ]
    assert bad == []
    # No my-ci checkout was available when these were written; the marker is what
    # tells the release notes to replace them with my-ci's own copies.
    provisional = [
        path.name
        for path in documents
        if json.loads(path.read_text(encoding="utf-8")).get("provisional") is not True
    ]
    assert provisional == []


def test_every_my_ci_document_validates_against_the_models() -> None:
    from mergecraft.friend.hosted.models import (
        Effective,
        MyCiPipeline,
        MyCiSettings,
    )

    settings = json.loads((CONTRACT_DIR / "my-ci" / "settings.json").read_text())
    MyCiSettings.model_validate(settings["settings"])

    pipeline = json.loads((CONTRACT_DIR / "my-ci" / "pipeline.json").read_text())
    MyCiPipeline.model_validate(pipeline["pipeline"])

    effective = json.loads((CONTRACT_DIR / "my-ci" / "effective.json").read_text())
    Effective.model_validate(effective["effective"])

    loaded = json.loads((CONTRACT_DIR / "my-ci" / "load.json").read_text())["load"]
    MyCiSettings.model_validate(loaded["settings"])
    MyCiPipeline.model_validate(loaded["pipeline"])
    assert isinstance(loaded["baseText"], str)


def test_no_recorded_file_holds_a_credential_shaped_value() -> None:
    answers = sorted((CONTRACT_DIR / "compute").glob("*.answer.json"))
    # The scan covers the recorded answers too, so it runs once they exist.
    assert len(answers) == len(CASES)
    hits = [
        path.name
        for path in sorted(CONTRACT_DIR.rglob("*.json"))
        if CREDENTIAL_SHAPES.search(path.read_text(encoding="utf-8")) is not None
    ]
    assert hits == []


def test_the_contract_directory_holds_only_recorded_files() -> None:
    names = {path.name for path in (CONTRACT_DIR / "compute").glob("*.json")}
    expected = {f"{case.name}.request.json" for case in CASES} | {
        f"{case.name}.answer.json" for case in CASES
    }
    assert names == expected
