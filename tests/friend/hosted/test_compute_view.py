"""The ``view`` route: origins, locks, key status, blockers and the my-ci stage.

Marked RED for the wave that adds ``view``, the labelling and the layout keyword.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from tests.friend.hosted.contract_cases import (
    BASE_ONLY_CONFIG,
    BASE_REVISION,
    EFFECTIVE_BASE_ONLY,
    EFFECTIVE_TWO_REVIEWERS,
    PIPELINE,
    SETTINGS,
)

SLOT_MISSING = {
    "label": "Backup 2",
    "model": "anthropic/claude-haiku",
    "credential": "TEAM_B_API_KEY",
}

BASE_ISSUE = {
    "severity": "warning",
    "code": "base-warning",
    "path": "",
    "message": "kept from the base config",
    "fix": None,
}


def _effective(**overrides: Any) -> dict[str, Any]:
    document = copy.deepcopy(EFFECTIVE_BASE_ONLY)
    document.update(overrides)
    return document


def _view(
    client: Any,
    auth: dict[str, str],
    *,
    effective: dict[str, Any],
    settings: dict[str, Any] | None = None,
    pipeline: list[Any] | None = None,
    base_issues: list[Any] | None = None,
) -> Any:
    return client.post(
        "/api/hosted/view",
        json={
            "effective": effective,
            "settings": SETTINGS if settings is None else settings,
            "pipeline": [] if pipeline is None else pipeline,
            "baseIssues": [] if base_issues is None else base_issues,
        },
        headers=auth,
    )


def _agent(body: dict[str, Any], name: str) -> dict[str, Any]:
    return next(agent for agent in body["agents"] if agent["name"] == name)


def test_an_empty_pipeline_labels_every_agent_base(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    response = _view(hosted_client, hosted_auth, effective=EFFECTIVE_BASE_ONLY)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["issues"] == []
    assert body["stages"][0]["id"] == "my-ci"
    mislabelled = [
        (agent["name"], agent["origin"], agent["locked"], entry["credential"])
        for agent in body["agents"]
        for entry in agent["modelChain"]
        if agent["origin"] != "base"
        or agent["locked"] is not False
        or entry["credential"] != "not-applicable"
    ]
    assert mislabelled == []


def test_two_my_ci_reviewers_report_stored_and_missing_keys(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    response = _view(
        hosted_client,
        hosted_auth,
        effective=EFFECTIVE_TWO_REVIEWERS,
        pipeline=PIPELINE,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    reviewer = _agent(body, "reviewer")
    assert reviewer["origin"] == "my-ci"
    assert reviewer["locked"] is False
    assert [entry["credential"] for entry in reviewer["modelChain"]] == ["stored"]

    backup = _agent(body, "reviewer-2")
    assert backup["origin"] == "my-ci"
    assert [entry["credential"] for entry in backup["modelChain"]] == ["missing", "missing"]


def test_locked_is_true_only_for_fixed(hosted_client: Any, hosted_auth: dict[str, str]) -> None:
    effective = _effective(
        config=BASE_ONLY_CONFIG, origins={"agents": {"reviewer": "fixed"}, "keys": {}}
    )
    response = _view(hosted_client, hosted_auth, effective=effective)
    assert response.status_code == 200, response.text
    body = response.json()
    reviewer = _agent(body, "reviewer")
    assert reviewer["origin"] == "fixed"
    assert reviewer["locked"] is True
    verifier = _agent(body, "verifier")
    assert verifier["origin"] == "base"
    assert verifier["locked"] is False


def test_an_implicit_agent_is_base(hosted_client: Any, hosted_auth: dict[str, str]) -> None:
    response = _view(hosted_client, hosted_auth, effective=EFFECTIVE_BASE_ONLY)
    body = response.json()
    verifier = _agent(body, "verifier")
    assert verifier["explicit"] is False
    assert verifier["origin"] == "base"


def test_blockers_become_issues_after_the_base_issues(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    effective = _effective(
        blockers=[
            {
                "code": "provider-not-registered",
                "message": "no key",
                "agent": "reviewer",
                "slot": 0,
            },
            {"code": "pipeline-invalid", "message": "two chains clash"},
            {"code": "slot-missing", "message": "no backup", "agent": "reviewer"},
        ]
    )
    response = _view(hosted_client, hosted_auth, effective=effective, base_issues=[BASE_ISSUE])
    assert response.status_code == 200, response.text
    issues = response.json()["issues"]
    assert issues[0] == BASE_ISSUE
    assert len(issues) == 4
    assert issues[1] == {
        "severity": "error",
        "code": "provider-not-registered",
        "path": "agents.reviewer.modelChain.0",
        "message": "no key",
        "source": "my-ci",
        "fix": None,
    }
    assert issues[2]["path"] == ""
    assert issues[2]["code"] == "pipeline-invalid"
    assert issues[3]["path"] == "agents.reviewer"


@pytest.mark.parametrize(
    "effective",
    [
        _effective(
            origins={"agents": {"reviewer": "base", "ghost": "base"}, "keys": {}},
        ),
        _effective(origins={"agents": {}, "keys": {}}),
    ],
    ids=["extra-agent", "missing-agent"],
)
def test_bad_effective_agent_sets_are_400(
    hosted_client: Any, hosted_auth: dict[str, str], effective: dict[str, Any]
) -> None:
    response = _view(hosted_client, hosted_auth, effective=effective)
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "bad-effective"


def test_a_my_ci_agent_outside_the_pipeline_names_is_400(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    effective = _effective(origins={"agents": {"reviewer": "my-ci"}, "keys": {}})
    response = _view(
        hosted_client,
        hosted_auth,
        effective=effective,
        pipeline=[[PIPELINE[0][0]], [PIPELINE[1][0]]],
    )
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "bad-effective"


def test_a_paired_chain_longer_than_its_model_chain_is_400(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    effective = _effective(origins={"agents": {"reviewer": "my-ci"}, "keys": {}})
    response = _view(
        hosted_client,
        hosted_auth,
        effective=effective,
        pipeline=[[PIPELINE[0][0], PIPELINE[1][0]]],
    )
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "bad-effective"


def test_origins_naming_a_valid_agent_fixed_changes_labels_only(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    effective = _effective(
        config=BASE_ONLY_CONFIG, origins={"agents": {"reviewer": "fixed"}, "keys": {}}
    )
    response = _view(hosted_client, hosted_auth, effective=effective, base_issues=[BASE_ISSUE])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["issues"] == [BASE_ISSUE]


@pytest.mark.parametrize(
    ("settings", "summary"),
    [
        (
            {**SETTINGS, "review": False},
            "review off",
        ),
        (
            {**SETTINGS, "review": True, "failureThreshold": "major", "ciRequiresReview": True},
            "Major or Critical · CI waits · 600 s",
        ),
        (
            {**SETTINGS, "review": True, "failureThreshold": "minor", "ciRequiresReview": False},
            "Minor and above · CI does not wait · 600 s",
        ),
        (
            {**SETTINGS, "review": True, "failureThreshold": "trivial", "ciRequiresReview": True},
            "Any finding · CI waits · 600 s",
        ),
    ],
    ids=["off", "major", "minor", "trivial"],
)
def test_the_my_ci_stage_summary(
    hosted_client: Any,
    hosted_auth: dict[str, str],
    settings: dict[str, Any],
    summary: str,
) -> None:
    response = _view(hosted_client, hosted_auth, effective=EFFECTIVE_BASE_ONLY, settings=settings)
    assert response.status_code == 200, response.text
    stage = response.json()["stages"][0]
    assert stage["id"] == "my-ci"
    assert stage["title"] == "my-ci"
    assert stage["editable"] is True
    assert stage["keys"] == []
    assert stage["summary"] == summary


def test_the_stage_list_is_my_ci_first_then_the_laptop_stages(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    from mergecraft.friend.stages import STAGES

    response = _view(hosted_client, hosted_auth, effective=EFFECTIVE_BASE_ONLY)
    body = response.json()
    assert [stage["id"] for stage in body["stages"]] == ["my-ci", *[stage.id for stage in STAGES]]


def test_the_layout_has_a_my_ci_box_and_no_overlap(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    effective = _effective(
        config=copy.deepcopy(EFFECTIVE_TWO_REVIEWERS["config"]),
        origins=copy.deepcopy(EFFECTIVE_TWO_REVIEWERS["origins"]),
        secretNames=["OPENAI_API_KEY"],
        base=BASE_REVISION,
    )
    response = _view(hosted_client, hosted_auth, effective=effective, pipeline=PIPELINE)
    assert response.status_code == 200, response.text
    layout = response.json()["layout"]
    assert "my-ci" in layout["nodes"]
    boxes = list(layout["nodes"].items())
    overlaps = [
        (left_name, right_name)
        for index, (left_name, left) in enumerate(boxes)
        for right_name, right in boxes[index + 1 :]
        if left["x"] < right["x"] + right["w"]
        and right["x"] < left["x"] + left["w"]
        and left["y"] < right["y"] + right["h"]
        and right["y"] < left["y"] + left["h"]
    ]
    assert overlaps == []


def test_an_unknown_view_body_key_is_bad_request_without_echoing_the_value(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    response = hosted_client.post(
        "/api/hosted/view",
        json={
            "effective": EFFECTIVE_BASE_ONLY,
            "settings": SETTINGS,
            "pipeline": [],
            "baseIssues": [],
            "bogus": "hunter2-value",
        },
        headers=hosted_auth,
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "bad-request"
    assert "hunter2-value" not in response.text
    assert "bogus" in response.text


def _shape_two(pipeline: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    from mergecraft.friend.hosted.models import MyCiPipeline, to_v2

    return [reviewer.model_dump() for reviewer in to_v2(MyCiPipeline.model_validate(pipeline))]


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_the_view_of_a_shape_one_pipeline_equals_the_view_of_its_to_v2(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    shape_one = _view(
        hosted_client,
        hosted_auth,
        effective=EFFECTIVE_TWO_REVIEWERS,
        pipeline=PIPELINE,
    )
    assert shape_one.status_code == 200, shape_one.text
    shape_two = _view(
        hosted_client,
        hosted_auth,
        effective=EFFECTIVE_TWO_REVIEWERS,
        pipeline=_shape_two(PIPELINE),
    )
    assert shape_two.status_code == 200, shape_two.text
    assert shape_one.json() == shape_two.json()


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_agents_are_paired_by_name_when_the_pipeline_order_differs(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    effective = _effective(
        config={
            "agents": {
                "reviewer": {"role": "reviewer", "modelChain": ["openai/gpt-5"]},
                "reviewer-2": {
                    "role": "reviewer",
                    "after": "reviewer",
                    "modelChain": ["anthropic/claude-sonnet", "anthropic/claude-haiku"],
                },
            }
        },
        origins={
            "agents": {"reviewer": "my-ci", "reviewer-2": "my-ci"},
            "keys": {},
        },
        secretNames=["OPENAI_API_KEY"],
    )
    pipeline = [
        {
            "name": "reviewer-2",
            "label": "Second",
            "after": None,
            "lens": None,
            "required": True,
            "timeoutSeconds": None,
            "chain": list(PIPELINE[1]),
        },
        {
            "name": "reviewer",
            "label": "First",
            "after": "reviewer-2",
            "lens": None,
            "required": True,
            "timeoutSeconds": None,
            "chain": [PIPELINE[0][0]],
        },
    ]
    response = _view(
        hosted_client,
        hosted_auth,
        effective=effective,
        pipeline=pipeline,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert [entry["credential"] for entry in _agent(body, "reviewer")["modelChain"]] == ["stored"]
    assert [entry["credential"] for entry in _agent(body, "reviewer-2")["modelChain"]] == [
        "missing",
        "missing",
    ]


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_two_reviewers_with_the_same_after_are_in_one_level(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    effective = _effective(
        config={
            "agents": {
                "reviewer": {"role": "reviewer", "modelChain": ["openai/gpt-5"]},
                "reviewer-2": {"role": "reviewer", "modelChain": ["anthropic/claude-sonnet"]},
                "verifier": {"role": "verifier", "modelChain": ["anthropic/claude-sonnet"]},
            }
        },
        origins={
            "agents": {
                "reviewer": "my-ci",
                "reviewer-2": "my-ci",
                "verifier": "base",
            },
            "keys": {},
        },
        secretNames=["OPENAI_API_KEY"],
    )
    pipeline = [
        {
            "name": "reviewer-2",
            "label": "Second",
            "after": None,
            "lens": None,
            "required": True,
            "timeoutSeconds": None,
            "chain": [PIPELINE[1][0]],
        },
        {
            "name": "reviewer",
            "label": "First",
            "after": None,
            "lens": None,
            "required": True,
            "timeoutSeconds": None,
            "chain": [PIPELINE[0][0]],
        },
    ]
    response = _view(hosted_client, hosted_auth, effective=effective, pipeline=pipeline)
    assert response.status_code == 200, response.text
    body = response.json()
    levels = {name: _agent(body, name)["level"] for name in ("reviewer", "reviewer-2")}
    assert levels["reviewer"] == levels["reviewer-2"]


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_credential_env_is_accepted_and_in_no_answer(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    effective = _effective(
        config=BASE_ONLY_CONFIG,
        origins={"agents": {"reviewer": "my-ci"}, "keys": {}},
        secretNames=["OPENAI_API_KEY"],
    )
    effective["config"]["agents"]["reviewer"]["credentialEnv"] = ["OPENAI_API_KEY"]
    response = _view(
        hosted_client,
        hosted_auth,
        effective=effective,
        pipeline=_shape_two(PIPELINE[:1]),
    )
    assert response.status_code == 200, response.text
    assert "credentialEnv" not in response.text
    assert "TEAM_B_API_KEY" not in response.text
