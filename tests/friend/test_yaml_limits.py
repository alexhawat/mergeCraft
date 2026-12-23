"""Every editor YAML loader refuses expansion bombs and self-references.

The shared limit refuses a document whose expanded size passes the editor's
budget or that references itself. Each test drives one loader or route through
its real entry point and asserts the fixed refusal message and an unchanged
file. RED until W2 wires the shared check into every loader.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.friend.conftest import (
    CONFIG_YAML,
    PORT,
    TOKEN,
    build_state,
    write_config,
)
from tests.friend.support_github import (
    CONFIG_PATH,
    CONFIG_TEXT,
    WORKFLOW_PATH,
    WORKFLOW_TEXT,
    FakeGitHub,
)

#: Fixed refusal message D2 locks for both over-limit expansion and self-reference.
LIMIT_MESSAGE = "the document is too large or references itself"

_NAMES = "abcdefghijklmnopqrstuvwxyz"


def _bomb(levels: int = 11, arity: int = 3, width: int = 5) -> str:
    """A tiny YAML document whose aliases expand past the 4 MiB budget."""
    lines = ["a: &a [" + ",".join(['"anchorword"'] * width) + "]"]
    for index in range(1, levels):
        name = _NAMES[index]
        previous = _NAMES[index - 1]
        lines.append(f"{name}: &{name} [" + ",".join([f"*{previous}"] * arity) + "]")
    return "\n".join(lines) + "\n"


SELF_REFERENCE = "a: &a [*a]\n"
BAD_DOCUMENTS = [
    pytest.param(_bomb(), id="expansion"),
    pytest.param(SELF_REFERENCE, id="self-reference"),
]


def _quiet_client(state: Any) -> Any:
    from fastapi.testclient import TestClient

    from mergecraft.friend.server import create_friend_app

    return TestClient(
        create_friend_app(state),
        base_url=f"http://127.0.0.1:{PORT}",
        raise_server_exceptions=False,
    )


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


def _message(response: Any) -> str:
    body = response.json()
    assert isinstance(body, dict), response.text[:200]
    assert "error" in body, response.text[:200]
    return str(body["error"]["message"])


@pytest.mark.parametrize("payload", BAD_DOCUMENTS)
@pytest.mark.xfail(reason="green after W2", strict=True)
def test_get_pipeline_refuses_bad_config(friend_repo: Path, payload: str) -> None:
    config = write_config(friend_repo, payload)
    before = config.read_bytes()
    client = _quiet_client(build_state(friend_repo))

    response = client.get("/api/workspaces/local/pipeline", headers=_auth())

    assert response.status_code == 422, response.text[:200]
    assert _message(response) == LIMIT_MESSAGE
    assert config.read_bytes() == before


@pytest.mark.parametrize("payload", BAD_DOCUMENTS)
@pytest.mark.xfail(reason="green after W2", strict=True)
def test_save_pipeline_refuses_bad_config_on_disk(friend_repo: Path, payload: str) -> None:
    config = write_config(friend_repo, payload)
    workflow = friend_repo / ".github" / "workflows" / "mergecraft.yml"
    before = config.read_bytes()
    document = yaml.safe_load(CONFIG_YAML)
    hashes = {
        "config": hashlib.sha256(config.read_bytes()).hexdigest(),
        "workflow": hashlib.sha256(workflow.read_bytes()).hexdigest(),
    }
    client = _quiet_client(build_state(friend_repo))

    response = client.put(
        "/api/workspaces/local/pipeline",
        headers=_auth(),
        json={"document": document, "hashes": hashes},
    )

    assert response.status_code == 422, response.text[:200]
    assert _message(response) == LIMIT_MESSAGE
    assert config.read_bytes() == before


@pytest.mark.parametrize("payload", BAD_DOCUMENTS)
@pytest.mark.xfail(reason="green after W2", strict=True)
def test_preview_refuses_bad_comment_config(friend_repo: Path, payload: str) -> None:
    config = write_config(friend_repo, payload)
    before = config.read_bytes()
    document = yaml.safe_load(CONFIG_YAML)
    client = _quiet_client(build_state(friend_repo))

    response = client.post(
        "/api/workspaces/local/pipeline/preview",
        headers=_auth(),
        json={"document": document},
    )

    assert response.status_code == 422, response.text[:200]
    assert _message(response) == LIMIT_MESSAGE
    assert config.read_bytes() == before


@pytest.mark.parametrize("payload", BAD_DOCUMENTS)
@pytest.mark.xfail(reason="green after W2", strict=True)
def test_library_open_refuses_bad_entry(friend_repo: Path, tmp_path: Path, payload: str) -> None:
    library = tmp_path / "library"
    library.mkdir()
    entry = library / "bad.yaml"
    entry.write_text(payload, encoding="utf-8")
    before = entry.read_bytes()
    client = _quiet_client(build_state(friend_repo, library_dir=library))

    response = client.get("/api/library/bad", headers=_auth())

    assert response.status_code == 422, response.text[:200]
    assert _message(response) == LIMIT_MESSAGE
    assert entry.read_bytes() == before


@pytest.mark.parametrize("payload", BAD_DOCUMENTS)
@pytest.mark.xfail(reason="green after W2", strict=True)
def test_template_apply_refuses_bad_workspace_config(friend_repo: Path, payload: str) -> None:
    config = write_config(friend_repo, payload)
    before = config.read_bytes()
    client = _quiet_client(build_state(friend_repo))

    response = client.post(
        "/api/workspaces/local/apply",
        headers=_auth(),
        json={"source": {"template": "single-reviewer"}},
    )

    assert response.status_code == 422, response.text[:200]
    assert _message(response) == LIMIT_MESSAGE
    assert config.read_bytes() == before


@pytest.mark.parametrize("payload", BAD_DOCUMENTS)
@pytest.mark.xfail(reason="green after W2", strict=True)
def test_repository_status_refuses_bad_repository_config(friend_repo: Path, payload: str) -> None:
    github = FakeGitHub()
    github.add_repo(
        "alex/sample",
        files={CONFIG_PATH: payload, WORKFLOW_PATH: WORKFLOW_TEXT},
    )
    client = _quiet_client(build_state(friend_repo, github=github))

    response = client.get("/api/repos/alex/sample/status", headers=_auth())

    assert response.status_code == 422, response.text[:200]
    assert _message(response) == LIMIT_MESSAGE


def _preview_files(payload: str) -> dict[str, Any]:
    return {
        "issues": [],
        "files": [
            {
                "path": CONFIG_PATH,
                "before": CONFIG_TEXT,
                "after": payload,
                "diff": "diff --git a/.mergecraft/config.yaml b/.mergecraft/config.yaml\n",
            },
            {
                "path": WORKFLOW_PATH,
                "before": WORKFLOW_TEXT,
                "after": WORKFLOW_TEXT,
                "diff": "",
            },
        ],
    }


@pytest.mark.parametrize("payload", BAD_DOCUMENTS)
@pytest.mark.xfail(reason="green after W2", strict=True)
def test_clone_save_refuses_bad_generated_config(
    friend_repo: Path, payload: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.friend.api import save as save_api

    before = friend_repo.joinpath(".mergecraft", "config.yaml").read_bytes()
    monkeypatch.setattr(save_api, "preview", lambda *_a, **_k: _preview_files(payload))
    document = yaml.safe_load(CONFIG_YAML)
    client = _quiet_client(build_state(friend_repo))

    response = client.post(
        "/api/workspaces/local/save",
        headers=_auth(),
        json={"document": document, "target": "clone"},
    )

    assert response.status_code == 422, response.text[:200]
    assert _message(response) == LIMIT_MESSAGE
    assert friend_repo.joinpath(".mergecraft", "config.yaml").read_bytes() == before


@pytest.mark.parametrize("payload", BAD_DOCUMENTS)
@pytest.mark.xfail(reason="green after W2", strict=True)
def test_pull_request_save_refuses_bad_generated_config(
    friend_repo: Path, payload: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.friend.api import save as save_api

    github = FakeGitHub()
    github.pipeline_repo("alex/sample")
    monkeypatch.setattr(save_api, "preview", lambda *_a, **_k: _preview_files(payload))
    state = build_state(friend_repo, github=github)
    client = _quiet_client(state)
    opened = client.post("/api/repos/alex/sample/open", headers=_auth())
    assert opened.status_code == 200, opened.text

    response = client.post(
        f"/api/workspaces/{opened.json()['id']}/save",
        headers=_auth(),
        json={
            "document": yaml.safe_load(CONFIG_TEXT),
            "target": "pull-request",
        },
    )

    assert response.status_code == 422, response.text[:200]
    assert _message(response) == LIMIT_MESSAGE


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_stage_parse_refuses_self_reference_with_fixed_message(client: Any) -> None:
    response = client.post(
        "/api/stages/parse",
        headers=_auth(),
        json={"text": SELF_REFERENCE},
    )

    assert response.status_code == 422, response.text[:200]
    assert response.json()["error"]["message"] == LIMIT_MESSAGE


def test_a_normal_document_with_aliases_still_loads(friend_repo: Path) -> None:
    config = write_config(
        friend_repo,
        "models: &models\n  - anthropic/claude-sonnet\n"
        "agents:\n"
        "  reviewer:\n"
        "    role: reviewer\n"
        "    modelChain: *models\n"
        "  verifier:\n"
        "    role: verifier\n"
        "    modelChain: *models\n",
    )
    assert config.is_file()
    client = _quiet_client(build_state(friend_repo))

    response = client.get("/api/workspaces/local/pipeline", headers=_auth())

    assert response.status_code == 200, response.text[:200]
    document = response.json()["document"]
    assert document["agents"]["reviewer"]["modelChain"] == ["anthropic/claude-sonnet"]
    assert document["agents"]["verifier"]["modelChain"] == ["anthropic/claude-sonnet"]
