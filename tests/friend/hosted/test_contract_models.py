"""The contract models: unknown keys refused and every bound of spec §3.2.

Marked RED for the wave that adds ``friend/hosted/models.py``.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import BaseModel, RootModel, ValidationError

from tests.friend.hosted.contract_cases import (
    BASE_REVISION,
    CONTRACT_DIR,
    EFFECTIVE_TWO_REVIEWERS,
    SETTINGS,
)

SLOT = {"label": "Primary", "model": "openai/gpt-5", "credential": "OPENAI_API_KEY"}


def test_every_model_forbids_unknown_keys() -> None:
    from mergecraft.friend.hosted import models

    walked = [
        candidate
        for name in dir(models)
        for candidate in [getattr(models, name)]
        if isinstance(candidate, type)
        and issubclass(candidate, BaseModel)
        and candidate is not BaseModel
        and candidate.__module__ == models.__name__
    ]
    assert len(walked) >= 10, f"expected the contract models to be walked, found {len(walked)}"
    # A RootModel's root is a list or a string: there are no keys to misread, and
    # pydantic refuses to set ``extra`` on one. Every object model forbids extras.
    object_models = [item for item in walked if not issubclass(item, RootModel)]
    roots = [item for item in walked if issubclass(item, RootModel)]
    assert roots
    permissive = [
        item.__name__ for item in object_models if item.model_config.get("extra") != "forbid"
    ]
    assert permissive == []
    root_extras = [item.__name__ for item in roots if item.model_config.get("extra") is not None]
    assert root_extras == []


@pytest.mark.parametrize("value", [59, 3001, 0, -1])
def test_timeout_seconds_outside_60_to_3000_is_refused(value: int) -> None:
    from mergecraft.friend.hosted.models import MyCiSettings

    with pytest.raises(ValidationError):
        MyCiSettings.model_validate({**SETTINGS, "timeoutSeconds": value})


@pytest.mark.parametrize("value", [60, 3000, 600])
def test_timeout_seconds_inside_the_bounds_is_accepted(value: int) -> None:
    from mergecraft.friend.hosted.models import MyCiSettings

    assert (
        MyCiSettings.model_validate({**SETTINGS, "timeoutSeconds": value}).timeoutSeconds == value
    )


@pytest.mark.parametrize("value", [0, 100000001, -5])
def test_token_ceiling_outside_1_to_100000000_is_refused(value: int) -> None:
    from mergecraft.friend.hosted.models import MyCiSettings

    with pytest.raises(ValidationError):
        MyCiSettings.model_validate({**SETTINGS, "tokenCeiling": value})


@pytest.mark.parametrize("value", [1, 100000000, None])
def test_token_ceiling_inside_the_bounds_or_null_is_accepted(value: int | None) -> None:
    from mergecraft.friend.hosted.models import MyCiSettings

    assert MyCiSettings.model_validate({**SETTINGS, "tokenCeiling": value}).tokenCeiling == value


@pytest.mark.parametrize("value", ["major", "minor", "trivial"])
def test_each_failure_threshold_is_accepted(value: str) -> None:
    from mergecraft.friend.hosted.models import MyCiSettings

    assert MyCiSettings.model_validate({**SETTINGS, "failureThreshold": value})


def test_unknown_failure_threshold_and_unknown_key_are_refused() -> None:
    from mergecraft.friend.hosted.models import MyCiSettings

    with pytest.raises(ValidationError):
        MyCiSettings.model_validate({**SETTINGS, "failureThreshold": "critical"})
    with pytest.raises(ValidationError):
        MyCiSettings.model_validate({**SETTINGS, "credentialEnv": ["X_API_KEY"]})
    with pytest.raises(ValidationError):
        MyCiSettings.model_validate({**SETTINGS, "review": "yes"})


@pytest.mark.parametrize("label", ["Primary", "x", "x" * 80, "  padded  "])
def test_slot_labels_my_ci_accepts(label: str) -> None:
    from mergecraft.friend.hosted.models import MyCiSlot

    assert MyCiSlot.model_validate({**SLOT, "label": label})


@pytest.mark.parametrize("label", ["", "   ", "x" * 81])
def test_slot_labels_my_ci_refuses(label: str) -> None:
    from mergecraft.friend.hosted.models import MyCiSlot

    with pytest.raises(ValidationError):
        MyCiSlot.model_validate({**SLOT, "label": label})


@pytest.mark.parametrize(
    "model",
    [
        "openai/gpt-5",
        "anthropic/claude-sonnet",
        "openrouter/qwen/qwen3-coder:free",
        "a/b",
    ],
)
def test_slot_models_my_ci_accepts(model: str) -> None:
    from mergecraft.friend.hosted.models import MyCiSlot

    assert MyCiSlot.model_validate({**SLOT, "model": model})


@pytest.mark.parametrize(
    "model",
    [
        "OpenAI/gpt-5",
        "openai/",
        "openai/gpt 5",
        "/gpt-5",
        "openai/gpt-5!",
        "a/" + "b" * 180,
    ],
)
def test_slot_models_my_ci_refuses(model: str) -> None:
    from mergecraft.friend.hosted.models import MyCiSlot

    with pytest.raises(ValidationError):
        MyCiSlot.model_validate({**SLOT, "model": model})


@pytest.mark.parametrize("credential", ["API_KEY", "OPENAI_API_KEY", "TEAM_B_API_KEY", "A_API_KEY"])
def test_slot_credential_names_my_ci_accepts(credential: str) -> None:
    from mergecraft.friend.hosted.models import MyCiSlot

    assert MyCiSlot.model_validate({**SLOT, "credential": credential})


@pytest.mark.parametrize(
    "credential", ["openai_api_key", "OPENAI_API_KEY2", "", "API_KEY_", "sk-live-123"]
)
def test_slot_credential_names_my_ci_refuses(credential: str) -> None:
    from mergecraft.friend.hosted.models import MyCiSlot

    with pytest.raises(ValidationError):
        MyCiSlot.model_validate({**SLOT, "credential": credential})


def test_pipeline_accepts_sixteen_chains_and_refuses_seventeen() -> None:
    from mergecraft.friend.hosted.models import MyCiPipeline

    sixteen = [[SLOT] for _ in range(16)]
    assert len(MyCiPipeline.model_validate(sixteen).root) == 16
    with pytest.raises(ValidationError):
        MyCiPipeline.model_validate([[SLOT] for _ in range(17)])
    assert MyCiPipeline.model_validate([]).root == []


def test_pipeline_refuses_a_four_slot_chain_and_an_empty_chain() -> None:
    from mergecraft.friend.hosted.models import MyCiPipeline

    with pytest.raises(ValidationError):
        MyCiPipeline.model_validate([[SLOT, SLOT, SLOT, SLOT]])
    with pytest.raises(ValidationError):
        MyCiPipeline.model_validate([[]])


def test_effective_accepts_the_recorded_document() -> None:
    from mergecraft.friend.hosted.models import Effective

    parsed = Effective.model_validate(EFFECTIVE_TWO_REVIEWERS)
    assert parsed.secretNames == ["OPENAI_API_KEY"]
    assert parsed.base.commit == BASE_REVISION["commit"]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda doc: doc.update({"fixed": [{"key": "k", "value": "v", "reason": "r"}] * 65}),
        lambda doc: doc.update({"secretNames": ["A_API_KEY"] * 1001}),
        lambda doc: doc.update({"secretNames": ["1_BAD"]}),
        lambda doc: doc.update({"base": {**BASE_REVISION, "commit": "a" * 39}}),
        lambda doc: doc.update({"base": {**BASE_REVISION, "error": None}}),
        lambda doc: doc["origins"].update({"agents": {"reviewer": "elsewhere"}}),
        lambda doc: doc.update({"config": ["not", "a", "mapping"]}),
        lambda doc: doc.update({"blockers": [{"code": "x", "message": "m"} for _ in range(201)]}),
        lambda doc: doc.update({"blockers": [{"code": "x", "message": "m" * 2001}]}),
    ],
)
def test_effective_refuses_a_document_outside_its_bounds(mutate: Any) -> None:
    import copy

    from mergecraft.friend.hosted.models import Effective

    with pytest.raises(ValidationError):
        Effective.model_validate(mutate(copy.deepcopy(EFFECTIVE_TWO_REVIEWERS)))


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/hosted/check", {"configText": None, "bogus": "hunter2-value"}),
        ("/api/hosted/edit", {"configText": None, "operations": [], "bogus": "hunter2-value"}),
        (
            "/api/hosted/route",
            {"operations": [], "origins": {"agents": {}, "keys": {}}, "bogus": "hunter2-value"},
        ),
    ],
)
def test_unknown_route_body_key_is_bad_request_without_echoing_the_value(
    hosted_client: Any, hosted_auth: dict[str, str], path: str, body: dict[str, Any]
) -> None:
    response = hosted_client.post(path, json=body, headers=hosted_auth)
    assert response.status_code == 422
    payload = response.json()
    assert payload["error"]["code"] == "bad-request"
    assert "hunter2-value" not in response.text
    assert "bogus" in response.text


def test_every_my_ci_document_validates_against_the_models() -> None:
    from mergecraft.friend.hosted.models import (
        Effective,
        MyCiPipeline,
        MyCiSettings,
    )

    repo = json.loads((CONTRACT_DIR / "my-ci" / "repo.json").read_text())
    MyCiSettings.model_validate(repo["settings"])
    MyCiPipeline.model_validate(repo["pipeline"])
    assert isinstance(repo["baseText"], str)

    effective = json.loads((CONTRACT_DIR / "my-ci" / "effective.json").read_text())
    Effective.model_validate(effective)


REVIEWER = {
    "name": "reviewer",
    "label": "Primary",
    "after": None,
    "lens": None,
    "required": True,
    "timeoutSeconds": None,
    "chain": [SLOT],
}


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_a_reviewer_carries_the_spec_keys_and_their_bounds() -> None:
    from mergecraft.friend.hosted.models import MyCiReviewer

    assert MyCiReviewer.model_validate(REVIEWER)
    assert MyCiReviewer.model_validate({**REVIEWER, "name": None}).name is None
    assert MyCiReviewer.model_validate({**REVIEWER, "after": "reviewer"}).after == "reviewer"
    assert MyCiReviewer.model_validate({**REVIEWER, "lens": "security"}).lens == "security"
    assert MyCiReviewer.model_validate({**REVIEWER, "timeoutSeconds": 60}).timeoutSeconds == 60
    assert MyCiReviewer.model_validate({**REVIEWER, "timeoutSeconds": 900}).timeoutSeconds == 900
    assert MyCiReviewer.model_validate({**REVIEWER, "required": False}).required is False
    for bad in (
        {**REVIEWER, "timeoutSeconds": 59},
        {**REVIEWER, "timeoutSeconds": 901},
        {**REVIEWER, "name": "x" * 33},
        {**REVIEWER, "name": "Not-A-Name"},
        {**REVIEWER, "lens": "x" * 81},
        {**REVIEWER, "after": ["reviewer"]},
        {**REVIEWER, "chain": []},
        {**REVIEWER, "chain": [SLOT, SLOT, SLOT, SLOT]},
        {**REVIEWER, "colour": "blue"},
    ):
        with pytest.raises(ValidationError):
            MyCiReviewer.model_validate(bad)


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_the_pipeline_accepts_both_shapes_and_refuses_a_mixed_one() -> None:
    from mergecraft.friend.hosted.models import MyCiPipeline

    shape_one = MyCiPipeline.model_validate([[SLOT]])
    assert isinstance(shape_one.root[0], list)
    shape_two = MyCiPipeline.model_validate([REVIEWER])
    assert shape_two.root[0].name == "reviewer"
    with pytest.raises(ValidationError):
        MyCiPipeline.model_validate([[SLOT], REVIEWER])
    with pytest.raises(ValidationError):
        MyCiPipeline.model_validate([REVIEWER, [SLOT]])


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_the_v2_pipeline_reads_the_contract_two_fixtures() -> None:
    from mergecraft.friend.hosted.models import MyCiPipeline

    pipeline = json.loads((CONTRACT_DIR / "my-ci" / "pipeline-v2.json").read_text())
    parsed = MyCiPipeline.model_validate(pipeline)
    assert [reviewer.name for reviewer in parsed.root] == ["reviewer", "security"]
