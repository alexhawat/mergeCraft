"""Reject malformed editor inputs before rendering, wiring or writing files."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Any

import pytest
import yaml
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from mergecraft.friend.api import ROUTERS
from mergecraft.friend.server import create_friend_app
from tests.friend.conftest import CONFIG_YAML, PORT, TOKEN, build_state, write_config
from tests.friend.support_github import CONFIG_PATH, WORKFLOW_PATH
from tests.friend.test_wire_workflow import WIRE_CONFIG
from tests.support.oversized_integers import OVERSIZED_INTEGERS

if TYPE_CHECKING:
    from pathlib import Path

_LOCAL = "/api/workspaces/local"
_CANARY = "DO_NOT_REPEAT_0987"


@pytest.fixture
def browser(friend_repo: Path, library_dir: Path) -> TestClient:
    return TestClient(
        create_friend_app(build_state(friend_repo, library_dir=library_dir)),
        base_url=f"http://127.0.0.1:{PORT}",
        headers={"Authorization": f"Bearer {TOKEN}"},
        raise_server_exceptions=False,
    )


def _hashes(repo: Path) -> dict[str, str]:
    files = {"config": repo / CONFIG_PATH, "workflow": repo / WORKFLOW_PATH}
    return {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in files.items()}


@pytest.mark.parametrize("kind", OVERSIZED_INTEGERS)
def test_integer_refusal(browser: TestClient, friend_repo: Path, kind: str) -> None:
    text = f"shell: {OVERSIZED_INTEGERS[kind]}\n"
    write_config(friend_repo, text)
    before = _hashes(friend_repo)
    for response in (
        browser.get(f"{_LOCAL}/pipeline"),
        browser.post(f"{_LOCAL}/apply", json={"source": {"template": "two-reviewers"}}),
        browser.post("/api/stages/parse", json={"text": text}),
    ):
        assert response.status_code == 422, response.text[:200]
        assert OVERSIZED_INTEGERS[kind][:40] not in response.text
    assert _hashes(friend_repo) == before


@pytest.mark.parametrize("case", ["missing-step", "comments", "roster"])
def test_wiring_refusal(browser: TestClient, friend_repo: Path, case: str) -> None:
    document = yaml.safe_load(CONFIG_YAML)
    if case == "missing-step":
        document = yaml.safe_load(WIRE_CONFIG)
        write_config(friend_repo, WIRE_CONFIG)
        (friend_repo / WORKFLOW_PATH).write_text(
            "jobs: {build: {uses: ./build.yml}}\n", encoding="utf-8"
        )
    elif case == "comments":
        del document["trust"]
    else:
        document["agents"] = [_CANARY]
    before = _hashes(friend_repo)
    body = {"document": document, "hashes": before, "wireWorkflow": True, "target": "clone"}
    for response in (
        browser.post(f"{_LOCAL}/pipeline/preview", json=body),
        browser.post(f"{_LOCAL}/save", json=body),
        browser.put(f"{_LOCAL}/pipeline", json=body),
    ):
        assert response.status_code == 422, response.text[:200]
        assert _CANARY not in response.text
        assert _hashes(friend_repo) == before


def test_router_rejects_deep_bodies(browser: TestClient, friend_repo: Path) -> None:
    before = _hashes(friend_repo)
    params = {
        "workspace_id": "local",
        "provider": "deepseek",
        "name": "one",
        "owner": "sample",
        "stage_id": "trust",
        "run_id": "unused",
    }
    seen: set[tuple[str, str]] = set()
    for feature, router in ROUTERS:
        if feature == "my-ci":
            continue
        for route in router.routes:
            assert isinstance(route, APIRoute)
            url = "/api" + route.path_format.format(**params)
            for method in route.methods or ():
                payload = (
                    '{"document":{"agents":' + "[" * 500 + '"' + _CANARY + '"' + "]" * 500 + "}}"
                )
                result = browser.request(
                    method, url, content=payload, headers={"Content-Type": "application/json"}
                )
                assert result.status_code == 400, (method, url, result.text[:100])
                assert _CANARY not in result.text
                assert _hashes(friend_repo) == before
                seen.add((method, url))
    assert ("POST", f"{_LOCAL}/pipeline/check") in seen
    assert ("PUT", "/api/library/one") in seen


@pytest.mark.parametrize("field", ["lens", "after"])
def test_save_refusal_hides_bad_field(browser: TestClient, friend_repo: Path, field: str) -> None:
    document = yaml.safe_load(CONFIG_YAML)
    document["agents"]["reviewer"][field] = _CANARY
    before = _hashes(friend_repo)
    response = browser.put(f"{_LOCAL}/pipeline", json={"document": document, "hashes": before})
    assert response.status_code == 422
    assert field in response.text
    assert _CANARY not in response.text
    assert _hashes(friend_repo) == before


@pytest.mark.parametrize("bad_root", ["[a,b]", "42", "false", "[]"])
def test_put_cannot_replace_non_mapping(
    browser: TestClient, friend_repo: Path, bad_root: str
) -> None:
    write_config(friend_repo, bad_root)
    before = _hashes(friend_repo)
    response = browser.put(f"{_LOCAL}/pipeline", json={"document": {}, "hashes": before})
    assert response.status_code == 422
    assert _hashes(friend_repo) == before


@pytest.mark.parametrize(
    ("field", "value"), [("lens", _CANARY), ("required", "yes"), ("timeoutS", 1_000_000_000)]
)
def test_library_refuses_invalid_agent(
    browser: TestClient, library_dir: Path, field: str, value: Any
) -> None:
    body = {"document": {"agents": {"reviewer": {field: value}}}}
    result = browser.put("/api/library/one", json=body)
    assert result.status_code == 422
    assert _CANARY not in result.text
    assert not (library_dir / "one.yaml").exists()


def _document_routes() -> list[tuple[str, str]]:
    return [
        (method, "/api" + route.path_format.format(workspace_id="local", name="one"))
        for _, router in ROUTERS
        for route in router.routes
        if isinstance(route, APIRoute)
        and route.body_field is not None
        and "document" in getattr(route.body_field.field_info.annotation, "model_fields", {})
        for method in route.methods or ()
    ]


@pytest.mark.parametrize(
    "document",
    [
        [_CANARY],
        {"agents": [_CANARY]},
        {"agents": {"reviewer": _CANARY}},
        {"trust": _CANARY},
        {"review": [_CANARY]},
        {"review": {"fastPath": _CANARY}},
    ],
)
def test_every_document_route_refuses_wrong_shapes(
    browser: TestClient, friend_repo: Path, library_dir: Path, document: object
) -> None:
    routes = _document_routes()
    assert ("POST", f"{_LOCAL}/pipeline/edit") in routes
    assert ("POST", f"{_LOCAL}/runs") in routes
    assert ("PUT", "/api/library/one") in routes
    before = _hashes(friend_repo)
    body = {
        "document": document,
        "hashes": before,
        "target": "clone",
        "wireWorkflow": True,
        "source": {"template": "two-reviewers"},
        "op": {"kind": "agent.set", "name": "reviewer", "field": "required", "value": True},
    }
    for method, url in routes:
        result = browser.request(method, url, json=body)
        assert result.status_code == 422, (method, url, result.text[:100])
        assert _CANARY not in result.text
        assert _hashes(friend_repo) == before
        assert not (library_dir / "one.yaml").exists()


def test_malformed_library_roster_cannot_be_applied(
    browser: TestClient, friend_repo: Path, library_dir: Path
) -> None:
    library_dir.mkdir(exist_ok=True)
    saved = library_dir / "one.yaml"
    contents = f"agents: [{_CANARY}]\n"
    saved.write_text(contents, encoding="utf-8")
    before = _hashes(friend_repo)
    for result in (
        browser.get("/api/library/one"),
        browser.post(f"{_LOCAL}/apply", json={"source": {"library": "one"}}),
    ):
        assert result.status_code == 422
        assert _CANARY not in result.text
        assert _hashes(friend_repo) == before
        assert saved.read_text(encoding="utf-8") == contents
