"""Needs a decision API and parsing (read-only)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.friend.support_my_ci import answer, auth, connection, laptop_client, state_with_my_ci

FIXTURE = Path(__file__).parent / "fixtures" / "my_ci_agent" / "decisions.json"


def test_parse_accepts_the_recorded_fixture() -> None:
    from mergecraft.friend.decisions import parse_decisions_payload

    body = answer("decisions")["body"]
    items = parse_decisions_payload(body)
    assert len(items) == 4
    assert items[0]["kind"] == "blocking-findings"


def test_parse_rejects_unknown_kinds() -> None:
    from mergecraft.friend.decisions import DecisionsRefused, parse_decisions_payload

    body = dict(answer("decisions")["body"])
    body["items"] = [{**body["items"][0], "kind": "unknown"}]
    with pytest.raises(DecisionsRefused):
        parse_decisions_payload(body)


def test_decisions_route_returns_items(friend_repo: Path, github: Any) -> None:
    github.add_repo("o/r")
    client = laptop_client(state_with_my_ci(friend_repo, connection()))
    response = client.get("/api/my-ci/decisions", headers=auth())
    assert response.status_code == 200, response.text
    payload = response.json()
    assert len(payload["items"]) == 4
    assert payload["items"][0]["repo"] == "alexhawat/mergeCraft"


def test_decisions_route_needs_the_session_token(friend_repo: Path) -> None:
    client = laptop_client(state_with_my_ci(friend_repo, connection()))
    assert client.get("/api/my-ci/decisions").status_code == 401