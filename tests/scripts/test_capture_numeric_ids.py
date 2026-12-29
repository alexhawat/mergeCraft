"""A numeric account id stays a JSON number in a capture.

GitHub sends a review's ``id`` and its user's ``id`` as JSON numbers, and the
product reads them as integers. The fourth live run recorded them as strings
(``"id-placeholder-1"``). The sanitiser now replaces a numeric id with a small
placeholder integer: the same value gets the same integer everywhere in one
capture (in the field, in the avatar link, in the review permalink fragment),
different values get different integers, and no placeholder equals a number
the capture already holds (such as the pull request number). The check still
refuses a body in which a real id survives.

Every value below is an invented placeholder with the form of the real one.
"""

from __future__ import annotations

import json
import re
from typing import Any

import pytest
from tests.scripts.test_capture_live_run_2 import _APP_ID, _BOT_ID, _REVIEW_ID, _review_object
from tests.scripts.test_capture_sanitiser import _sanitiser


def _rendered(value: Any) -> dict[str, Any]:
    module = _sanitiser()
    loaded: dict[str, Any] = json.loads(module.sanitise_capture(value).content)
    return loaded


def test_numeric_ids_stay_json_numbers() -> None:
    body = _rendered(_review_object())

    assert type(body["id"]) is int
    assert type(body["user"]["id"]) is int
    assert body["id"] != body["user"]["id"]
    assert isinstance(body["node_id"], str)
    assert isinstance(body["user"]["login"], str)


def test_the_placeholders_are_small_and_hide_the_real_ids() -> None:
    body = _rendered(_review_object())

    rendered = json.dumps(body)
    assert 0 < body["id"] < 10_000
    assert 0 < body["user"]["id"] < 10_000
    for real in (_REVIEW_ID, _BOT_ID, _APP_ID):
        assert str(real) not in rendered


def test_the_permalink_fragment_names_the_review_ids_placeholder() -> None:
    body = _rendered(_review_object())

    assert body["html_url"].endswith(f"#pullrequestreview-{body['id']}")
    assert body["_links"]["html"]["href"] == body["html_url"]


def test_an_avatar_link_carries_the_users_id_placeholder() -> None:
    user_id = 52_431_907
    payload = {
        "user": {
            "id": user_id,
            "avatar_url": f"https://avatars.githubusercontent.com/u/{user_id}?v=4",
        }
    }

    user = _rendered(payload)["user"]

    assert type(user["id"]) is int
    assert user["avatar_url"] == f"https://avatars.githubusercontent.com/u/{user['id']}?v=4"


def test_no_placeholder_equals_a_number_already_in_the_capture() -> None:
    """The pull number (and any other number the body holds) is never reused."""
    body = _review_object()
    numbers_before = {int(run) for run in re.findall(r"\d+", json.dumps(body))}

    rendered = _rendered(body)

    assert rendered["pull_request_url"].endswith("/pulls/7")
    assert rendered["id"] not in numbers_before
    assert rendered["user"]["id"] not in numbers_before


def test_the_same_number_gets_the_same_placeholder_and_others_differ() -> None:
    payload = [{"id": 81_234_567}, {"user_id": 81_234_567}, {"id": 91_234_567}]

    rows = _rendered({"rows": payload})["rows"]

    assert rows[0]["id"] == rows[1]["user_id"]
    assert rows[0]["id"] != rows[2]["id"]


def test_a_numeric_id_in_a_provider_stream_stays_a_number() -> None:
    module = _sanitiser()
    stream = json.dumps({"type": "event", "actor_id": 73_456_789}) + "\n"

    row = json.loads(module.sanitise_capture(stream).content)

    assert type(row["actor_id"]) is int
    assert row["actor_id"] != 73_456_789


@pytest.mark.parametrize(
    "residue",
    [
        json.dumps({"id": 2_876_543_210, "state": "COMMENTED"}),
        json.dumps({"user": {"login": "acct-placeholder-1", "id": 41_898_282}}),
        "\n".join([json.dumps({"type": "event"}), json.dumps({"actor_id": 73_456_789})]),
    ],
    ids=["review-id", "user-id", "stream-line"],
)
def test_verify_clean_refuses_a_large_numeric_account_id(residue: str) -> None:
    module = _sanitiser()

    with pytest.raises(module.SanitisationError, match="account_id"):
        module.verify_clean(residue)


def test_verify_clean_accepts_small_placeholder_ids() -> None:
    module = _sanitiser()

    assert module.verify_clean(json.dumps({"id": 3, "user": {"id": 5}, "number": 7})) is None
