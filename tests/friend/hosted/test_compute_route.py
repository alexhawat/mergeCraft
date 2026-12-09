"""The ``route`` route: splitting edits by owner (spec §6.2).

Marked RED for the wave that adds ``route`` and the owner table.
"""

from __future__ import annotations

from typing import Any

import pytest

SLOT = {"label": "Primary", "model": "openai/gpt-5", "credential": "OPENAI_API_KEY"}

ORIGINS: dict[str, Any] = {
    "agents": {
        "reviewer": "my-ci",
        "reviewer-2": "my-ci",
        "security": "base",
        "ghost": "fixed",
    },
    "keys": {
        "push": "fixed",
        "runBounds.tokenBudget": "my-ci",
        "review": "my-ci",
        "review.fastPath": "base",
    },
}


def _route(client: Any, auth: dict[str, str], operations: list[Any]) -> Any:
    return client.post(
        "/api/hosted/route",
        json={"operations": operations, "origins": ORIGINS},
        headers=auth,
    )


def _split(client: Any, auth: dict[str, str], operation: dict[str, Any]) -> tuple[str, Any]:
    response = _route(client, auth, [operation])
    assert response.status_code == 200, response.text
    body = response.json()
    if body["base"]:
        return "base", body
    if body["myCi"]:
        return "myCi", body
    assert body["refused"], body
    return "refused", body


@pytest.mark.parametrize(
    "operation",
    [
        {"kind": "pipeline.add", "index": 1, "chain": [SLOT]},
        {"kind": "pipeline.remove", "index": 0},
        {"kind": "pipeline.move", "from": 0, "to": 1},
        {"kind": "slot.set", "reviewer": "reviewer", "index": 1, "slot": SLOT},
        {"kind": "slot.remove", "reviewer": "reviewer-2", "index": 0},
        {"kind": "slot.move", "reviewer": "reviewer", "from": 0, "to": 1},
        {"kind": "settings.set", "key": "timeoutSeconds", "value": 900},
        {"kind": "agent.convert", "name": "security", "chain": [SLOT]},
    ],
    ids=lambda op: op["kind"],
)
def test_my_ci_operations_go_to_my_ci(
    hosted_client: Any, hosted_auth: dict[str, str], operation: dict[str, Any]
) -> None:
    owner, body = _split(hosted_client, hosted_auth, operation)
    assert owner == "myCi"
    assert body["myCi"] == [operation]


@pytest.mark.parametrize(
    "operation",
    [
        {"kind": "agent.set", "name": "security", "field": "required", "value": True},
        {"kind": "agent.create", "name": "new-agent", "role": "reviewer"},
        {"kind": "stage.set", "path": "review.fastPath", "value": {"paths": ["x"]}},
        {"kind": "skipPaths.set", "value": ["docs/**"]},
    ],
    ids=lambda op: op["kind"],
)
def test_base_operations_go_to_base(
    hosted_client: Any, hosted_auth: dict[str, str], operation: dict[str, Any]
) -> None:
    owner, body = _split(hosted_client, hosted_auth, operation)
    assert owner == "base"
    assert body["base"] == [operation]


def test_a_stage_path_deeper_than_the_my_ci_key_goes_to_base(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    operation = {"kind": "stage.set", "path": "review.fastPath", "value": {}}
    owner, _body = _split(hosted_client, hosted_auth, operation)
    assert owner == "base"


def test_a_stage_path_under_a_my_ci_key_is_refused(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    operation = {"kind": "stage.set", "path": "review.maxReviewRounds", "value": 2}
    owner, body = _split(hosted_client, hosted_auth, operation)
    assert owner == "refused"
    assert "my-ci" in body["refused"][0]["reason"]


def test_the_longest_key_prefix_decides(hosted_client: Any, hosted_auth: dict[str, str]) -> None:
    # "review" is my-ci but "review.fastPath" is base: the longer prefix wins.
    operation = {"kind": "stage.set", "path": "review.fastPath", "value": {}}
    owner, _body = _split(hosted_client, hosted_auth, operation)
    assert owner == "base"


def test_an_agent_origins_does_not_name_is_base(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    operation = {"kind": "agent.delete", "name": "a-new-reviewer"}
    owner, _body = _split(hosted_client, hosted_auth, operation)
    assert owner == "base"


@pytest.mark.parametrize(
    ("operation", "owner_word"),
    [
        ({"kind": "stage.set", "path": "push", "value": "disabled"}, "fixed"),
        ({"kind": "agent.set", "name": "ghost", "field": "required", "value": True}, "fixed"),
        ({"kind": "agent.set", "name": "reviewer", "field": "required", "value": True}, "my-ci"),
        ({"kind": "agent.convert", "name": "reviewer", "chain": [SLOT]}, "my-ci"),
    ],
    ids=["fixed-key", "fixed-agent", "base-kind-on-my-ci-agent", "convert-my-ci-agent"],
)
def test_refused_operations_name_their_owner(
    hosted_client: Any,
    hosted_auth: dict[str, str],
    operation: dict[str, Any],
    owner_word: str,
) -> None:
    owner, body = _split(hosted_client, hosted_auth, operation)
    assert owner == "refused"
    refused = body["refused"][0]
    assert refused["operation"] == operation
    assert owner_word in refused["reason"]


def test_unknown_kind_is_refused_not_bad_request(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    owner, body = _split(hosted_client, hosted_auth, {"kind": "mystery.op"})
    assert owner == "refused"
    assert "unknown" in body["refused"][0]["reason"]


def test_route_checks_origins_only_never_the_body(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    # ``pipeline.add`` without a chain is still a my-ci operation: the route is
    # not a validator (spec §6.2), my-ci's own save is.
    operation = {"kind": "pipeline.add"}
    owner, body = _split(hosted_client, hosted_auth, operation)
    assert owner == "myCi"
    assert body["myCi"] == [operation]


def test_order_is_kept_within_each_list(hosted_client: Any, hosted_auth: dict[str, str]) -> None:
    operations = [
        {"kind": "agent.set", "name": "security", "field": "required", "value": True},
        {"kind": "pipeline.remove", "index": 0},
        {"kind": "skipPaths.set", "value": ["docs/**"]},
        {"kind": "settings.set", "key": "timeoutSeconds", "value": 900},
        {"kind": "stage.set", "path": "push", "value": "disabled"},
    ]
    response = _route(hosted_client, hosted_auth, operations)
    assert response.status_code == 200
    body = response.json()
    assert body["base"] == [operations[0], operations[2]]
    assert body["myCi"] == [operations[1], operations[3]]
    assert [item["operation"] for item in body["refused"]] == [operations[4]]


def test_a_body_without_origins_is_422(hosted_client: Any, hosted_auth: dict[str, str]) -> None:
    response = hosted_client.post("/api/hosted/route", json={"operations": []}, headers=hosted_auth)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "bad-request"


def test_more_than_256_operations_is_422(hosted_client: Any, hosted_auth: dict[str, str]) -> None:
    response = _route(hosted_client, hosted_auth, [{"kind": "skipPaths.set", "value": []}] * 257)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "bad-request"


def test_an_unhashable_kind_is_refused_not_a_500(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    operation = {"kind": ["not", "a", "string"]}
    response = _route(hosted_client, hosted_auth, [operation])
    assert response.status_code == 200
    body = response.json()
    assert body["base"] == []
    assert body["myCi"] == []
    assert body["refused"][0]["operation"] == operation
    assert "unknown" in body["refused"][0]["reason"]


def test_a_numeric_kind_is_named_in_the_refusal(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    response = _route(hosted_client, hosted_auth, [{"kind": 123}])
    assert response.status_code == 200
    refused = response.json()["refused"][0]
    assert "123" in refused["reason"]


@pytest.mark.xfail(reason="green after W2", strict=True)
@pytest.mark.parametrize("key", ["label", "after", "lens", "required", "timeoutSeconds"])
def test_pipeline_set_routes_to_my_ci(
    hosted_client: Any, hosted_auth: dict[str, str], key: str
) -> None:
    operation = {"kind": "pipeline.set", "index": 0, "key": key, "value": None}
    owner, body = _split(hosted_client, hosted_auth, operation)
    assert owner == "myCi"
    assert body["myCi"] == [operation]


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_pipeline_set_on_a_fixed_reviewer_is_refused(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    operation = {
        "kind": "pipeline.set",
        "reviewer": "ghost",
        "index": 0,
        "key": "required",
        "value": False,
    }
    owner, body = _split(hosted_client, hosted_auth, operation)
    assert owner == "refused"
    assert "fixed" in body["refused"][0]["reason"]


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_pipeline_set_naming_a_my_ci_reviewer_is_my_ci(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    operation = {
        "kind": "pipeline.set",
        "reviewer": "reviewer",
        "index": 0,
        "key": "required",
        "value": False,
    }
    owner, _body = _split(hosted_client, hosted_auth, operation)
    assert owner == "myCi"
