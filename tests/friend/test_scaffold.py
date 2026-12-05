"""Scaffolding from the ``init`` templates (D7, D8)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.friend.support_github import CONFIG_PATH, WORKFLOW_PATH

ENV = {"COLUMNS": "200", "NO_COLOR": "1", "TERM": "dumb"}


def _open(client: Any, auth: dict[str, str], full_name: str) -> dict[str, Any]:
    response = client.post(f"/api/repos/{full_name}/open", headers=auth)
    assert response.status_code == 200, response.text
    return response.json()


def test_scaffold_returns_the_init_document_and_previews_both_files(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    from mergecraft.cli.init_cmd import config_template, workflow_template

    github.add_repo("alex/fresh", files={})
    workspace = _open(client_with_github, auth, "alex/fresh")
    response = client_with_github.post(
        f"/api/workspaces/{workspace['id']}/scaffold",
        headers=auth,
        json={"template": "default"},
    )
    assert response.status_code == 200, response.text
    document = response.json()["document"]
    assert document == yaml.safe_load(config_template())

    preview = client_with_github.post(
        f"/api/workspaces/{workspace['id']}/pipeline/preview",
        headers=auth,
        json={"document": document},
    )
    assert preview.status_code == 200
    files = {entry["path"]: entry for entry in preview.json()["files"]}
    config_file = files[".mergecraft/config.yaml"]
    workflow_file = files[".github/workflows/mergecraft.yml"]
    assert config_file["before"] == ""
    assert config_file["after"]
    assert yaml.safe_load(config_file["after"]) == yaml.safe_load(config_template())
    assert workflow_file["before"] == ""
    assert workflow_file["after"] == workflow_template()


def test_scaffold_on_a_workspace_with_a_config_is_409(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.pipeline_repo("alex/sample")
    workspace = _open(client_with_github, auth, "alex/sample")
    response = client_with_github.post(
        f"/api/workspaces/{workspace['id']}/scaffold",
        headers=auth,
        json={"template": "default"},
    )
    assert response.status_code == 409


def test_an_unknown_template_is_404(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.add_repo("alex/fresh", files={})
    workspace = _open(client_with_github, auth, "alex/fresh")
    response = client_with_github.post(
        f"/api/workspaces/{workspace['id']}/scaffold",
        headers=auth,
        json={"template": "library"},
    )
    assert response.status_code == 404


def test_nothing_is_written_until_a_save(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    from mergecraft.cli.init_cmd import config_template

    github.add_repo("alex/fresh", files={})
    workspace = _open(client_with_github, auth, "alex/fresh")
    document = client_with_github.post(
        f"/api/workspaces/{workspace['id']}/scaffold",
        headers=auth,
        json={"template": "default"},
    ).json()["document"]
    assert document == yaml.safe_load(config_template())
    writes = [call for call in github.calls if call[0] != "GET"]
    assert writes == []
    remote = client_with_github.get(
        f"/api/workspaces/{workspace['id']}/pipeline", headers=auth
    ).json()
    assert remote["document"] == {}


def test_init_templates_are_public_and_unchanged(tmp_path: Path, monkeypatch: Any) -> None:
    from typer.testing import CliRunner

    from mergecraft.cli import init_cmd
    from mergecraft.cli.app import app

    assert hasattr(init_cmd, "config_template")
    assert hasattr(init_cmd, "workflow_template")
    assert not hasattr(init_cmd, "_config_template")
    assert not hasattr(init_cmd, "_workflow_template")

    repo = tmp_path / "scaffold"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    monkeypatch.chdir(repo)
    result = CliRunner().invoke(app, ["init"], env=ENV)
    assert result.exit_code == 0, result.stdout + result.stderr

    written = (repo / CONFIG_PATH).read_text(encoding="utf-8")
    assert written.startswith(init_cmd.config_template())
    assert (repo / WORKFLOW_PATH).read_text(encoding="utf-8") == init_cmd.workflow_template()


@pytest.mark.xfail(reason="green after W2", strict=True)
@pytest.mark.parametrize(
    "template",
    ["single-reviewer", "primary-backup", "two-reviewers", "reviewer-security-lens"],
)
def test_scaffold_from_a_starter_template_passes_the_check(
    client_with_github: Any, github: Any, auth: dict[str, str], template: str
) -> None:
    github.add_repo(f"alex/{template}", files={})
    workspace = _open(client_with_github, auth, f"alex/{template}")
    response = client_with_github.post(
        f"/api/workspaces/{workspace['id']}/scaffold",
        headers=auth,
        json={"template": template},
    )
    assert response.status_code == 200, response.text
    document = response.json()["document"]
    assert document["agents"]
    checked = client_with_github.post(
        f"/api/workspaces/{workspace['id']}/pipeline/check",
        headers=auth,
        json={"document": document},
    )
    assert checked.status_code == 200, checked.text
    errors = [item for item in checked.json()["issues"] if item["severity"] == "error"]
    assert errors == []


def test_default_scaffold_is_still_the_init_document(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    from mergecraft.cli.init_cmd import config_template

    github.add_repo("alex/plain", files={})
    workspace = _open(client_with_github, auth, "alex/plain")
    response = client_with_github.post(
        f"/api/workspaces/{workspace['id']}/scaffold",
        headers=auth,
        json={"template": "default"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["document"] == yaml.safe_load(config_template())
