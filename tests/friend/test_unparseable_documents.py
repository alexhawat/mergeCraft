"""No editor route fails on the content of a YAML document, and both write paths agree.

A document that cannot be loaded is refused with a fixed message, or shown as an
issue where the route reports issues. A saved pipeline that cannot be read is
marked in the library list and leaves the others usable.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.friend.conftest import CONFIG_YAML, PORT, TOKEN, build_state, write_config
from tests.friend.support_github import CONFIG_PATH, WORKFLOW_PATH, WORKFLOW_TEXT, FakeGitHub

_AUTH = {"Authorization": f"Bearer {TOKEN}"}
_LOCAL = "/api/workspaces/local"

BAD_DOCUMENTS = [
    pytest.param("shell: 2026-13-45\n", id="date"),
    pytest.param("shell: " + "9" * 5000 + "\n", id="integer"),
    pytest.param("shell: !!bool canary\n", id="tag"),
    pytest.param('shell: "canary \\ud800"\n', id="surrogate"),
    pytest.param("shell: " + "[" * 600 + "]" * 600 + "\n", id="nesting"),
]


def _client(root: Path, library_dir: Path, github: Any = None) -> Any:
    from fastapi.testclient import TestClient

    from mergecraft.friend.server import create_friend_app

    return TestClient(
        create_friend_app(build_state(root, github=github, library_dir=library_dir)),
        base_url=f"http://127.0.0.1:{PORT}",
        headers=_AUTH,
        raise_server_exceptions=False,
    )


def _hashes(repo: Path) -> dict[str, str]:
    files = {"config": repo / CONFIG_PATH, "workflow": repo / WORKFLOW_PATH}
    return {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in files.items()}


def _put(client: Any, repo: Path, document: dict[str, Any]) -> Any:
    return client.put(f"{_LOCAL}/pipeline", json={"document": document, "hashes": _hashes(repo)})


REFUSED_ROUTES: list[Any] = [
    pytest.param(lambda client, _repo: client.get(f"{_LOCAL}/pipeline"), id="pipeline"),
    pytest.param(lambda client, _repo: client.get(f"{_LOCAL}/catalog"), id="catalog"),
    pytest.param(lambda client, _repo: client.get("/api/library/bad"), id="library-entry"),
    pytest.param(
        lambda client, _repo: client.post(f"{_LOCAL}/apply", json={"source": {"library": "bad"}}),
        id="apply",
    ),
    pytest.param(
        lambda client, repo: client.post(
            "/api/stages/parse", json={"text": (repo / CONFIG_PATH).read_text(encoding="utf-8")}
        ),
        id="stage-parse",
    ),
    pytest.param(lambda client, repo: _put(client, repo, {"agents": {}}), id="save"),
]


@pytest.mark.parametrize("payload", BAD_DOCUMENTS)
@pytest.mark.parametrize("request_route", REFUSED_ROUTES)
def test_a_route_that_reads_the_document_refuses_it(
    friend_repo: Path,
    library_dir: Path,
    payload: str,
    request_route: Callable[[Any, Path], Any],
) -> None:
    config = write_config(friend_repo, payload)
    library_dir.mkdir()
    (library_dir / "bad.yaml").write_text(payload, encoding="utf-8")

    response = request_route(_client(friend_repo, library_dir), friend_repo)

    assert response.status_code == 422, response.text[:200]
    assert response.json()["error"]["message"]
    assert "canary" not in response.text
    assert config.read_text(encoding="utf-8") == payload


@pytest.mark.parametrize("payload", BAD_DOCUMENTS[:4])
@pytest.mark.parametrize("route", ["check", "preview"])
def test_a_route_that_reports_issues_names_the_unparseable_file(
    friend_repo: Path, library_dir: Path, payload: str, route: str
) -> None:
    write_config(friend_repo, payload)

    response = _client(friend_repo, library_dir).post(
        f"{_LOCAL}/pipeline/{route}", json={"document": {"agents": {}}}
    )

    assert response.status_code == 200, response.text[:200]
    errors = [item for item in response.json()["issues"] if item["severity"] == "error"]
    assert [item["code"] for item in errors] == ["document"]
    assert "line 1, column 8" in errors[0]["message"]
    assert "canary" not in errors[0]["message"]


@pytest.mark.parametrize("path", [CONFIG_PATH, WORKFLOW_PATH])
def test_a_file_that_is_not_utf8_is_refused(
    friend_repo: Path, library_dir: Path, path: str
) -> None:
    (friend_repo / path).write_bytes(b"canary: \xff\n")

    response = _client(friend_repo, library_dir).post(
        f"{_LOCAL}/pipeline/preview", json={"document": {"agents": {}}}
    )

    assert response.status_code == 422, response.text[:200]
    assert response.json()["error"]["message"] == "the document is not valid YAML"


@pytest.mark.parametrize("payload", BAD_DOCUMENTS)
def test_an_unparseable_workflow_leaves_the_pipeline_readable(
    friend_repo: Path, library_dir: Path, payload: str
) -> None:
    (friend_repo / WORKFLOW_PATH).write_text(payload, encoding="utf-8")

    response = _client(friend_repo, library_dir).get(f"{_LOCAL}/pipeline")

    assert response.status_code == 200, response.text[:200]
    assert "workflow" in {item["code"] for item in response.json()["issues"]}


@pytest.mark.parametrize("payload", BAD_DOCUMENTS[:4])
def test_a_repository_with_an_unparseable_config_is_shown_as_unreadable(
    friend_repo: Path, library_dir: Path, payload: str
) -> None:
    github = FakeGitHub()
    github.add_repo("alex/sample", files={CONFIG_PATH: payload, WORKFLOW_PATH: WORKFLOW_TEXT})

    response = _client(friend_repo, library_dir, github).get("/api/repos/alex/sample/status")

    assert response.status_code == 200, response.text[:200]
    assert response.json()["shape"] == "unreadable"


@pytest.mark.parametrize("payload", BAD_DOCUMENTS)
def test_the_library_lists_good_entries_and_marks_the_bad_one(
    friend_repo: Path, library_dir: Path, payload: str
) -> None:
    client = _client(friend_repo, library_dir)
    document = yaml.safe_load(CONFIG_YAML)
    assert client.put("/api/library/good", json={"document": document}).status_code == 200
    (library_dir / "bad.yaml").write_text(payload, encoding="utf-8")

    response = client.get("/api/library")

    assert response.status_code == 200, response.text[:200]
    bad, good = response.json()
    assert (bad["name"], good["name"]) == ("bad", "good")
    assert bad["error"]
    assert bad["usedBy"] == []
    assert "canary" not in response.text
    assert good["error"] is None
    assert good["summary"] == "2 reviewers · verifier"


@pytest.mark.parametrize("roster", ["5", "[{reviewer: 1}]"])
def test_a_saved_roster_that_is_not_a_mapping_does_not_fail_the_list(
    friend_repo: Path, library_dir: Path, roster: str
) -> None:
    library_dir.mkdir()
    (library_dir / "odd.yaml").write_text(f"agents: {roster}\n", encoding="utf-8")

    response = _client(friend_repo, library_dir).get("/api/library")

    assert response.status_code == 200, response.text[:200]
    assert [(row["name"], row["usedBy"]) for row in response.json()] == [("odd", [])]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("timeoutS", 1_000_000_000),
        ("timeoutS", 901),
        ("timeoutS", 0),
        ("timeoutS", "300"),
        ("timeoutS", True),
        ("required", "yes"),
        ("lens", "no-such-lens"),
    ],
)
def test_a_save_and_an_edit_refuse_the_same_agent_value(
    friend_repo: Path, library_dir: Path, field: str, value: object
) -> None:
    client = _client(friend_repo, library_dir)
    document = yaml.safe_load(CONFIG_YAML)
    before = _hashes(friend_repo)

    edited = client.post(
        f"{_LOCAL}/pipeline/edit",
        json={
            "document": document,
            "op": {"kind": "agent.set", "name": "reviewer", "field": field, "value": value},
        },
    )
    document["agents"]["reviewer"][field] = value
    saved = _put(client, friend_repo, document)

    assert edited.status_code == 422, edited.text[:200]
    assert saved.status_code == 422, saved.text[:200]
    refusal = edited.json()["error"]["message"]
    assert (f"agents.reviewer.{field}", refusal) in {
        (item["path"], item["message"]) for item in saved.json()["issues"]
    }
    assert _hashes(friend_repo) == before


def test_a_save_accepts_the_largest_timeout(friend_repo: Path, library_dir: Path) -> None:
    document = yaml.safe_load(CONFIG_YAML)
    document["agents"]["reviewer"]["timeoutS"] = 900

    response = _put(_client(friend_repo, library_dir), friend_repo, document)

    assert response.status_code == 200, response.text[:300]
