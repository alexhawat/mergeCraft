"""The three stage routes: the laptop answer, plus the ``my-ci`` stage.

Marked RED for the wave that adds the stage routes.
"""

from __future__ import annotations

from typing import Any

import pytest
import yaml

from tests.friend.hosted.contract_cases import SETTINGS
from tests.support.app_routes import route_table

MY_CI_KEYS = [
    "review",
    "failureThreshold",
    "ciRequiresReview",
    "timeoutSeconds",
    "tokenCeiling",
    "publishWorkflowReview",
    "runBotPrs",
]


@pytest.mark.parametrize(
    "stage_id",
    ["trust", "gates", "analyzers", "verdict", "publish"],
)
def test_each_editable_stage_schema_equals_the_loopback_answer(
    hosted_client: Any, hosted_auth: dict[str, str], stage_id: str
) -> None:
    from mergecraft.friend.stages import stage_schema

    response = hosted_client.post(
        "/api/hosted/stages/schema", json={"id": stage_id}, headers=hosted_auth
    )
    assert response.status_code == 200, response.text
    assert response.json() == stage_schema(stage_id)


def test_the_my_ci_schema_has_seven_titled_keys_and_no_ref(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    response = hosted_client.post(
        "/api/hosted/stages/schema", json={"id": "my-ci"}, headers=hosted_auth
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["stage"] == "my-ci"
    assert body["keys"] == []
    schema = body["schema"]
    assert schema["type"] == "object"
    assert sorted(schema["properties"]) == sorted(MY_CI_KEYS)
    assert "$ref" not in str(schema)
    assert "$defs" not in schema
    untitled = [
        name
        for name, property_schema in schema["properties"].items()
        if not isinstance(property_schema.get("title"), str) or len(property_schema["title"]) < 3
    ]
    assert untitled == []
    threshold = schema["properties"]["failureThreshold"]
    assert set(threshold["enum"]) == {"major", "minor", "trivial"}
    timeout = schema["properties"]["timeoutSeconds"]
    assert timeout["minimum"] == 60
    assert timeout["maximum"] == 3000
    ceiling = schema["properties"]["tokenCeiling"]
    integer_part = next(
        option for option in ceiling.get("anyOf", [ceiling]) if option.get("type") == "integer"
    )
    assert integer_part["minimum"] == 1
    assert integer_part["maximum"] == 100000000
    assert any(option.get("type") == "null" for option in ceiling.get("anyOf", []))


@pytest.mark.parametrize("stage_id", ["event", "context", "unknown-stage"])
def test_a_non_editable_or_unknown_stage_is_404(
    hosted_client: Any, hosted_auth: dict[str, str], stage_id: str
) -> None:
    response = hosted_client.post(
        "/api/hosted/stages/schema", json={"id": stage_id}, headers=hosted_auth
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "unknown-stage"


def test_there_is_no_get_form_of_the_schema_route(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    posted = hosted_client.post(
        "/api/hosted/stages/schema", json={"id": "trust"}, headers=hosted_auth
    )
    assert posted.status_code == 200
    response = hosted_client.get("/api/hosted/stages/trust/schema", headers=hosted_auth)
    assert response.status_code in {404, 405}


def test_render_matches_the_loopback_render(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    value = {"review": {"maxReviewRounds": 2}, "models": ["openai/gpt-5"]}
    response = hosted_client.post(
        "/api/hosted/stages/render", json={"value": value}, headers=hosted_auth
    )
    assert response.status_code == 200, response.text
    assert response.json() == {
        "text": yaml.safe_dump(value, sort_keys=False, default_flow_style=False)
    }


def test_parse_matches_the_loopback_parse(hosted_client: Any, hosted_auth: dict[str, str]) -> None:
    text = "a: 1\nlist:\n  - x\n"
    response = hosted_client.post(
        "/api/hosted/stages/parse", json={"text": text}, headers=hosted_auth
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"value": {"a": 1, "list": ["x"]}}


def test_parse_with_the_my_ci_stage_validates_the_settings(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    text = yaml.safe_dump(SETTINGS, sort_keys=False)
    response = hosted_client.post(
        "/api/hosted/stages/parse", json={"stage": "my-ci", "text": text}, headers=hosted_auth
    )
    assert response.status_code == 200, response.text
    assert response.json()["value"] == SETTINGS


def test_parse_with_the_my_ci_stage_refuses_an_out_of_range_timeout(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    text = yaml.safe_dump({**SETTINGS, "timeoutSeconds": 59}, sort_keys=False)
    response = hosted_client.post(
        "/api/hosted/stages/parse", json={"stage": "my-ci", "text": text}, headers=hosted_auth
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "settings"


def test_render_with_the_my_ci_stage_validates_the_value(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    response = hosted_client.post(
        "/api/hosted/stages/render",
        json={"stage": "my-ci", "value": {**SETTINGS, "timeoutSeconds": 59}},
        headers=hosted_auth,
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "settings"


def test_the_complete_hosted_route_table(hosted_settings: Any) -> None:
    from mergecraft.friend.hosted.server import create_hosted_app

    table = route_table(create_hosted_app(hosted_settings()))
    get_paths = sorted(path for methods, path in table if methods == ["GET"])
    post_paths = sorted(path for methods, path in table if methods == ["POST"])
    assert get_paths == ["/api/hosted/meta", "/host-origin.js"]
    contract_one = {
        "/api/hosted/check",
        "/api/hosted/edit",
        "/api/hosted/route",
        "/api/hosted/stages/parse",
        "/api/hosted/stages/render",
        "/api/hosted/stages/schema",
        "/api/hosted/view",
    }
    assert contract_one <= set(post_paths)
    assert [path for path in post_paths if not path.startswith("/api/hosted/")] == []
    assert (["<mount>"], "") in table
