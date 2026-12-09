"""``compute catalog``: the laptop catalog, the model list and the templates (D5, D9).

Marked RED for the wave that adds the catalog route and the templates answer.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest
import yaml

from tests.friend.hosted.contract_cases import CONFIG_TEXT

TEMPLATE_IDS = {
    "single-reviewer",
    "primary-backup",
    "two-reviewers",
    "reviewer-security-lens",
}
VERIFIER_NOTE = "the verifier stays as the base config has it"


def _catalog(client: Any, auth: dict[str, str], config_text: str | None) -> Any:
    return client.post("/api/hosted/catalog", json={"configText": config_text}, headers=auth)


def _templates(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {template["id"]: template for template in body["templates"]}


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_the_laptop_keys_equal_the_catalog_of_the_same_document(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    from mergecraft.friend.api.catalog import catalog

    response = _catalog(hosted_client, hosted_auth, CONFIG_TEXT)
    assert response.status_code == 200, response.text
    body = response.json()
    laptop = catalog(yaml.safe_load(CONFIG_TEXT))
    assert {key: body[key] for key in laptop} == laptop


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_a_null_text_is_the_empty_document(hosted_client: Any, hosted_auth: dict[str, str]) -> None:
    from mergecraft.friend.api.catalog import catalog

    response = _catalog(hosted_client, hosted_auth, None)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["providers"] == []
    laptop = catalog({})
    assert body["lenses"] == laptop["lenses"]
    assert body["roles"] == laptop["roles"]
    assert body["limits"] == laptop["limits"]
    assert set(_templates(body)) == TEMPLATE_IDS


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_a_text_that_does_not_parse_is_the_empty_document(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    response = _catalog(hosted_client, hosted_auth, "review:\n  mode: [\n")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["providers"] == []
    assert set(_templates(body)) == TEMPLATE_IDS


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_models_list_every_non_hidden_alias_once_with_its_free_tier_flag(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    from mergecraft.models import MODEL_ALIASES

    body = _catalog(hosted_client, hosted_auth, None).json()
    rows = body["models"]
    visible = [alias for alias in MODEL_ALIASES if not alias.hidden]
    assert [row["slug"] for row in rows] == [alias.slug for alias in visible]
    assert len({row["slug"] for row in rows}) == len(rows)
    expected = {alias.slug: alias.is_free for alias in visible}
    assert {row["slug"]: row["freeTier"] for row in rows} == expected
    assert {row["provider"] for row in rows} == {alias.provider for alias in visible}
    assert all(isinstance(row["freeTier"], bool) for row in rows)


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_the_model_list_is_read_from_the_catalog_and_not_copied(
    hosted_client: Any, hosted_auth: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft import models

    patched = [
        models.ModelAlias(
            slug="acme/cheap",
            provider="acme",
            display_name="Cheap",
            resolve="acme/cheap",
            is_free=True,
        ),
        models.ModelAlias(
            slug="acme/fine",
            provider="acme",
            display_name="Fine",
            resolve="acme/fine",
        ),
        models.ModelAlias(
            slug="acme/hidden",
            provider="acme",
            display_name="Hidden",
            resolve="acme/hidden",
            hidden=True,
        ),
    ]
    monkeypatch.setattr(models, "MODEL_ALIASES", patched)
    body = _catalog(hosted_client, hosted_auth, None).json()
    assert body["models"] == [
        {"slug": "acme/cheap", "provider": "acme", "freeTier": True},
        {"slug": "acme/fine", "provider": "acme", "freeTier": False},
    ]


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_every_template_is_a_valid_shape_two_pipeline_once_names_are_filled(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    from mergecraft.friend.hosted.models import MyCiPipeline

    body = _catalog(hosted_client, hosted_auth, None).json()
    cards = [
        (template["title"], template["summary"], template["shape"], bool(template["pipeline"]))
        for template in body["templates"]
    ]
    assert len(cards) == 4
    assert all(all(card) for card in cards)
    empty = [
        slot["credential"]
        for template in body["templates"]
        for reviewer in template["pipeline"]
        for slot in reviewer["chain"]
    ]
    assert set(empty) == {""}
    required = [
        reviewer["required"] for template in body["templates"] for reviewer in template["pipeline"]
    ]
    assert set(required) == {True}
    lenses = [
        reviewer["lens"] for template in body["templates"] for reviewer in template["pipeline"]
    ]
    assert all(lens is None or isinstance(lens, str) for lens in lenses)
    pipelines = []
    for template in body["templates"]:
        pipeline = copy.deepcopy(template["pipeline"])
        for reviewer in pipeline:
            for slot in reviewer["chain"]:
                slot["credential"] = "OPENAI_API_KEY"
        pipelines.append(len(MyCiPipeline.model_validate(pipeline).root) == len(pipeline))
    assert pipelines == [True] * len(body["templates"])


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_two_reviewers_in_parallel_has_no_after(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    body = _catalog(hosted_client, hosted_auth, None).json()
    pipeline = _templates(body)["two-reviewers"]["pipeline"]
    assert len(pipeline) == 2
    assert [reviewer["after"] for reviewer in pipeline] == [None, None]
    assert all(reviewer["lens"] is None for reviewer in pipeline)


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_the_lens_template_runs_its_lens_after_the_first_reviewer(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    body = _catalog(hosted_client, hosted_auth, None).json()
    pipeline = _templates(body)["reviewer-security-lens"]["pipeline"]
    assert len(pipeline) == 2
    first, lens = pipeline
    assert first["lens"] is None
    assert lens["lens"] == "security"
    assert lens["after"] == first["name"]


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_the_verifier_is_left_out_with_its_note(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    body = _catalog(hosted_client, hosted_auth, None).json()
    names = [
        reviewer["name"] for template in body["templates"] for reviewer in template["pipeline"]
    ]
    assert "verifier" not in names
    notes = [VERIFIER_NOTE in template["notes"] for template in body["templates"]]
    assert notes == [True] * len(body["templates"])
    assert isinstance(body["notes"], list)


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_a_template_with_one_known_model_keeps_its_note(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    text = "providers:\n  - label: acme\n    harness: opencode\n    envIndex: 1\nmodels:\n  - acme/only\n"
    body = _catalog(hosted_client, hosted_auth, text).json()
    template = _templates(body)["primary-backup"]
    chains = [slot["model"] for reviewer in template["pipeline"] for slot in reviewer["chain"]]
    assert chains == ["acme/only"]
    assert any("secondary" in note for note in template["notes"])


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_an_unknown_body_key_is_bad_request(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    response = hosted_client.post(
        "/api/hosted/catalog",
        json={"configText": None, "bogus": "hunter2-value"},
        headers=hosted_auth,
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "bad-request"
    assert "hunter2-value" not in response.text
