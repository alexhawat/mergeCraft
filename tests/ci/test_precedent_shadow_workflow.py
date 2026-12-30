"""The review job uploads the shadow precedent artifact and nothing depends on it."""

from __future__ import annotations

from typing import Any

import pytest
import yaml

from tests.ci.workflow_support import (
    assert_third_party_uses_sha_pinned,
    job,
    load_workflow,
    read_text,
)

_REVIEW = "mergecraft.yml"
_DOGFOOD = "docs/artifacts/dogfood-mergecraft.yml"
_UPLOAD = "Upload the shadow precedent record"
_STATUS = "MERGECRAFT_HISTORY_STATUS"
_ACTION = "alexhawat/mergeCraft@"
# Scopes the review job already had; the upload needs none.
_REVIEW_PERMISSIONS = {
    "contents": "read",
    "actions": "read",
    "pull-requests": "write",
    "issues": "write",
    "checks": "write",
    "id-token": "write",
}


def _document(source: str) -> dict[str, Any]:
    if source == _REVIEW:
        return load_workflow(_REVIEW)
    loaded = yaml.safe_load(read_text(source))
    assert isinstance(loaded, dict)
    return loaded


def _steps(source: str) -> list[dict[str, Any]]:
    steps = job(_document(source), "review").get("steps") or []
    assert steps
    return steps


def _upload(source: str = _REVIEW) -> dict[str, Any]:
    found = [step for step in _steps(source) if step.get("name") == _UPLOAD]
    assert len(found) == 1, f"expected one step named {_UPLOAD!r} in {source}, found {len(found)}"
    return found[0]


def test_upload_step_is_head_bound_and_non_fatal() -> None:
    step = _upload()
    assert step["continue-on-error"] is True
    assert str(step["uses"]).split("@")[0] == "actions/upload-artifact"
    assert step["with"] == {
        "name": "mergecraft-precedent-shadow-${{ github.event.pull_request.head.sha }}",
        "path": "${{ runner.temp }}/mergecraft/precedent-shadow.json",
        "if-no-files-found": "ignore",
        "overwrite": True,
        "retention-days": 14,
    }
    assert_third_party_uses_sha_pinned(_REVIEW)


def test_upload_only_under_same_repo_condition() -> None:
    assert " ".join(str(_upload()["if"]).split()) == (
        "always() && github.event_name == 'pull_request_target' && env.IS_SAME_REPO == 'true'"
    )


def test_upload_follows_the_review_that_writes_the_file() -> None:
    steps = _steps(_REVIEW)
    reviews = [i for i, step in enumerate(steps) if str(step.get("uses", "")).startswith(_ACTION)]
    assert len(reviews) == 1
    assert steps.index(_upload()) > reviews[0]


def test_no_step_depends_on_the_record() -> None:
    step = _upload()
    assert "id" not in step
    text = read_text(f".github/workflows/{_REVIEW}")
    assert text.count("precedent-shadow.json") == 1


def test_no_new_permission() -> None:
    _upload()
    assert job(load_workflow(_REVIEW), "review")["permissions"] == _REVIEW_PERMISSIONS


@pytest.mark.parametrize("source", [_REVIEW, _DOGFOOD])
def test_review_step_is_told_the_result_of_the_check(source: str) -> None:
    reviews = [step for step in _steps(source) if str(step.get("uses", "")).startswith(_ACTION)]
    assert [step["env"].get(_STATUS) for step in reviews] == ["${{ steps.history.outputs.status }}"]


def test_dogfood_copy_matches() -> None:
    assert _upload(_DOGFOOD) == _upload()
