"""The pipeline routes: read, check, preview, save and their refusals."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any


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


def test_wire_workflow_is_refused_for_now(
    client: Any, auth: dict[str, str], workspace: Any
) -> None:
    document = _document(workspace)
    preview = client.post(
        _url(workspace, "/preview"),
        headers=auth,
        json={"document": document, "wireWorkflow": True},
    )
    save = client.put(
        _url(workspace),
        headers=auth,
        json={
            "document": document,
            "hashes": _hashes(workspace),
            "wireWorkflow": True,
        },
    )
    assert preview.status_code == 400
    assert preview.json()["error"]["code"] == "feature-unavailable"
    assert save.status_code == 400
    assert save.json()["error"]["code"] == "feature-unavailable"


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
