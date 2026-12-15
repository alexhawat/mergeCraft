"""`§E2`: a failed save changes nothing and answers with a structured error (W1.3).

Every test drives ``POST /save`` or ``PUT /pipeline`` through ``tests/friend/conftest.py``.
A write failure is made the way global convention 12 allows: a directory where a file is
expected, or a wrapped ``os.replace`` for one destination name — never ``chmod``.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.friend.conftest import (
    CONFIG_YAML,
    PORT,
    TOKEN,
    add_clone,
    build_client,
    git_repo_with_origin,
    write_config,
)
from tests.friend.support_github import CONFIG_PATH, WORKFLOW_PATH

CONFIG = ".mergecraft/config.yaml"
WORKFLOW = ".github/workflows/mergecraft.yml"

WIRE_CONFIG = """\
providers:
  - label: anthropic
    harness: opencode
    envIndex: 1
  - label: deepseek
    harness: opencode
    envIndex: 2
models:
  - anthropic/claude-sonnet
  - deepseek/deepseek-chat
agents:
  reviewer:
    role: reviewer
    modelChain:
      - anthropic/claude-sonnet
  reviewer2:
    role: reviewer
    after: reviewer
    modelChain:
      - deepseek/deepseek-chat
  verifier:
    role: verifier
    modelChain:
      - anthropic/claude-sonnet
"""

WIRE_WORKFLOW = """\
name: mergecraft
on:
  pull_request:
jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - uses: alexhawat/mergeCraft@v1
        with:
          model: anthropic/claude-sonnet
        env:
          LLM_PROVIDER_1: anthropic
          LLM_PROVIDER_1_API_KEY: ${{ secrets.LLM_PROVIDER_1_API_KEY }}
"""


def _document() -> dict[str, Any]:
    loaded = yaml.safe_load(CONFIG_YAML)
    assert isinstance(loaded, dict)
    return loaded


def _wire_repo(repo: Path) -> None:
    write_config(repo, WIRE_CONFIG)
    path = repo / WORKFLOW
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(WIRE_WORKFLOW, encoding="utf-8")


def _temporaries(root: Path) -> list[Path]:
    return [path for path in root.rglob("*") if path.is_file() and path.name.endswith(".tmp")]


def _fail_replace_on(
    monkeypatch: pytest.MonkeyPatch, name: str, *, under: Path | None = None
) -> None:
    """Fail ``os.replace`` for one destination name, optionally only below *under*."""
    real_replace = os.replace

    def failing_replace(
        source: str | os.PathLike[str], destination: str | os.PathLike[str]
    ) -> None:
        target = Path(str(destination))
        matches = target.name == name
        if under is not None:
            matches = matches and under.resolve() in target.resolve().parents
        if matches:
            raise OSError(28, "No space left on device", str(destination))
        real_replace(source, destination)

    monkeypatch.setattr("mergecraft.friend.safe_files.os.replace", failing_replace)


def _save(client: Any, auth: dict[str, str], body: dict[str, Any]) -> Any:
    return client.post(
        "/api/workspaces/local/save",
        headers=auth,
        json={"target": "clone", **body},
    )


def test_clone_save_with_unwritable_workflow_changes_nothing(
    auth: dict[str, str], friend_repo: Path, friend_state: Any
) -> None:
    from fastapi.testclient import TestClient

    from mergecraft.friend.server import create_friend_app

    client = TestClient(
        create_friend_app(friend_state),
        base_url=f"http://127.0.0.1:{PORT}",
        raise_server_exceptions=False,
    )
    shutil.rmtree(friend_repo / ".mergecraft")
    workflow = friend_repo / WORKFLOW
    workflow.unlink()
    workflow.mkdir()
    scaffold = client.post(
        "/api/workspaces/local/scaffold", headers=auth, json={"template": "default"}
    )
    assert scaffold.status_code == 200, scaffold.text
    workspace = friend_state.workspaces[0]
    overlay_before = dict(workspace.overlay)
    assert overlay_before

    response = _save(
        client,
        auth,
        {"document": scaffold.json()["document"], "hashes": {"config": "", "workflow": ""}},
    )

    assert response.headers["content-type"].startswith("application/json"), response.text
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "unsafe-path"
    assert not (friend_repo / CONFIG).exists()
    assert dict(workspace.overlay) == overlay_before


def test_clone_save_second_write_failure_rolls_back(
    client: Any, auth: dict[str, str], friend_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _wire_repo(friend_repo)
    config = friend_repo / CONFIG
    workflow = friend_repo / WORKFLOW
    before_config = config.read_bytes()
    before_workflow = workflow.read_bytes()
    pipeline = client.get("/api/workspaces/local/pipeline", headers=auth).json()
    _fail_replace_on(monkeypatch, "mergecraft.yml", under=friend_repo)

    response = _save(
        client,
        auth,
        {
            "document": pipeline["document"],
            "hashes": pipeline["hashes"],
            "wireWorkflow": True,
        },
    )

    assert response.status_code == 500, response.text
    body = response.json()["error"]
    assert body["code"] == "write-failed"
    assert "both files are unchanged" in body["message"]
    assert config.read_bytes() == before_config
    assert workflow.read_bytes() == before_workflow
    assert _temporaries(friend_repo) == []
    assert (
        client.get("/api/workspaces/local/pipeline", headers=auth).json()["hashes"]
        == pipeline["hashes"]
    )


@pytest.mark.parametrize(
    ("wire", "failing_name"),
    [(True, "mergecraft.yml"), (False, "config.yaml")],
)
def test_put_pipeline_failure_uses_the_same_rollback(
    client: Any,
    auth: dict[str, str],
    friend_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    wire: bool,
    failing_name: str,
) -> None:
    _wire_repo(friend_repo)
    config = friend_repo / CONFIG
    workflow = friend_repo / WORKFLOW
    before_config = config.read_bytes()
    before_workflow = workflow.read_bytes()
    pipeline = client.get("/api/workspaces/local/pipeline", headers=auth).json()
    _fail_replace_on(monkeypatch, failing_name, under=friend_repo)

    response = client.put(
        "/api/workspaces/local/pipeline",
        headers=auth,
        json={
            "document": pipeline["document"],
            "hashes": pipeline["hashes"],
            "wireWorkflow": wire,
        },
    )

    assert response.status_code == 500, response.text
    body = response.json()["error"]
    assert body["code"] == "write-failed"
    assert "both files are unchanged" in body["message"]
    assert config.read_bytes() == before_config
    assert workflow.read_bytes() == before_workflow
    assert _temporaries(friend_repo) == []


def test_commit_target_cache_write_failure_is_structured(
    friend_repo: Path, github: Any, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.friend.state import FriendState
    from mergecraft.friend.workspaces import local_workspace

    github.add_repo("alex/sample", files={CONFIG_PATH: WIRE_CONFIG, WORKFLOW_PATH: WIRE_WORKFLOW})
    workspace = local_workspace(friend_repo)
    assert workspace is not None
    state = FriendState(
        token=TOKEN,
        port=43117,
        workspaces=[replace(workspace, repo="alex/sample", default_branch="main")],
        github=github,
        library_dir=friend_repo / "library",
    )
    client = build_client(state)
    opened = client.post("/api/repos/alex/sample/open", headers=auth)
    assert opened.status_code == 200, opened.text
    remote = state.workspace(opened.json()["id"])
    assert remote is not None
    before_config = (remote.root / CONFIG).read_bytes()
    pipeline = client.get(f"/api/workspaces/{remote.id}/pipeline", headers=auth).json()
    commits_before = github.repo("alex/sample").commits_on()
    _fail_replace_on(monkeypatch, "mergecraft.yml", under=remote.root)

    response = client.post(
        f"/api/workspaces/{remote.id}/save",
        headers=auth,
        json={
            "document": pipeline["document"],
            "hashes": pipeline["hashes"],
            "wireWorkflow": True,
            "target": "commit",
        },
    )

    assert response.status_code == 500, response.text
    body = response.json()["error"]
    assert body["code"] == "write-failed"
    assert "GitHub" in body["message"]
    assert github.repo("alex/sample").commits_on() == commits_before + 1
    assert (remote.root / CONFIG).read_bytes() == before_config


def test_a_second_clone_save_of_the_same_document_succeeds(
    client: Any, auth: dict[str, str], friend_repo: Path
) -> None:
    document = _document()
    document["agents"]["reviewer2"]["required"] = False
    hashes = client.get("/api/workspaces/local/pipeline", headers=auth).json()["hashes"]

    first = _save(client, auth, {"document": document, "hashes": hashes})
    assert first.status_code == 200, first.text
    second = _save(client, auth, {"document": document, "hashes": first.json()["hashes"]})

    assert second.status_code == 200, second.text
    assert (friend_repo / CONFIG).is_file()
    assert (friend_repo / WORKFLOW).is_file()


def test_a_stale_hash_is_still_409_and_writes_nothing(
    client: Any, auth: dict[str, str], friend_repo: Path
) -> None:
    document = _document()
    document["agents"]["reviewer2"]["required"] = False
    hashes = client.get("/api/workspaces/local/pipeline", headers=auth).json()["hashes"]
    config = friend_repo / CONFIG
    config.write_text(
        config.read_text(encoding="utf-8") + "\n# changed on disk\n", encoding="utf-8"
    )
    before = config.read_bytes()

    response = _save(client, auth, {"document": document, "hashes": hashes})

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "stale"
    assert config.read_bytes() == before


def test_a_remote_clone_save_still_writes_the_cache_after_the_clone(
    client_with_github: Any,
    state_with_github: Any,
    github: Any,
    auth: dict[str, str],
    tmp_path: Path,
) -> None:
    from mergecraft.friend.workspaces import local_workspace

    github.add_repo("alex/sample", files={CONFIG_PATH: WIRE_CONFIG, WORKFLOW_PATH: WIRE_WORKFLOW})
    workspace = client_with_github.post("/api/repos/alex/sample/open", headers=auth).json()
    remote = state_with_github.workspace(workspace["id"])
    assert remote is not None
    clone = git_repo_with_origin(tmp_path / "clone", "git@github.com:alex/sample.git")
    (clone / ".mergecraft").mkdir()
    (clone / ".mergecraft" / "config.yaml").write_text(
        (remote.root / CONFIG).read_text(encoding="utf-8"), encoding="utf-8"
    )
    (clone / ".github" / "workflows").mkdir(parents=True)
    (clone / WORKFLOW).write_text(
        (remote.root / WORKFLOW).read_text(encoding="utf-8"), encoding="utf-8"
    )
    clone_workspace = local_workspace(clone)
    assert clone_workspace is not None
    add_clone(state_with_github, "alex/sample", clone_workspace)
    pipeline = client_with_github.get(f"/api/workspaces/{remote.id}/pipeline", headers=auth).json()

    response = client_with_github.post(
        f"/api/workspaces/{remote.id}/save",
        headers=auth,
        json={
            "document": pipeline["document"],
            "hashes": pipeline["hashes"],
            "wireWorkflow": True,
            "target": "clone",
        },
    )

    assert response.status_code == 200, response.text
    assert (clone / CONFIG).is_file()
    assert (clone / WORKFLOW).is_file()
    assert (remote.root / CONFIG).read_text(encoding="utf-8") == (clone / CONFIG).read_text(
        encoding="utf-8"
    )


def _fail_replace_with(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    failure: BaseException,
    *,
    under: Path,
) -> None:
    """Raise *failure* when ``os.replace`` targets *name* below *under*."""
    real_replace = os.replace

    def failing_replace(
        source: str | os.PathLike[str], destination: str | os.PathLike[str]
    ) -> None:
        target = Path(str(destination))
        if target.name == name and under.resolve() in target.resolve().parents:
            raise failure
        real_replace(source, destination)

    monkeypatch.setattr("mergecraft.friend.safe_files.os.replace", failing_replace)


@pytest.mark.parametrize("error", [RuntimeError, ValueError])
def test_clone_save_non_oserror_failure_rolls_back_and_is_structured(
    client: Any,
    auth: dict[str, str],
    friend_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: type[Exception],
) -> None:
    """D11: any exception between the two replaces restores both files and answers 500."""
    _wire_repo(friend_repo)
    config = friend_repo / CONFIG
    workflow = friend_repo / WORKFLOW
    before_config = config.read_bytes()
    before_workflow = workflow.read_bytes()
    pipeline = client.get("/api/workspaces/local/pipeline", headers=auth).json()
    _fail_replace_with(
        monkeypatch, "mergecraft.yml", error("simulated mid-save failure"), under=friend_repo
    )

    response = _save(
        client,
        auth,
        {
            "document": pipeline["document"],
            "hashes": pipeline["hashes"],
            "wireWorkflow": True,
        },
    )

    assert response.headers["content-type"].startswith("application/json"), response.text
    assert response.status_code == 500, response.text
    body = response.json()["error"]
    assert body["code"] == "write-failed"
    assert "both files are unchanged" in body["message"]
    assert config.read_bytes() == before_config
    assert workflow.read_bytes() == before_workflow
    assert _temporaries(friend_repo) == []


def test_save_keyboard_interrupt_between_replaces_rolls_back_and_reraises(
    friend_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D11: an interrupt is rolled back and re-raised, never answered or swallowed."""
    from mergecraft.friend.safe_files import write_pipeline_files

    _wire_repo(friend_repo)
    config = friend_repo / CONFIG
    workflow = friend_repo / WORKFLOW
    before_config = config.read_bytes()
    before_workflow = workflow.read_bytes()
    _fail_replace_with(
        monkeypatch, "mergecraft.yml", KeyboardInterrupt("simulated interrupt"), under=friend_repo
    )

    with pytest.raises(KeyboardInterrupt):
        write_pipeline_files(
            friend_repo,
            {
                CONFIG: WIRE_CONFIG + "\n# changed\n",
                WORKFLOW: WIRE_WORKFLOW + "\n# changed\n",
            },
        )

    assert config.read_bytes() == before_config
    assert workflow.read_bytes() == before_workflow
    assert _temporaries(friend_repo) == []


def test_save_interrupt_during_temporary_write_leaves_no_tmp(
    friend_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An interrupt while writing a temporary removes it and changes nothing."""
    from mergecraft.friend import safe_files

    _wire_repo(friend_repo)
    config = friend_repo / CONFIG
    workflow = friend_repo / WORKFLOW
    before_config = config.read_bytes()
    before_workflow = workflow.read_bytes()

    def interrupted_fsync(_descriptor: int) -> None:
        raise KeyboardInterrupt("simulated interrupt during write")

    monkeypatch.setattr(safe_files.os, "fsync", interrupted_fsync)

    with pytest.raises(KeyboardInterrupt):
        safe_files.write_pipeline_files(
            friend_repo,
            {
                CONFIG: WIRE_CONFIG + "\n# changed\n",
                WORKFLOW: WIRE_WORKFLOW + "\n# changed\n",
            },
        )

    assert config.read_bytes() == before_config
    assert workflow.read_bytes() == before_workflow
    assert _temporaries(friend_repo) == []
