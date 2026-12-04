"""``GET /api/stages/{stage}/schema`` (spec §5.4)."""

from __future__ import annotations

import json
from typing import Any

import pytest

EDITABLE = ("trust", "gates", "analyzers", "verdict", "publish")


def _url(stage: str) -> str:
    return f"/api/stages/{stage}/schema"


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_schema_shape_and_keys(client: Any, auth: dict[str, str]) -> None:
    from mergecraft.friend.stages import STAGES

    trust = next(stage for stage in STAGES if stage.id == "trust")
    response = client.get(_url("trust"), headers=auth)
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"stage", "keys", "schema"}
    assert body["stage"] == "trust"
    assert body["keys"] == list(trust.keys)
    assert body["schema"]["type"] == "object"
    assert set(body["schema"]["properties"]) == set(trust.keys)


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_properties_has_exactly_the_stage_keys(client: Any, auth: dict[str, str]) -> None:
    from mergecraft.friend.stages import STAGES

    wrong = [
        stage.id
        for stage in STAGES
        if stage.editable
        and list(client.get(_url(stage.id), headers=auth).json()["schema"]["properties"])
        != list(stage.keys)
    ]
    assert wrong == []


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_no_ref_anywhere_in_the_answer(client: Any, auth: dict[str, str]) -> None:
    responses = {stage_id: client.get(_url(stage_id), headers=auth) for stage_id in EDITABLE}
    offenders = [
        stage_id
        for stage_id, response in responses.items()
        if "$ref" in json.dumps(response.json())
    ]
    assert {response.status_code for response in responses.values()} == {200}
    assert offenders == []


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_review_fast_path_carries_its_nested_properties(client: Any, auth: dict[str, str]) -> None:
    body = client.get(_url("gates"), headers=auth).json()
    fast_path = body["schema"]["properties"]["review.fastPath"]
    assert fast_path["type"] == "object"
    assert fast_path["properties"]["enabled"]["type"] == "boolean"


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_unknown_stage_and_event_are_404(client: Any, auth: dict[str, str]) -> None:
    assert client.get(_url("trust"), headers=auth).status_code == 200
    assert client.get(_url("unknown"), headers=auth).status_code == 404
    assert client.get(_url("event"), headers=auth).status_code == 404


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_the_route_needs_the_token(client: Any, auth: dict[str, str]) -> None:
    assert client.get(_url("trust"), headers=auth).status_code == 200
    assert client.get(_url("trust")).status_code == 401


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_two_calls_return_equal_bodies(client: Any, auth: dict[str, str]) -> None:
    first = client.get(_url("gates"), headers=auth)
    second = client.get(_url("gates"), headers=auth)
    assert first.status_code == 200
    assert first.json() == second.json()
