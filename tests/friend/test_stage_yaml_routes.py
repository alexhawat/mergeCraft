"""``/api/stages/render`` and ``/api/stages/parse`` (spec §5.4)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import yaml

if TYPE_CHECKING:
    import pytest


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


def test_parse_of_a_duplicate_key_is_422(client: Any, auth: dict[str, str]) -> None:
    response = client.post(
        "/api/stages/parse", headers=auth, json={"text": "thresholds:\n  x: 1\n  x: 2\n"}
    )
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"]
    assert "duplicate" in error["message"].lower() or "repeats" in error["message"].lower()


def test_parse_error_does_not_echo_the_document(client: Any, auth: dict[str, str]) -> None:
    response = client.post(
        "/api/stages/parse",
        headers=auth,
        json={"text": "password: hunter2\npassword: hunter3\n"},
    )
    assert response.status_code == 422
    assert "hunter2" not in response.text
    assert "hunter3" not in response.text


def test_parse_of_a_document_with_a_yaml_tag_is_422(client: Any, auth: dict[str, str]) -> None:
    response = client.post(
        "/api/stages/parse", headers=auth, json={"text": "value: !!python/object:os.system {}\n"}
    )
    assert response.status_code == 422
    assert response.json()["error"]["message"]


def test_bodies_over_the_size_limit_are_413(client: Any, auth: dict[str, str]) -> None:
    assert (
        client.post("/api/stages/parse", headers=auth, json={"text": "a: 1\n"}).status_code == 200
    )
    huge = "x" * (1024 * 1024 + 16)
    response = client.post("/api/stages/parse", headers=auth, json={"text": huge})
    assert response.status_code == 413


def test_both_routes_need_the_token(client: Any, auth: dict[str, str]) -> None:
    assert client.post("/api/stages/render", headers=auth, json={"value": []}).status_code == 200
    assert (
        client.post("/api/stages/parse", headers=auth, json={"text": "a: 1\n"}).status_code == 200
    )
    assert client.post("/api/stages/render", json={"value": []}).status_code == 401
    assert client.post("/api/stages/parse", json={"text": "a: 1\n"}).status_code == 401


def test_parse_of_a_cyclic_alias_is_422(client: Any, auth: dict[str, str]) -> None:
    response = client.post("/api/stages/parse", headers=auth, json={"text": "a: &a [*a]\n"})
    assert response.status_code == 422
    assert response.json()["error"]["message"]


def test_parse_of_a_binary_tag_is_422(client: Any, auth: dict[str, str]) -> None:
    response = client.post(
        "/api/stages/parse", headers=auth, json={"text": "value: !!binary aGk=\n"}
    )
    assert response.status_code == 422


def test_parse_of_a_deeply_nested_document_is_422(client: Any, auth: dict[str, str]) -> None:
    response = client.post(
        "/api/stages/parse",
        headers=auth,
        json={"text": "[" * 5000 + "]" * 5000},
    )
    assert response.status_code == 422


def test_deep_nesting_is_refused_before_the_loader_runs(
    client: Any, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refusal must not rely on hitting the interpreter's recursion limit."""
    from mergecraft.friend.api import stages as stages_api

    def never(_text: str) -> Any:
        raise AssertionError("the loader ran on a document that nests too deeply")

    monkeypatch.setattr(stages_api, "safe_load_unique", never)
    flow = "[" * (stages_api.MAX_YAML_DEPTH + 1) + "]" * (stages_api.MAX_YAML_DEPTH + 1)
    levels = stages_api.MAX_YAML_DEPTH + 1
    block_map = "".join("  " * level + f"k{level}:\n" for level in range(levels))
    block_map += "  " * levels + "v\n"
    for text in (flow, "[" * 5000 + "]" * 5000, block_map):
        response = client.post("/api/stages/parse", headers=auth, json={"text": text})
        assert response.status_code == 422, text[:40]
        assert "too deeply" in response.json()["error"]["message"]


def test_unindented_block_sequences_count_toward_the_depth(
    client: Any, auth: dict[str, str]
) -> None:
    """``key:`` followed by ``- item`` at the same column still opens a sequence."""
    from mergecraft.friend.api import stages as stages_api

    pairs = stages_api.MAX_YAML_DEPTH // 2 + 1
    lines: list[str] = []
    for level in range(pairs):
        indent = "  " * level
        lines.append(f"{indent}k{level}:" if level == 0 else f"{indent[:-2]}- k{level}:")
    lines.append("  " * (pairs - 1) + "- leaf")
    text = "\n".join(lines) + "\n"

    loaded = yaml.safe_load(text)
    depth = 0
    while isinstance(loaded, (dict, list)):
        depth += 1
        loaded = next(iter(loaded.values())) if isinstance(loaded, dict) else loaded[0]
    assert depth > stages_api.MAX_YAML_DEPTH

    response = client.post("/api/stages/parse", headers=auth, json={"text": text})
    assert response.status_code == 422
    assert "too deeply" in response.json()["error"]["message"]


def test_depth_hidden_behind_anchors_is_refused(client: Any, auth: dict[str, str]) -> None:
    from mergecraft.friend.api import stages as stages_api

    half = stages_api.MAX_YAML_DEPTH // 2 + 1
    text = "a: &a " + "[" * half + "]" * half + "\nb: " + "[" * half + "*a" + "]" * half + "\n"
    response = client.post("/api/stages/parse", headers=auth, json={"text": text})
    assert response.status_code == 422
    assert "too deeply" in response.json()["error"]["message"]


def test_shallow_aliases_still_parse(client: Any, auth: dict[str, str]) -> None:
    response = client.post(
        "/api/stages/parse",
        headers=auth,
        json={"text": "base: &base [1, 2]\nuse: [*base, *base]\n"},
    )
    assert response.status_code == 200
    assert response.json()["value"] == {"base": [1, 2], "use": [[1, 2], [1, 2]]}


def test_nesting_at_the_limit_parses(client: Any, auth: dict[str, str]) -> None:
    from mergecraft.friend.api import stages as stages_api

    depth = stages_api.MAX_YAML_DEPTH
    response = client.post(
        "/api/stages/parse", headers=auth, json={"text": "[" * depth + "]" * depth}
    )
    assert response.status_code == 200
    expected: list[Any] = []
    for _ in range(depth - 1):
        expected = [expected]
    assert response.json()["value"] == expected


def test_parse_of_an_expanding_anchor_is_422(client: Any, auth: dict[str, str]) -> None:
    lines = ["b0: &b0 [0, 0, 0, 0, 0, 0, 0, 0, 0, 0]"]
    for level in range(1, 7):
        lines.append(f"b{level}: &b{level} [" + ", ".join([f"*b{level - 1}"] * 10) + "]")
    response = client.post(
        "/api/stages/parse", headers=auth, json={"text": "\n".join(lines) + "\n"}
    )
    assert response.status_code == 422
    assert "too large" in response.json()["error"]["message"]
