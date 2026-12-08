"""Workflow wiring on preview and save (spec §4.3, §9)."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from tests.friend.conftest import write_config
from tests.friend.support_github import CONFIG_PATH, WORKFLOW_PATH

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
review:
  rosterRequired: all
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
          ANTHROPIC_API_KEY: ${{ secrets.LLM_PROVIDER_1_API_KEY }}
"""

EXPECTED_SECRET = "LLM_PROVIDER_2_API_KEY"


def _prepare(repo: Path, *, workflow: str = WIRE_WORKFLOW) -> Path:
    write_config(repo, WIRE_CONFIG)
    path = repo / ".github" / "workflows" / "mergecraft.yml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(workflow, encoding="utf-8")
    return path


def _pipeline(client: Any, auth: dict[str, str]) -> dict[str, Any]:
    response = client.get("/api/workspaces/local/pipeline", headers=auth)
    assert response.status_code == 200, response.text
    return response.json()


def _preview(
    client: Any,
    auth: dict[str, str],
    document: dict[str, Any],
    *,
    wire: bool,
) -> Any:
    return client.post(
        "/api/workspaces/local/pipeline/preview",
        headers=auth,
        json={"document": document, "wireWorkflow": wire},
    )


def _file(files: list[dict[str, Any]], suffix: str) -> dict[str, Any]:
    return next(item for item in files if item["path"].endswith(suffix))


def _status_rows(client: Any, auth: dict[str, str]) -> dict[str, Any]:
    response = client.get("/api/workspaces/local/credentials", headers=auth)
    assert response.status_code == 200, response.text
    return {row["provider"]: row for row in response.json()}


def test_preview_wires_the_missing_provider_and_names_the_reported_secret(
    friend_repo: Path, friend_state: Any, client: Any, auth: dict[str, str]
) -> None:
    _prepare(friend_repo)
    document = _pipeline(client, auth)["document"]
    response = _preview(client, auth, document, wire=True)
    assert response.status_code == 200, response.text
    files = response.json()["files"]
    workflow = _file(files, "mergecraft.yml")
    assert f"DEEPSEEK_API_KEY: ${{{{ secrets.{EXPECTED_SECRET} }}}}" in workflow["after"]
    assert "LLM_PROVIDER_2: deepseek" in workflow["after"]
    rows = _status_rows(client, auth)
    assert rows["deepseek"]["secretNames"][0] == EXPECTED_SECRET


def test_preview_without_the_flag_leaves_the_workflow_unchanged(
    friend_repo: Path, friend_state: Any, client: Any, auth: dict[str, str]
) -> None:
    _prepare(friend_repo)
    document = _pipeline(client, auth)["document"]
    response = _preview(client, auth, document, wire=False)
    assert response.status_code == 200, response.text
    workflow = _file(response.json()["files"], "mergecraft.yml")
    assert workflow["after"] == workflow["before"]
    assert workflow["diff"] == ""


def test_save_writes_both_files_and_matches_the_preview(
    friend_repo: Path, friend_state: Any, client: Any, auth: dict[str, str]
) -> None:
    workflow_path = _prepare(friend_repo)
    pipeline = _pipeline(client, auth)
    document = pipeline["document"]
    preview = _preview(client, auth, document, wire=True).json()
    before_config = friend_repo / ".mergecraft" / "config.yaml"
    response = client.put(
        "/api/workspaces/local/pipeline",
        headers=auth,
        json={"document": document, "hashes": pipeline["hashes"], "wireWorkflow": True},
    )
    assert response.status_code == 200, response.text
    assert (
        workflow_path.read_text(encoding="utf-8")
        == _file(preview["files"], "mergecraft.yml")["after"]
    )
    assert (
        before_config.read_text(encoding="utf-8") == _file(preview["files"], "config.yaml")["after"]
    )


def test_nothing_to_wire_leaves_the_workflow_byte_equal(
    friend_repo: Path, friend_state: Any, client: Any, auth: dict[str, str]
) -> None:
    workflow_path = _prepare(friend_repo)
    before = workflow_path.read_bytes()
    document = _pipeline(client, auth)["document"]
    document = copy.deepcopy(document)
    document["agents"]["reviewer2"]["modelChain"] = ["anthropic/claude-sonnet"]
    response = _preview(client, auth, document, wire=True)
    assert response.status_code == 200, response.text
    workflow = _file(response.json()["files"], "mergecraft.yml")
    assert workflow["after"] == workflow["before"]
    assert workflow_path.read_bytes() == before


def test_a_workspace_with_no_workflow_file_is_409(
    friend_repo: Path, friend_state: Any, client: Any, auth: dict[str, str]
) -> None:
    workflow_path = _prepare(friend_repo)
    workflow_path.unlink()
    document = _pipeline(client, auth)["document"]
    response = _preview(client, auth, document, wire=True)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "no-workflow"


def test_an_unregistered_provider_is_an_issue_and_writes_nothing(
    friend_repo: Path, friend_state: Any, client: Any, auth: dict[str, str]
) -> None:
    workflow_path = _prepare(friend_repo)
    before = workflow_path.read_bytes()
    pipeline = _pipeline(client, auth)
    document = copy.deepcopy(pipeline["document"])
    document["agents"]["reviewer"]["modelChain"] = ["xai/grok-2"]
    preview = _preview(client, auth, document, wire=True)
    assert preview.status_code == 200, preview.text
    issues = preview.json()["issues"]
    assert any("not registered" in item["message"] for item in issues)
    assert workflow_path.read_bytes() == before
    response = client.put(
        "/api/workspaces/local/pipeline",
        headers=auth,
        json={"document": document, "hashes": pipeline["hashes"], "wireWorkflow": True},
    )
    assert response.status_code == 422
    assert workflow_path.read_bytes() == before


def test_the_unwired_warning_carries_the_wiring_fix(
    friend_repo: Path, friend_state: Any, client: Any, auth: dict[str, str]
) -> None:
    _prepare(friend_repo)
    issues = _pipeline(client, auth)["issues"]
    unwired = [item for item in issues if item["code"] == "unwired-model"]
    assert unwired
    assert unwired[0]["fix"] == {"kind": "wire-workflow"}


def test_the_remote_pull_request_commit_carries_the_wired_workflow(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.add_repo(
        "alex/sample",
        files={
            CONFIG_PATH: WIRE_CONFIG,
            WORKFLOW_PATH: (
                "name: mergecraft\n"
                "on:\n"
                "  pull_request:\n"
                "jobs:\n"
                "  review:\n"
                "    runs-on: ubuntu-latest\n"
                "    steps:\n"
                "      - uses: alexhawat/mergeCraft@v1\n"
            ),
        },
    )
    opened = client_with_github.post("/api/repos/alex/sample/open", headers=auth)
    assert opened.status_code == 200, opened.text
    workspace_id = opened.json()["id"]
    pipeline = client_with_github.get(
        f"/api/workspaces/{workspace_id}/pipeline", headers=auth
    ).json()
    response = client_with_github.post(
        f"/api/workspaces/{workspace_id}/save",
        headers=auth,
        json={
            "document": pipeline["document"],
            "hashes": pipeline["hashes"],
            "wireWorkflow": True,
            "target": "pull-request",
        },
    )
    assert response.status_code == 200, response.text
    repo = github.repo("alex/sample")
    branch = next(iter(repo.branch_refs("mergecraft/friend-").values()))
    files = repo.files_at(branch)
    assert EXPECTED_SECRET in files[WORKFLOW_PATH]
    assert "LLM_PROVIDER_2: deepseek" in files[WORKFLOW_PATH]


def test_a_failed_workflow_write_rolls_the_config_back(
    friend_repo: Path,
    friend_state: Any,
    client: Any,
    auth: dict[str, str],
    monkeypatch: Any,
) -> None:
    _prepare(friend_repo)
    pipeline = _pipeline(client, auth)
    document = copy.deepcopy(pipeline["document"])
    document["agents"]["reviewer"]["timeoutS"] = 700
    config_path = friend_repo / ".mergecraft" / "config.yaml"
    before = config_path.read_bytes()

    import os

    real_replace = os.replace

    def _fail(source: object, destination: object) -> None:
        if Path(str(destination)).name == "mergecraft.yml":
            raise OSError("disk full")
        real_replace(source, destination)

    monkeypatch.setattr("os.replace", _fail)
    response = client.put(
        "/api/workspaces/local/pipeline",
        headers=auth,
        json={"document": document, "hashes": pipeline["hashes"], "wireWorkflow": True},
    )
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "write-failed"
    assert config_path.read_bytes() == before
