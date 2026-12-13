"""The save-target registry and its availability rules (D9, D13, D14, D17)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tests.friend.conftest import add_clone, git_repo_with_origin


def _open(client: Any, auth: dict[str, str], full_name: str = "alex/sample") -> str:
    response = client.post(f"/api/repos/{full_name}/open", headers=auth)
    assert response.status_code == 200, response.text
    return str(response.json()["id"])


def _targets(client: Any, auth: dict[str, str], workspace_id: str) -> list[dict[str, Any]]:
    response = client.get(f"/api/workspaces/{workspace_id}/targets", headers=auth)
    assert response.status_code == 200, response.text
    body = response.json()
    assert isinstance(body, list)
    return body


def _by_name(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(row["target"]): row for row in rows}


def test_registry_order() -> None:
    from mergecraft.friend.targets import TARGETS

    assert tuple(target.name for target in TARGETS) == (
        "pull-request",
        "commit",
        "clone",
        "library",
    )


def test_github_targets_need_push_access(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.pipeline_repo("alex/readonly", can_push=False)
    rows = _by_name(
        _targets(client_with_github, auth, _open(client_with_github, auth, "alex/readonly"))
    )
    for name in ("pull-request", "commit"):
        assert rows[name]["available"] is False
        assert "push" in rows[name]["reason"]


def test_archived_repository_hides_the_github_targets(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.pipeline_repo("alex/archived", archived=True)
    rows = _by_name(
        _targets(client_with_github, auth, _open(client_with_github, auth, "alex/archived"))
    )
    for name in ("pull-request", "commit"):
        assert rows[name]["available"] is False
        assert "archived" in rows[name]["reason"]


def test_without_github_only_the_clone_target_is_offered(client: Any, auth: dict[str, str]) -> None:
    rows = _by_name(_targets(client, auth, "local"))
    assert rows["pull-request"]["available"] is False
    assert "gh auth login" in rows["pull-request"]["reason"]
    assert rows["commit"]["available"] is False
    assert "gh auth login" in rows["commit"]["reason"]
    assert rows["clone"]["available"] is True


def test_commit_is_unavailable_under_a_pull_request_rule(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.pipeline_repo("alex/protected", rules=[{"type": "pull_request", "id": 1}])
    rows = _by_name(
        _targets(client_with_github, auth, _open(client_with_github, auth, "alex/protected"))
    )
    assert rows["pull-request"]["available"] is True
    assert rows["commit"]["available"] is False
    assert "requires a pull request" in rows["commit"]["reason"]


def test_commit_may_be_refused_when_rules_cannot_be_read(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.pipeline_repo("alex/rules-error", rules_status=500)
    rows = _by_name(
        _targets(client_with_github, auth, _open(client_with_github, auth, "alex/rules-error"))
    )
    assert rows["commit"]["available"] is True
    assert rows["commit"]["reason"] == "may be refused by branch rules"


def test_clone_is_available_only_with_a_known_clone(
    client_with_github: Any,
    state_with_github: Any,
    github: Any,
    auth: dict[str, str],
    tmp_path: Path,
) -> None:
    github.pipeline_repo("alex/sample")
    workspace_id = _open(client_with_github, auth)
    before = _by_name(_targets(client_with_github, auth, workspace_id))
    assert before["clone"]["available"] is False
    assert "clone" in before["clone"]["reason"]

    from mergecraft.friend.workspaces import local_workspace

    clone = local_workspace(
        git_repo_with_origin(tmp_path / "clone", "git@github.com:alex/sample.git")
    )
    assert clone is not None
    add_clone(state_with_github, "alex/sample", clone)
    after = _by_name(_targets(client_with_github, auth, workspace_id))
    assert after["clone"]["available"] is True


def test_a_scanned_clone_workspace_offers_only_the_clone_target(
    client_with_github: Any,
    state_with_github: Any,
    github: Any,
    auth: dict[str, str],
    tmp_path: Path,
) -> None:
    from mergecraft.friend.clones import scan_clones

    github.pipeline_repo("alex/sample")
    repos = tmp_path / "repos"
    repos.mkdir()
    git_repo_with_origin(repos / "clone", "git@github.com:alex/sample.git")
    clone = scan_clones(tmp_path / "nowhere", [repos])[0]
    state_with_github.add_workspace(clone)
    rows = _by_name(_targets(client_with_github, auth, clone.id))
    assert rows["pull-request"]["available"] is False
    assert rows["commit"]["available"] is False
    assert rows["clone"]["available"] is True
