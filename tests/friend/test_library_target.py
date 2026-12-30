"""The ``library`` save target (D9)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest


def _save(client: Any, workspace: Any, auth: dict[str, str], document: dict[str, Any], **body: Any):
    return client.post(
        f"/api/workspaces/{workspace.id}/save",
        headers=auth,
        json={"document": document, "target": "library", **body},
    )


def test_the_target_stores_pipeline_keys_not_the_document(
    client: Any, workspace: Any, auth: dict[str, str], library_dir: Path
) -> None:
    from mergecraft.config.io import load_config_dict
    from mergecraft.config.yaml_unique import safe_load_unique
    from mergecraft.friend.library import pipeline_keys

    document = load_config_dict(workspace.config_path)
    assert "trust" in document
    response = _save(client, workspace, auth, document, name="two-eyes")
    assert response.status_code == 200, response.text
    stored = safe_load_unique((library_dir / "two-eyes.yaml").read_text(encoding="utf-8"))
    assert "trust" not in stored
    assert stored == pipeline_keys(document)


def test_an_existing_name_is_409_without_overwrite(
    client: Any, workspace: Any, auth: dict[str, str]
) -> None:
    from mergecraft.config.io import load_config_dict

    document = load_config_dict(workspace.config_path)
    first = _save(client, workspace, auth, document, name="two-eyes")
    assert first.status_code == 200, first.text
    assert (
        first.json()["hashes"] == client.get("/api/library/two-eyes", headers=auth).json()["hashes"]
    )
    second = _save(client, workspace, auth, document, name="two-eyes")
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "exists"
    loaded = client.get("/api/library/two-eyes", headers=auth).json()
    third = _save(
        client, workspace, auth, document, name="two-eyes", overwrite=True, hashes=loaded["hashes"]
    )
    assert third.status_code == 200, third.text


def test_a_save_without_a_name_is_refused(
    client: Any, workspace: Any, auth: dict[str, str]
) -> None:
    from mergecraft.config.io import load_config_dict

    document = load_config_dict(workspace.config_path)
    response = _save(client, workspace, auth, document)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "name-required"


@pytest.mark.parametrize("direct", [True, False])
def test_library_replacement_is_conditional(
    client: Any, workspace: Any, auth: dict[str, str], library_dir: Path, direct: bool
) -> None:
    from mergecraft.config.io import load_config_dict

    document = load_config_dict(workspace.config_path)
    assert _save(client, workspace, auth, document, name="team").status_code == 200
    path = library_dir / "team.yaml"
    versions = client.get("/api/library/team", headers=auth).json()["hashes"]
    changed = path.read_text() + "# changed\n"
    path.write_text(changed)
    body = {"overwrite": True, "hashes": versions}
    if direct:
        response = client.put(
            "/api/library/team", headers=auth, json={**body, "document": document}
        )
    else:
        response = _save(client, workspace, auth, document, name="team", **body)
    assert response.status_code == 409
    assert path.read_text() == changed
