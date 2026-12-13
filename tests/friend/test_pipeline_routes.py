"""The pipeline routes: read, check, preview, save and their refusals."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path
from typing import Any

UNCOMMENTED_CONFIG = """\
trust:
  selfReview: "off"
  agentSandbox: dispatch
agents:
  reviewer:
    role: reviewer
    modelChain:
      - anthropic/claude-sonnet
  verifier:
    role: verifier
    modelChain:
      - anthropic/claude-sonnet
review:
  rosterRequired: all
"""


def _document(workspace: Any) -> dict[str, Any]:
    from mergecraft.config.io import load_config_dict

    return load_config_dict(workspace.config_path)


def _url(workspace: Any, suffix: str = "") -> str:
    return f"/api/workspaces/{workspace.id}/pipeline{suffix}"


def _hashes(workspace: Any) -> dict[str, str]:
    def digest(path: Path) -> str:
        if not path.is_file():
            return ""
        return hashlib.sha256(path.read_bytes()).hexdigest()

    return {
        "config": digest(workspace.config_path),
        "workflow": digest(workspace.workflow_path),
    }


def test_get_returns_document_hashes_view_issues(
    client: Any, auth: dict[str, str], workspace: Any
) -> None:
    from mergecraft.config.io import load_config_dict

    response = client.get(_url(workspace), headers=auth)
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"document", "hashes", "commented", "view", "issues"}
    assert body["document"] == load_config_dict(workspace.config_path)
    assert body["hashes"] == _hashes(workspace)
    assert body["commented"] is True
    assert body["view"]["stages"]


def test_check_route_returns_view_and_issues(
    client: Any, auth: dict[str, str], workspace: Any
) -> None:
    response = client.post(
        _url(workspace, "/check"),
        headers=auth,
        json={"document": _document(workspace)},
    )
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"view", "issues"}
    assert body["view"]["agents"]


def test_preview_shows_a_diff_and_writes_nothing(
    client: Any, auth: dict[str, str], workspace: Any
) -> None:
    before = workspace.config_path.read_bytes()
    document = _document(workspace)
    document["agents"]["reviewer2"]["required"] = False
    response = client.post(_url(workspace, "/preview"), headers=auth, json={"document": document})
    assert response.status_code == 200
    files = response.json()["files"]
    config_file = next(item for item in files if item["path"].endswith("config.yaml"))
    assert any(line.startswith("-") for line in config_file["diff"].splitlines())
    assert any(line.startswith("+") for line in config_file["diff"].splitlines())
    assert workspace.config_path.read_bytes() == before


def test_put_changes_one_key_and_keeps_every_other_line(
    client: Any, auth: dict[str, str], workspace: Any
) -> None:
    before = workspace.config_path.read_text(encoding="utf-8").splitlines()
    document = _document(workspace)
    document["agents"]["reviewer2"]["required"] = False
    response = client.put(
        _url(workspace),
        headers=auth,
        json={"document": document, "hashes": _hashes(workspace)},
    )
    assert response.status_code == 200
    after = workspace.config_path.read_text(encoding="utf-8").splitlines()

    def outside_agents(lines: list[str]) -> list[str]:
        kept: list[str] = []
        inside = False
        for line in lines:
            if line.startswith("agents:"):
                inside = True
                continue
            if inside and line and not line.startswith((" ", "-")):
                inside = False
            if not inside:
                kept.append(line)
        return kept

    assert outside_agents(before) == outside_agents(after)
    assert "# Review gates: keep this comment too." in after
    from mergecraft.config.io import load_config_dict

    assert load_config_dict(workspace.config_path)["agents"]["reviewer2"]["required"] is False


def test_preview_after_equals_the_file_after_put(
    client: Any, auth: dict[str, str], workspace: Any
) -> None:
    document = _document(workspace)
    document["agents"]["reviewer2"]["required"] = False
    preview = client.post(_url(workspace, "/preview"), headers=auth, json={"document": document})
    config_file = next(
        item for item in preview.json()["files"] if item["path"].endswith("config.yaml")
    )
    response = client.put(
        _url(workspace),
        headers=auth,
        json={"document": document, "hashes": _hashes(workspace)},
    )
    assert response.status_code == 200
    assert workspace.config_path.read_text(encoding="utf-8") == config_file["after"]


def test_put_with_stale_hash_is_409_and_writes_nothing(
    client: Any, auth: dict[str, str], workspace: Any
) -> None:
    before = workspace.config_path.read_bytes()
    document = _document(workspace)
    document["agents"]["reviewer2"]["required"] = False
    hashes = _hashes(workspace)
    hashes["config"] = "0" * 64
    response = client.put(
        _url(workspace), headers=auth, json={"document": document, "hashes": hashes}
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "stale"
    assert workspace.config_path.read_bytes() == before


def test_put_with_an_error_is_422_and_writes_nothing(
    client: Any, auth: dict[str, str], workspace: Any
) -> None:
    before = workspace.config_path.read_bytes()
    document = _document(workspace)
    document["nonsense"] = True
    response = client.put(
        _url(workspace),
        headers=auth,
        json={"document": document, "hashes": _hashes(workspace)},
    )
    assert response.status_code == 422
    assert workspace.config_path.read_bytes() == before


def test_unknown_workspace_is_404(client: Any, auth: dict[str, str]) -> None:
    response = client.get("/api/workspaces/nope/pipeline", headers=auth)
    assert response.status_code == 404


def test_wire_workflow_is_accepted_when_nothing_needs_wiring(
    client: Any, auth: dict[str, str], workspace: Any
) -> None:
    document = _document(workspace)
    preview = client.post(
        _url(workspace, "/preview"),
        headers=auth,
        json={"document": document, "wireWorkflow": True},
    )
    assert preview.status_code == 200, preview.text
    workflow = next(
        item for item in preview.json()["files"] if item["path"].endswith("mergecraft.yml")
    )
    assert workflow["after"] == workflow["before"]
    save = client.put(
        _url(workspace),
        headers=auth,
        json={
            "document": document,
            "hashes": _hashes(workspace),
            "wireWorkflow": True,
        },
    )
    assert save.status_code == 200, save.text


def test_config_path_cannot_be_chosen_by_the_caller(
    client: Any, auth: dict[str, str], workspace: Any, tmp_path: Path
) -> None:
    document = _document(workspace)
    document["agents"]["reviewer2"]["required"] = False
    elsewhere = tmp_path / "elsewhere.yaml"
    response = client.put(
        _url(workspace),
        headers=auth,
        json={
            "document": document,
            "hashes": _hashes(workspace),
            "path": str(elsewhere),
            "file": str(elsewhere),
        },
    )
    assert response.status_code == 200
    assert not elsewhere.exists()
    assert workspace.config_path.is_file()


def test_check_route_draws_a_document_with_an_error(
    client: Any, auth: dict[str, str], workspace: Any
) -> None:
    document = _document(workspace)
    document["agents"]["reviewer"]["timeoutS"] = "not-a-number"
    response = client.post(_url(workspace, "/check"), headers=auth, json={"document": document})
    assert response.status_code == 200
    body = response.json()
    assert any(item["severity"] == "error" for item in body["issues"])
    assert body["view"]["agents"]


DUPLICATE_KEY_CONFIG = """\
# Duplicate keys make the loader refuse the file.
review:
  rosterRequired: all
review:
  rosterRequired: marked
"""


def test_get_reports_an_unparseable_config(
    client: Any, auth: dict[str, str], workspace: Any
) -> None:
    workspace.config_path.write_text(DUPLICATE_KEY_CONFIG, encoding="utf-8")
    response = client.get(_url(workspace), headers=auth)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "document"


def test_check_route_reports_an_unparseable_config(
    client: Any, auth: dict[str, str], workspace: Any
) -> None:
    workspace.config_path.write_text(DUPLICATE_KEY_CONFIG, encoding="utf-8")
    response = client.post(_url(workspace, "/check"), headers=auth, json={"document": {}})
    assert response.status_code == 200
    issues = response.json()["issues"]
    assert any(item["code"] == "document" and item["severity"] == "error" for item in issues)


def test_preview_reports_an_unparseable_config(
    client: Any, auth: dict[str, str], workspace: Any
) -> None:
    workspace.config_path.write_text(DUPLICATE_KEY_CONFIG, encoding="utf-8")
    response = client.post(_url(workspace, "/preview"), headers=auth, json={"document": {}})
    assert response.status_code == 200
    body = response.json()
    assert any(item["code"] == "document" for item in body["issues"])
    assert body["files"]


def test_trust_change_on_a_commented_config_is_refused_through_the_routes(
    client: Any, auth: dict[str, str], workspace: Any
) -> None:
    before = workspace.config_path.read_bytes()
    document = _document(workspace)
    document["trust"]["agentSandbox"] = "same-repo"

    check = client.post(_url(workspace, "/check"), headers=auth, json={"document": document})
    assert check.status_code == 200
    issues = check.json()["issues"]
    assert any(
        item["severity"] == "error"
        and item["code"] in {"writer", "settings"}
        and "comment" in item["message"].lower()
        for item in issues
    )

    response = client.put(
        _url(workspace),
        headers=auth,
        json={"document": document, "hashes": _hashes(workspace)},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid-document"
    assert workspace.config_path.read_bytes() == before


def test_trust_change_on_an_uncommented_config_saves_through_the_routes(
    tmp_path: Path,
) -> None:
    from fastapi.testclient import TestClient

    from mergecraft.config.io import load_config_dict
    from mergecraft.friend.server import create_friend_app
    from tests.friend.conftest import build_state, write_config, write_workflow

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    write_config(repo, UNCOMMENTED_CONFIG)
    write_workflow(repo)
    state = build_state(repo)
    workspace = state.workspaces[0]
    auth = {"Authorization": f"Bearer {state.token}"}
    client = TestClient(create_friend_app(state), base_url=f"http://127.0.0.1:{state.port}")

    document = _document(workspace)
    document["trust"]["agentSandbox"] = "same-repo"
    response = client.put(
        f"/api/workspaces/{workspace.id}/pipeline",
        headers=auth,
        json={"document": document, "hashes": _hashes(workspace)},
    )
    assert response.status_code == 200
    assert load_config_dict(workspace.config_path)["trust"]["agentSandbox"] == "same-repo"
