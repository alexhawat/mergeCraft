"""``/api/stages/render`` and ``/api/stages/parse`` (spec §5.4)."""

from __future__ import annotations

from typing import Any

import pytest


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_render_of_a_list_of_mappings_is_block_yaml_that_parses_back(
    client: Any, auth: dict[str, str]
) -> None:
    value = [{"name": "alpha", "count": 1}, {"name": "beta", "count": 2}]
    response = client.post("/api/stages/render", headers=auth, json={"value": value})
    assert response.status_code == 200
    text = response.json()["text"]
    assert text.startswith("- ")
    assert "name: alpha" in text
    parsed = client.post("/api/stages/parse", headers=auth, json={"text": text})
    assert parsed.status_code == 200
    assert parsed.json()["value"] == value


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_parse_of_a_duplicate_key_is_422_with_the_loader_message(
    client: Any, auth: dict[str, str]
) -> None:
    response = client.post(
        "/api/stages/parse", headers=auth, json={"text": "thresholds:\n  x: 1\n  x: 2\n"}
    )
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"]
    assert "duplicate key" in error["message"]
    assert "x" in error["message"]


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_parse_of_a_document_with_a_yaml_tag_is_422(client: Any, auth: dict[str, str]) -> None:
    response = client.post(
        "/api/stages/parse", headers=auth, json={"text": "value: !!python/object:os.system {}\n"}
    )
    assert response.status_code == 422
    assert response.json()["error"]["message"]


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_bodies_over_the_size_limit_are_413(client: Any, auth: dict[str, str]) -> None:
    assert (
        client.post("/api/stages/parse", headers=auth, json={"text": "a: 1\n"}).status_code == 200
    )
    huge = "x" * (1024 * 1024 + 16)
    response = client.post("/api/stages/parse", headers=auth, json={"text": huge})
    assert response.status_code == 413


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_both_routes_need_the_token(client: Any, auth: dict[str, str]) -> None:
    assert client.post("/api/stages/render", headers=auth, json={"value": []}).status_code == 200
    assert (
        client.post("/api/stages/parse", headers=auth, json={"text": "a: 1\n"}).status_code == 200
    )
    assert client.post("/api/stages/render", json={"value": []}).status_code == 401
    assert client.post("/api/stages/parse", json={"text": "a: 1\n"}).status_code == 401
