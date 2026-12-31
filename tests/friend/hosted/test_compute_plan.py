"""``compute plan``: dispatch levels and the first model per agent (D6).

Marked RED for the wave that adds the plan route.
"""

from __future__ import annotations

import copy
import json
from typing import TYPE_CHECKING, Any

from tests.friend.hosted.contract_cases import (
    CONTRACT_DIR,
    EFFECTIVE_V2,
    PULL,
    SETTINGS,
    V2_PIPELINE,
)

if TYPE_CHECKING:
    import pytest

ROW_KEYS = ["agent", "credential", "firstModel", "lens", "origin", "required", "runs"]


def _plan(
    client: Any,
    auth: dict[str, str],
    *,
    effective: dict[str, Any] | None = None,
    pull: dict[str, Any] | None = None,
) -> Any:
    return client.post(
        "/api/hosted/plan",
        json={
            "effective": EFFECTIVE_V2 if effective is None else effective,
            "pull": PULL if pull is None else pull,
        },
        headers=auth,
    )


def _effective(**overrides: Any) -> dict[str, Any]:
    document = copy.deepcopy(EFFECTIVE_V2)
    document.update(overrides)
    return document


def _rows(body: dict[str, Any]) -> list[dict[str, Any]]:
    return [row for level in body["levels"] for row in level]


def test_levels_and_order_for_a_sequence_and_a_parallel_pair(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    response = _plan(hosted_client, hosted_auth)
    assert response.status_code == 200, response.text
    body = response.json()
    assert [[row["agent"] for row in level] for level in body["levels"]] == [
        ["reviewer", "reviewer-2"],
        ["security"],
    ]


def test_every_row_has_the_spec_keys_and_the_verifier_is_separate(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    body = _plan(hosted_client, hosted_auth).json()
    assert set(body) == {"levels", "verifier"}
    assert [sorted(row) for row in _rows(body)] == [ROW_KEYS] * len(_rows(body))
    assert body["verifier"] is not None
    assert body["verifier"]["agent"] == "verifier"
    assert body["verifier"]["origin"] == "base"
    assert body["verifier"]["credential"] == "not-applicable"
    checked_rows = list(_rows(body))
    assert checked_rows
    assert all(row["agent"] != "verifier" for row in checked_rows)


def test_first_model_is_the_first_chain_entry(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    body = _plan(hosted_client, hosted_auth).json()
    first = {row["agent"]: row["firstModel"] for row in (*_rows(body), body["verifier"])}
    assert first == {
        "reviewer": "openai/gpt-5",
        "reviewer-2": "anthropic/claude-haiku",
        "security": "anthropic/claude-sonnet",
        "verifier": "anthropic/claude-sonnet",
    }


def test_credential_is_the_views_state(hosted_client: Any, hosted_auth: dict[str, str]) -> None:
    body = _plan(hosted_client, hosted_auth).json()
    states = {row["agent"]: row["credential"] for row in (*_rows(body), body["verifier"])}
    assert states == {
        "reviewer": "stored",
        "reviewer-2": "missing",
        "security": "missing",
        "verifier": "not-applicable",
    }


def _credentials(body: dict[str, Any]) -> dict[str, str]:
    return {row["agent"]: row["credential"] for row in _rows(body)}


def _missing(agent: str, slot: int, name: str = "OPENAI_API_KEY") -> dict[str, Any]:
    return {
        "code": "missing-credential",
        "message": f"Missing review credential {name}",
        "agent": agent,
        "slot": slot,
    }


def test_a_stored_key_behind_a_private_name_is_stored(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    """my-ci's recorded answer, with the private name it puts in ``credentialEnv``."""
    effective = json.loads((CONTRACT_DIR / "my-ci" / "effective.json").read_text())
    effective["config"]["agents"]["reviewer"]["credentialEnv"] = ["LOCALCI_REVIEW_KEY_0_0"]
    assert effective["secretNames"] == ["OPENAI_API_KEY"]
    body = _plan(hosted_client, hosted_auth, effective=effective).json()
    assert _credentials(body) == {"reviewer": "stored"}

    effective["secretNames"] = []
    effective["blockers"] = [_missing("reviewer", 0)]
    body = _plan(hosted_client, hosted_auth, effective=effective).json()
    assert _credentials(body) == {"reviewer": "missing"}


def test_only_a_missing_key_of_the_first_slot_counts(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    blockers = [
        _missing("reviewer", 1),
        {**_missing("security", 0), "code": "provider-not-registered"},
        {"code": "invalid-base-config", "message": "Base config is invalid"},
        _missing("reviewer-2", 0),
        _missing("verifier", 0),
    ]
    body = _plan(hosted_client, hosted_auth, effective=_effective(blockers=blockers)).json()
    assert _credentials(body) == {
        "reviewer": "stored",
        "security": "stored",
        "reviewer-2": "missing",
    }
    assert body["verifier"]["credential"] == "not-applicable"


def test_the_plan_and_the_view_agree_on_every_first_key(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    """For every set of stored names, with the blockers my-ci derives from it."""
    names = {reviewer["name"]: reviewer["chain"][0]["credential"] for reviewer in V2_PIPELINE}
    for stored in ([], ["OPENAI_API_KEY"], ["TEAM_B_API_KEY"], sorted(names.values())):
        effective = _effective(
            secretNames=stored,
            blockers=[_missing(a, 0, name) for a, name in names.items() if name not in stored],
        )
        response = hosted_client.post(
            "/api/hosted/view",
            json={
                "effective": effective,
                "settings": SETTINGS,
                "pipeline": V2_PIPELINE,
                "baseIssues": [],
            },
            headers=hosted_auth,
        )
        assert response.status_code == 200, response.text
        viewed = {
            agent["name"]: agent["modelChain"][0]["credential"]
            for agent in response.json()["agents"]
            if agent["origin"] == "my-ci"
        }
        assert set(viewed) == set(names)
        planned = _credentials(_plan(hosted_client, hosted_auth, effective=effective).json())
        assert planned == viewed


def test_a_lens_with_triggers_is_decided_at_run_time(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    body = _plan(hosted_client, hosted_auth).json()
    runs = {row["agent"]: row["runs"] for row in _rows(body)}
    assert runs["security"] == "decided-at-run-time"
    assert runs["reviewer"] == "yes"
    assert runs["reviewer-2"] == "yes"
    assert body["verifier"]["runs"] == "yes"


def test_a_plain_lens_without_triggers_runs(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    effective = copy.deepcopy(EFFECTIVE_V2)
    effective["config"]["agents"]["security"].pop("triggers")
    body = _plan(hosted_client, hosted_auth, effective=effective).json()
    assert {row["agent"]: row["runs"] for row in _rows(body)}["security"] == "yes"


def test_the_lens_is_named_and_required_is_carried(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    body = _plan(hosted_client, hosted_auth).json()
    rows = {row["agent"]: row for row in _rows(body)}
    assert rows["security"]["lens"] == "security"
    assert rows["security"]["required"] is False
    assert rows["reviewer"]["lens"] is None
    assert rows["reviewer"]["required"] is True
    assert rows["reviewer"]["origin"] == "my-ci"


def test_the_pull_fields_are_accepted_and_bounded(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    pull = {
        "author": "dependabot[bot]",
        "labels": ["dependencies"],
        "paths": ["package.json"],
        "bot": True,
    }
    response = _plan(hosted_client, hosted_auth, pull=pull)
    assert response.status_code == 200, response.text
    body = response.json()
    assert "skip" not in body
    checked_rows = list(_rows(body))
    assert checked_rows
    assert all("skip" not in row for row in checked_rows)


def test_a_pull_with_an_unknown_key_is_422(hosted_client: Any, hosted_auth: dict[str, str]) -> None:
    response = _plan(hosted_client, hosted_auth, pull={**PULL, "bogus": "hunter2-value"})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "bad-request"
    assert "hunter2-value" not in response.text


def test_an_effective_whose_origins_disagree_with_its_agents_is_400(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    effective = _effective(origins={"agents": {"ghost": "base"}, "keys": {}})
    response = _plan(hosted_client, hosted_auth, effective=effective)
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "bad-effective"


def test_the_plan_decides_no_skip_and_never_probes_a_credential(
    hosted_client: Any, hosted_auth: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    real_getitem = type(os.environ).__getitem__

    def getitem(environ: Any, key: str) -> str:
        if "API_KEY" in key.upper():
            raise AssertionError(f"the plan read {key}")
        return real_getitem(environ, key)

    monkeypatch.setattr(type(os.environ), "__getitem__", getitem)
    response = _plan(hosted_client, hosted_auth)
    assert response.status_code == 200, response.text
    body = response.json()
    assert "skip" not in body
