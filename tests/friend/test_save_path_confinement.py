"""`§E1`: no editor read or write follows a symbolic link (plan 0011, W1.2).

Every case drives a real route through ``tests/friend/conftest.py``. Reads answer
`409 unsafe-path` after W2, writes after W3; the characterisation tests at the end
carry no marker and must keep passing from the first commit.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.friend.conftest import (
    CONFIG_YAML,
    PORT,
    WORKFLOW_YAML,
    add_clone,
    git_repo_with_origin,
)

CONFIG = ".mergecraft/config.yaml"
WORKFLOW = ".github/workflows/mergecraft.yml"
SECRET = "PRECIOUS-OUTSIDE-CONTENT\n"
CASES = (
    "mergecraft-dir",
    "config-file",
    "github-dir",
    "workflows-dir",
    "workflow-file",
    "in-repo",
)


def _document() -> dict[str, Any]:
    loaded = yaml.safe_load(CONFIG_YAML)
    assert isinstance(loaded, dict)
    return loaded


def _prepare(repo: Path, tmp_path: Path, case: str) -> tuple[Path, str]:
    """Put one link on the two files' paths; return (the target, its relative path)."""
    if case == "mergecraft-dir":
        shutil.rmtree(repo / ".mergecraft")
        outside = tmp_path / "outside_mergecraft"
        outside.mkdir()
        (outside / "config.yaml").write_text(SECRET, encoding="utf-8")
        (repo / ".mergecraft").symlink_to(outside)
        return outside / "config.yaml", CONFIG
    if case == "config-file":
        (repo / ".mergecraft" / "config.yaml").unlink()
        outside = tmp_path / "outside_config.yaml"
        outside.write_text(SECRET, encoding="utf-8")
        (repo / ".mergecraft" / "config.yaml").symlink_to(outside)
        return outside, CONFIG
    if case == "github-dir":
        shutil.rmtree(repo / ".github")
        outside = tmp_path / "outside_github"
        (outside / "workflows").mkdir(parents=True)
        (outside / "workflows" / "mergecraft.yml").write_text(SECRET, encoding="utf-8")
        (repo / ".github").symlink_to(outside)
        return outside / "workflows" / "mergecraft.yml", WORKFLOW
    if case == "workflows-dir":
        shutil.rmtree(repo / ".github" / "workflows")
        outside = tmp_path / "outside_workflows"
        outside.mkdir()
        (outside / "mergecraft.yml").write_text(SECRET, encoding="utf-8")
        (repo / ".github" / "workflows").symlink_to(outside)
        return outside / "mergecraft.yml", WORKFLOW
    if case == "workflow-file":
        (repo / ".github" / "workflows" / "mergecraft.yml").unlink()
        outside = tmp_path / "outside_workflow.yml"
        outside.write_text(SECRET, encoding="utf-8")
        (repo / ".github" / "workflows" / "mergecraft.yml").symlink_to(outside)
        return outside, WORKFLOW
    inside = repo / "ci" / "real.yml"
    inside.parent.mkdir()
    inside.write_text(SECRET, encoding="utf-8")
    (repo / ".github" / "workflows" / "mergecraft.yml").unlink()
    (repo / ".github" / "workflows" / "mergecraft.yml").symlink_to(inside)
    return inside, WORKFLOW


def _snapshot(repo: Path) -> dict[str, str]:
    """Every regular file below *repo* except the git directory, as text."""
    snapshot: dict[str, str] = {}
    for path in sorted(repo.rglob("*")):
        if ".git" in path.parts or path.is_symlink() or not path.is_file():
            continue
        try:
            snapshot[path.relative_to(repo).as_posix()] = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            snapshot[path.relative_to(repo).as_posix()] = "<binary>"
    return snapshot


def _quiet_client(friend_state: Any) -> Any:
    """A client that turns an unhandled server exception into a response."""
    from fastapi.testclient import TestClient

    from mergecraft.friend.server import create_friend_app

    return TestClient(
        create_friend_app(friend_state),
        base_url=f"http://127.0.0.1:{PORT}",
        raise_server_exceptions=False,
    )


def _assert_unsafe(response: Any, relative: str, tmp_path: Path) -> None:
    assert response.status_code == 409, response.text
    body = response.json()["error"]
    assert body["code"] == "unsafe-path"
    assert relative in body["message"]
    assert str(tmp_path) not in response.text
    assert SECRET.strip() not in response.text


@pytest.mark.parametrize("case", CASES)
def test_preview_refuses_a_linked_path(
    client: Any, auth: dict[str, str], friend_repo: Path, tmp_path: Path, case: str
) -> None:
    target, relative = _prepare(friend_repo, tmp_path, case)
    before = target.read_bytes()

    response = client.post(
        "/api/workspaces/local/pipeline/preview",
        headers=auth,
        json={"document": _document()},
    )

    _assert_unsafe(response, relative, tmp_path)
    assert target.read_bytes() == before


@pytest.mark.parametrize("case", CASES)
def test_get_pipeline_refuses_a_linked_path(
    client: Any, auth: dict[str, str], friend_repo: Path, tmp_path: Path, case: str
) -> None:
    target, relative = _prepare(friend_repo, tmp_path, case)
    before = target.read_bytes()

    response = client.get("/api/workspaces/local/pipeline", headers=auth)

    _assert_unsafe(response, relative, tmp_path)
    assert target.read_bytes() == before


@pytest.mark.parametrize("case", CASES)
def test_clone_save_refuses_and_writes_nothing(
    client: Any, auth: dict[str, str], friend_repo: Path, tmp_path: Path, case: str
) -> None:
    target, relative = _prepare(friend_repo, tmp_path, case)
    before_target = target.read_bytes()
    before_mtime = target.stat().st_mtime_ns
    before_repo = _snapshot(friend_repo)

    response = client.post(
        "/api/workspaces/local/save",
        headers=auth,
        json={
            "document": _document(),
            "hashes": {"config": "", "workflow": ""},
            "target": "clone",
        },
    )

    _assert_unsafe(response, relative, tmp_path)
    assert target.read_bytes() == before_target
    assert target.stat().st_mtime_ns == before_mtime
    assert _snapshot(friend_repo) == before_repo


@pytest.mark.parametrize("case", CASES)
def test_put_pipeline_refuses_and_writes_nothing(
    client: Any, auth: dict[str, str], friend_repo: Path, tmp_path: Path, case: str
) -> None:
    target, relative = _prepare(friend_repo, tmp_path, case)
    before_target = target.read_bytes()
    before_mtime = target.stat().st_mtime_ns
    before_repo = _snapshot(friend_repo)

    response = client.put(
        "/api/workspaces/local/pipeline",
        headers=auth,
        json={"document": _document(), "hashes": {"config": "", "workflow": ""}},
    )

    _assert_unsafe(response, relative, tmp_path)
    assert target.read_bytes() == before_target
    assert target.stat().st_mtime_ns == before_mtime
    assert _snapshot(friend_repo) == before_repo


def test_remote_clone_save_refuses_a_linked_clone_file(
    client_with_github: Any,
    state_with_github: Any,
    github: Any,
    auth: dict[str, str],
    tmp_path: Path,
) -> None:
    from mergecraft.friend.workspaces import local_workspace

    github.pipeline_repo("alex/sample")
    workspace = client_with_github.post("/api/repos/alex/sample/open", headers=auth).json()
    remote = state_with_github.workspace(workspace["id"])
    assert remote is not None
    clone = git_repo_with_origin(tmp_path / "clone", "git@github.com:alex/sample.git")
    (clone / ".mergecraft").mkdir()
    (clone / ".mergecraft" / "config.yaml").write_text(
        (remote.root / CONFIG).read_text(encoding="utf-8"), encoding="utf-8"
    )
    (clone / ".github" / "workflows").mkdir(parents=True)
    outside = tmp_path / "outside_workflow.yml"
    outside.write_text(SECRET, encoding="utf-8")
    (clone / ".github" / "workflows" / "mergecraft.yml").symlink_to(outside)
    clone_workspace = local_workspace(clone)
    assert clone_workspace is not None
    add_clone(state_with_github, "alex/sample", clone_workspace)

    before_cache = (remote.root / WORKFLOW).read_bytes()
    pipeline = client_with_github.get(
        f"/api/workspaces/{workspace['id']}/pipeline", headers=auth
    ).json()
    document = pipeline["document"]
    document["agents"]["reviewer"]["timeoutS"] = 700

    response = client_with_github.post(
        f"/api/workspaces/{workspace['id']}/save",
        headers=auth,
        json={"document": document, "hashes": pipeline["hashes"], "target": "clone"},
    )

    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "unsafe-path"
    assert (remote.root / WORKFLOW).read_bytes() == before_cache
    assert outside.read_text(encoding="utf-8") == SECRET


@pytest.mark.parametrize("case", CASES)
def test_check_pipeline_refuses_a_linked_path(
    friend_state: Any, auth: dict[str, str], friend_repo: Path, tmp_path: Path, case: str
) -> None:
    target, relative = _prepare(friend_repo, tmp_path, case)

    response = _quiet_client(friend_state).post(
        "/api/workspaces/local/pipeline/check",
        headers=auth,
        json={"document": _document()},
    )

    _assert_unsafe(response, relative, tmp_path)
    assert target.exists()


@pytest.mark.parametrize("case", CASES)
def test_edit_pipeline_refuses_a_linked_path(
    friend_state: Any, auth: dict[str, str], friend_repo: Path, tmp_path: Path, case: str
) -> None:
    target, relative = _prepare(friend_repo, tmp_path, case)

    response = _quiet_client(friend_state).post(
        "/api/workspaces/local/pipeline/edit",
        headers=auth,
        json={
            "document": _document(),
            "op": {"kind": "agent.set", "name": "reviewer2", "field": "required", "value": False},
        },
    )

    _assert_unsafe(response, relative, tmp_path)
    assert target.exists()


@pytest.mark.parametrize("case", CASES)
def test_credentials_get_refuses_a_linked_path(
    friend_state: Any, auth: dict[str, str], friend_repo: Path, tmp_path: Path, case: str
) -> None:
    target, relative = _prepare(friend_repo, tmp_path, case)

    response = _quiet_client(friend_state).get("/api/workspaces/local/credentials", headers=auth)

    _assert_unsafe(response, relative, tmp_path)
    assert target.exists()


@pytest.mark.parametrize("case", CASES)
def test_credentials_put_refuses_a_linked_path(
    friend_state: Any, auth: dict[str, str], friend_repo: Path, tmp_path: Path, case: str
) -> None:
    target, relative = _prepare(friend_repo, tmp_path, case)

    response = _quiet_client(friend_state).put(
        "/api/workspaces/local/credentials/anthropic",
        headers=auth,
        json={"value": "sk-placeholder-value", "scope": "local"},
    )

    _assert_unsafe(response, relative, tmp_path)
    assert target.exists()


def test_library_symlink_entry_is_still_refused(
    client: Any, auth: dict[str, str], library_dir: Path, tmp_path: Path
) -> None:
    library_dir.mkdir()
    outside = tmp_path / "outside_entry.yaml"
    outside.write_text("agents: {}\n", encoding="utf-8")
    (library_dir / "linked.yaml").symlink_to(outside)

    response = client.post(
        "/api/workspaces/local/save",
        headers=auth,
        json={"document": _document(), "target": "library", "name": "linked"},
    )

    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "exists"
    assert outside.read_text(encoding="utf-8") == "agents: {}\n"


def test_plain_workspace_save_still_writes_both_files(
    client: Any, auth: dict[str, str], friend_repo: Path
) -> None:
    document = _document()
    document["agents"]["reviewer2"]["required"] = False
    hashes = client.get("/api/workspaces/local/pipeline", headers=auth).json()["hashes"]

    response = client.post(
        "/api/workspaces/local/save",
        headers=auth,
        json={"document": document, "hashes": hashes, "target": "clone"},
    )

    assert response.status_code == 200, response.text
    assert (friend_repo / CONFIG).is_file()
    assert (friend_repo / WORKFLOW).is_file()
    assert not (friend_repo / CONFIG).is_symlink()
    assert not (friend_repo / WORKFLOW).is_symlink()
    saved = yaml.safe_load((friend_repo / CONFIG).read_text(encoding="utf-8"))
    assert saved["agents"]["reviewer2"]["required"] is False


def test_saved_files_still_equal_the_preview(
    client: Any, auth: dict[str, str], friend_repo: Path
) -> None:
    preview = client.post(
        "/api/workspaces/local/pipeline/preview",
        headers=auth,
        json={"document": _document()},
    )
    assert preview.status_code == 200, preview.text
    after = {item["path"]: item["after"] for item in preview.json()["files"]}

    hashes = client.get("/api/workspaces/local/pipeline", headers=auth).json()["hashes"]
    response = client.post(
        "/api/workspaces/local/save",
        headers=auth,
        json={"document": _document(), "hashes": hashes, "target": "clone"},
    )

    assert response.status_code == 200, response.text
    assert (friend_repo / CONFIG).read_text(encoding="utf-8") == after[CONFIG]
    assert (friend_repo / WORKFLOW).read_text(encoding="utf-8") == after[WORKFLOW]


def test_comment_preserving_save_still_keeps_comments(
    client: Any, auth: dict[str, str], friend_repo: Path, workspace: Any
) -> None:
    document = _document()
    document["agents"]["reviewer2"]["required"] = False
    hashes = client.get("/api/workspaces/local/pipeline", headers=auth).json()["hashes"]

    response = client.put(
        "/api/workspaces/local/pipeline",
        headers=auth,
        json={"document": document, "hashes": hashes},
    )

    assert response.status_code == 200, response.text
    saved = (friend_repo / CONFIG).read_text(encoding="utf-8")
    assert "# Pipeline for the fixture repository. Keep this comment." in saved
    assert "# Review gates: keep this comment too." in saved
    assert yaml.safe_load(saved)["agents"]["reviewer2"]["required"] is False


def test_workflow_text_is_unchanged_when_the_document_does_not_wire_it(
    client: Any, auth: dict[str, str], friend_repo: Path
) -> None:
    hashes = client.get("/api/workspaces/local/pipeline", headers=auth).json()["hashes"]

    response = client.post(
        "/api/workspaces/local/save",
        headers=auth,
        json={"document": _document(), "hashes": hashes, "target": "clone"},
    )

    assert response.status_code == 200, response.text
    assert (friend_repo / WORKFLOW).read_text(encoding="utf-8") == WORKFLOW_YAML
