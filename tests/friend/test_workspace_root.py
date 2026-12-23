"""The local workspace root is the git root, and its path guards use the same root.

A launch from a subdirectory of a checkout opens the git work-tree root, reads
its document and saves through the same root. A launch outside any repository
still opens no local workspace.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from tests.friend.conftest import PORT, TOKEN, write_config, write_workflow

if TYPE_CHECKING:
    from _pytest.monkeypatch import MonkeyPatch


def _repo_with_subdir(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    write_config(repo)
    write_workflow(repo)
    subdir = repo / "pkg" / "inner"
    subdir.mkdir(parents=True)
    return repo, subdir


def _client_for(root: Path) -> Any:
    from fastapi.testclient import TestClient

    from mergecraft.friend.server import create_friend_app
    from mergecraft.friend.state import FriendState
    from mergecraft.friend.workspaces import local_workspace
    from tests.friend.support_github import UnavailableGitHub

    workspace = local_workspace(root)
    assert workspace is not None
    state = FriendState(
        token=TOKEN,
        port=PORT,
        workspaces=(workspace,),
        github=UnavailableGitHub(),
    )
    return TestClient(
        create_friend_app(state),
        base_url=f"http://127.0.0.1:{PORT}",
        raise_server_exceptions=False,
    )


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_subdirectory_launch_uses_the_git_root(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    repo, subdir = _repo_with_subdir(tmp_path)
    monkeypatch.chdir(subdir)
    # Re-import in the body so collection never depends on the target module.
    from mergecraft.friend.workspaces import local_workspace

    workspace = local_workspace(Path("."))
    assert workspace is not None
    assert workspace.root == repo.resolve()
    assert workspace.label == repo.resolve().name


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_subdirectory_launch_reads_the_root_document(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    repo, subdir = _repo_with_subdir(tmp_path)
    monkeypatch.chdir(subdir)
    from mergecraft.friend.workspaces import local_workspace

    workspace = local_workspace(Path("."))
    assert workspace is not None
    client = _client_for(subdir)
    response = client.get("/api/workspaces/local/pipeline", headers=_auth())
    assert response.status_code == 200, response.text
    assert "agents" in response.json()["document"]
    assert workspace.config_path == repo.resolve() / ".mergecraft" / "config.yaml"


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_subdirectory_launch_saves_through_the_root_guards(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    repo, subdir = _repo_with_subdir(tmp_path)
    monkeypatch.chdir(subdir)
    from mergecraft.friend.workspaces import local_workspace

    workspace = local_workspace(Path("."))
    assert workspace is not None
    config = repo / ".mergecraft" / "config.yaml"
    workflow = repo / ".github" / "workflows" / "mergecraft.yml"
    before = config.read_bytes()
    assert workspace.config_path == config
    assert workspace.workflow_path == workflow

    document = workspace_document(config)
    document["agents"]["reviewer2"]["required"] = False
    client = _client_for(subdir)
    hashes = {
        "config": hashlib.sha256(config.read_bytes()).hexdigest(),
        "workflow": hashlib.sha256(workflow.read_bytes()).hexdigest(),
    }
    response = client.put(
        "/api/workspaces/local/pipeline",
        headers=_auth(),
        json={"document": document, "hashes": hashes},
    )
    assert response.status_code == 200, response.text
    assert config.read_bytes() != before, "the save must update the git root's config"
    assert not (subdir / ".mergecraft").exists(), (
        "the save must not create files in the subdirectory"
    )


def workspace_document(config: Path) -> dict[str, Any]:
    from mergecraft.config.io import load_config_dict

    return load_config_dict(config)


def test_launch_outside_a_repository_still_refuses(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.chdir(plain)
    from mergecraft.friend.workspaces import local_workspace

    assert local_workspace(Path(".")) is None
