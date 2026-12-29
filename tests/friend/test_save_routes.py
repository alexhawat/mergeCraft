"""Saving through the Git Data API and the clone target (D10-D15)."""

from __future__ import annotations

import copy
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from tests.friend.conftest import add_clone, git_repo_with_origin
from tests.friend.support_github import CONFIG_PATH, CONFIG_TEXT, WORKFLOW_PATH, WORKFLOW_TEXT

if TYPE_CHECKING:
    import pytest

TITLE = "chore(mergecraft): update review pipeline"


def _open(client: Any, auth: dict[str, str], full_name: str = "alex/sample") -> dict[str, Any]:
    response = client.post(f"/api/repos/{full_name}/open", headers=auth)
    assert response.status_code == 200, response.text
    return response.json()


def _document(client: Any, auth: dict[str, str], workspace_id: str) -> dict[str, Any]:
    response = client.get(f"/api/workspaces/{workspace_id}/pipeline", headers=auth)
    assert response.status_code == 200, response.text
    return response.json()


def _edited(document: dict[str, Any]) -> dict[str, Any]:
    changed = copy.deepcopy(document)
    changed["agents"]["reviewer"]["timeoutS"] = 700
    return changed


def _save(
    client: Any,
    auth: dict[str, str],
    workspace_id: str,
    document: dict[str, Any],
    target: str,
    *,
    hashes: dict[str, str] | None = None,
    **extra: Any,
) -> Any:
    if hashes is None:
        hashes = client.get(f"/api/workspaces/{workspace_id}/pipeline", headers=auth).json()[
            "hashes"
        ]
    body = {
        "document": document,
        "hashes": hashes,
        "wireWorkflow": False,
        "target": target,
        **extra,
    }
    return client.post(f"/api/workspaces/{workspace_id}/save", headers=auth, json=body)


def _branch_refs(github: Any, full_name: str = "alex/sample") -> dict[str, str]:
    return github.repo(full_name).branch_refs("mergecraft/friend-")


def test_pull_request_makes_one_branch_one_commit_one_pr(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.pipeline_repo("alex/sample")
    workspace = _open(client_with_github, auth)
    repo = github.repo("alex/sample")
    base = repo.head()
    document = _edited(_document(client_with_github, auth, workspace["id"])["document"])

    response = _save(client_with_github, auth, workspace["id"], document, "pull-request")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["target"] == "pull-request"

    refs = _branch_refs(github)
    assert len(refs) == 1
    branch, commit_sha = next(iter(refs.items()))
    assert body["url"] == repo.pulls[0]["html_url"]
    assert len(repo.pulls) == 1
    pull = repo.pulls[0]
    assert pull["title"] == TITLE
    assert pull["head"]["ref"] == branch
    assert pull["base"]["ref"] == "main"
    assert CONFIG_PATH in pull["body"]
    assert pull["body"].rstrip().endswith("Opened from mergecraft friend.")

    commit = repo.commits[commit_sha]
    assert [parent["sha"] for parent in commit["parents"]] == [base]
    base_tree = repo.trees[repo.commits[base]["tree"]["sha"]]
    new_tree = repo.trees[commit["tree"]["sha"]]
    changed = {
        path
        for path, entry in new_tree.items()
        if entry["sha"] != base_tree.get(path, {}).get("sha")
    }
    assert changed == {CONFIG_PATH}


def test_unchanged_file_is_not_in_the_tree(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.pipeline_repo("alex/sample")
    workspace = _open(client_with_github, auth)
    document = _edited(_document(client_with_github, auth, workspace["id"])["document"])
    assert (
        _save(client_with_github, auth, workspace["id"], document, "pull-request").status_code
        == 200
    )
    repo = github.repo("alex/sample")
    assert [item["path"] for item in repo.tree_requests[-1]["tree"]] == [CONFIG_PATH]


def test_commit_has_the_base_as_only_parent(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.pipeline_repo("alex/sample")
    workspace = _open(client_with_github, auth)
    repo = github.repo("alex/sample")
    base = repo.head()
    document = _edited(_document(client_with_github, auth, workspace["id"])["document"])
    assert (
        _save(client_with_github, auth, workspace["id"], document, "pull-request").status_code
        == 200
    )
    branch, commit_sha = next(iter(_branch_refs(github).items()))
    assert [parent["sha"] for parent in repo.commits[commit_sha]["parents"]] == [base]
    assert branch.startswith("mergecraft/friend-")


def test_stale_file_is_409_and_creates_nothing(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.pipeline_repo("alex/sample")
    workspace = _open(client_with_github, auth)
    repo = github.repo("alex/sample")
    document = _edited(_document(client_with_github, auth, workspace["id"])["document"])
    github.advance("alex/sample", CONFIG_PATH, CONFIG_TEXT + "\n# someone else\n")
    refs_before = dict(repo.refs)
    commits_before = repo.commits_on()
    pulls_before = len(repo.pulls)

    response = _save(client_with_github, auth, workspace["id"], document, "pull-request")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "stale"
    assert repo.refs == refs_before
    assert repo.commits_on() == commits_before
    assert len(repo.pulls) == pulls_before
    assert _branch_refs(github) == {}


def test_unrelated_push_rebases_onto_the_new_head(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.pipeline_repo("alex/sample")
    workspace = _open(client_with_github, auth)
    repo = github.repo("alex/sample")
    _document(client_with_github, auth, workspace["id"])
    new_head = github.advance("alex/sample", "docs/other.md", "unrelated\n")
    document = _edited(dict(_document(client_with_github, auth, workspace["id"])["document"]))
    assert (
        _save(client_with_github, auth, workspace["id"], document, "pull-request").status_code
        == 200
    )
    _branch, commit_sha = next(iter(_branch_refs(github).items()))
    assert [parent["sha"] for parent in repo.commits[commit_sha]["parents"]] == [new_head]


def test_existing_branch_with_same_tree_is_reused(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.pipeline_repo("alex/sample")
    workspace = _open(client_with_github, auth)
    repo = github.repo("alex/sample")
    document = _edited(_document(client_with_github, auth, workspace["id"])["document"])
    assert (
        _save(client_with_github, auth, workspace["id"], document, "pull-request").status_code
        == 200
    )
    commits_after_first = repo.commits_on()
    again = _save(client_with_github, auth, workspace["id"], document, "pull-request")
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "no-changes"
    assert repo.commits_on() == commits_after_first
    assert len(_branch_refs(github)) == 1
    assert len(repo.pulls) == 1


def test_existing_branch_with_other_tree_gets_a_suffix(
    client_with_github: Any,
    state_with_github: Any,
    github: Any,
    auth: dict[str, str],
) -> None:
    github.pipeline_repo("alex/sample")
    workspace = _open(client_with_github, auth)
    document = _edited(_document(client_with_github, auth, workspace["id"])["document"])
    assert (
        _save(client_with_github, auth, workspace["id"], document, "pull-request").status_code
        == 200
    )
    original = next(iter(_branch_refs(github)))
    github.advance("alex/sample", "docs/other.md", "unrelated\n")
    remote = state_with_github.workspace(workspace["id"])
    remote.config_path.write_text(CONFIG_TEXT, encoding="utf-8")
    response = _save(client_with_github, auth, workspace["id"], document, "pull-request")
    assert response.status_code == 200, response.text
    refs = _branch_refs(github)
    assert set(refs) == {original, f"{original}-2"}
    assert github.repo("alex/sample").pulls[-1]["head"]["ref"] == f"{original}-2"


def test_pr_failure_after_branch_names_the_branch(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.pipeline_repo("alex/sample")
    workspace = _open(client_with_github, auth)
    document = _edited(_document(client_with_github, auth, workspace["id"])["document"])
    github.fail("POST", "repos/alex/sample/pulls", 500, {"message": "boom"})
    response = _save(client_with_github, auth, workspace["id"], document, "pull-request")
    assert response.status_code == 502
    assert len(_branch_refs(github)) == 1
    assert next(iter(_branch_refs(github))) in response.json()["error"]["message"]


def test_commit_target_updates_the_default_ref_without_force(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.pipeline_repo("alex/sample")
    workspace = _open(client_with_github, auth)
    repo = github.repo("alex/sample")
    document = _edited(_document(client_with_github, auth, workspace["id"])["document"])
    response = _save(client_with_github, auth, workspace["id"], document, "commit")
    assert response.status_code == 200, response.text
    update = repo.ref_updates[-1]
    assert update["force"] is False
    assert repo.refs["main"] == update["sha"]
    assert response.json()["target"] == "commit"


def test_commit_refusal_is_returned_verbatim(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.pipeline_repo("alex/sample")
    workspace = _open(client_with_github, auth)
    document = _edited(_document(client_with_github, auth, workspace["id"])["document"])
    github.fail(
        "PATCH",
        "repos/alex/sample/git/refs/heads/main",
        422,
        {"message": "Update is not a fast forward"},
    )
    response = _save(client_with_github, auth, workspace["id"], document, "commit")
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "refused"
    assert error["message"] == "Update is not a fast forward"


def _clone(tmp_path: Path, config: str = CONFIG_TEXT, workflow: str = WORKFLOW_TEXT) -> Path:
    clone = git_repo_with_origin(tmp_path / "clone", "git@github.com:alex/sample.git")
    (clone / CONFIG_PATH).parent.mkdir(parents=True, exist_ok=True)
    (clone / CONFIG_PATH).write_text(config, encoding="utf-8")
    (clone / WORKFLOW_PATH).parent.mkdir(parents=True, exist_ok=True)
    (clone / WORKFLOW_PATH).write_text(workflow, encoding="utf-8")
    return clone


def test_clone_target_writes_only_the_working_tree(
    client_with_github: Any,
    state_with_github: Any,
    github: Any,
    auth: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    github.pipeline_repo("alex/sample")
    workspace = _open(client_with_github, auth)
    clone = _clone(tmp_path)
    from mergecraft.friend.workspaces import local_workspace

    clone_workspace = local_workspace(clone)
    assert clone_workspace is not None
    add_clone(state_with_github, "alex/sample", clone_workspace)
    document = _edited(_document(client_with_github, auth, workspace["id"])["document"])

    argv_seen: list[list[str]] = []
    real_run = subprocess.run
    mutating = {"add", "checkout", "commit", "merge", "push", "rebase", "reset", "update-ref"}

    def recording(argv: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(argv, list):
            argv_seen.append(list(argv))
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", recording)
    writes_before = [call for call in github.calls if call[0] != "GET"]
    response = _save(client_with_github, auth, workspace["id"], document, "clone")
    assert response.status_code == 200, response.text
    assert response.json()["path"] == str(clone.resolve())
    assert yaml.safe_load((clone / CONFIG_PATH).read_text(encoding="utf-8")) == document
    assert [call for call in github.calls if call[0] != "GET"] == writes_before
    git_calls = [argv for argv in argv_seen if argv and argv[0] == "git"]
    assert [argv for argv in git_calls if len(argv) > 1 and argv[1] in mutating] == []


def test_clone_that_differs_is_409(
    client_with_github: Any,
    state_with_github: Any,
    github: Any,
    auth: dict[str, str],
    tmp_path: Path,
) -> None:
    github.pipeline_repo("alex/sample")
    workspace = _open(client_with_github, auth)
    clone = _clone(tmp_path, config=CONFIG_TEXT + "\n# local change\n")
    from mergecraft.friend.workspaces import local_workspace

    clone_workspace = local_workspace(clone)
    assert clone_workspace is not None
    add_clone(state_with_github, "alex/sample", clone_workspace)
    document = _edited(_document(client_with_github, auth, workspace["id"])["document"])
    before = (clone / CONFIG_PATH).read_text(encoding="utf-8")
    response = _save(client_with_github, auth, workspace["id"], document, "clone")
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "clone-differs"
    assert "config" in error["message"]
    assert (clone / CONFIG_PATH).read_text(encoding="utf-8") == before


def test_clone_target_on_the_local_workspace(
    client: Any, auth: dict[str, str], friend_repo: Path
) -> None:
    document = yaml.safe_load(CONFIG_TEXT)
    (friend_repo / CONFIG_PATH).write_text(CONFIG_TEXT, encoding="utf-8")
    response = _save(client, auth, "local", document, "clone")
    assert response.status_code == 200, response.text
    assert response.json()["target"] == "clone"


def test_document_with_errors_is_422_and_calls_nothing(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.pipeline_repo("alex/sample")
    workspace = _open(client_with_github, auth)
    calls_before = list(github.calls)
    response = _save(
        client_with_github,
        auth,
        workspace["id"],
        {"models": "not-a-list"},
        "pull-request",
    )
    assert response.status_code == 422
    assert response.json()["issues"]
    assert github.calls == calls_before


def test_saved_files_equal_the_preview(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.pipeline_repo("alex/sample")
    workspace = _open(client_with_github, auth)
    document = _edited(_document(client_with_github, auth, workspace["id"])["document"])
    preview = client_with_github.post(
        f"/api/workspaces/{workspace['id']}/pipeline/preview",
        headers=auth,
        json={"document": document},
    ).json()
    after = next(item["after"] for item in preview["files"] if item["path"] == CONFIG_PATH)
    assert (
        _save(client_with_github, auth, workspace["id"], document, "pull-request").status_code
        == 200
    )
    repo = github.repo("alex/sample")
    _branch, commit_sha = next(iter(_branch_refs(github).items()))
    blob_sha = repo.file_sha_at(commit_sha, CONFIG_PATH)
    assert repo.blobs[blob_sha] == after


def test_scaffolded_repository_saves_both_files_in_one_commit(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.add_repo("alex/fresh", files={})
    workspace = _open(client_with_github, auth, "alex/fresh")
    document = client_with_github.post(
        f"/api/workspaces/{workspace['id']}/scaffold",
        headers=auth,
        json={"template": "default"},
    ).json()["document"]
    response = _save(client_with_github, auth, workspace["id"], document, "pull-request")
    assert response.status_code == 200, response.text
    repo = github.repo("alex/fresh")
    _branch, commit_sha = next(iter(repo.branch_refs("mergecraft/friend-").items()))
    tree = repo.trees[repo.commits[commit_sha]["tree"]["sha"]]
    assert set(tree) == {CONFIG_PATH, WORKFLOW_PATH}
    assert len(repo.pulls) == 1


def test_wire_workflow_refuses_an_unregistered_provider(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    """The fixture roster names anthropic, but its config registers no provider."""
    github.pipeline_repo("alex/sample")
    workspace = _open(client_with_github, auth)
    document = _edited(_document(client_with_github, auth, workspace["id"])["document"])
    before = [call for call in github.calls if call[0] != "GET"]
    response = _save(
        client_with_github,
        auth,
        workspace["id"],
        document,
        "pull-request",
        wireWorkflow=True,
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid-document"
    assert any("not registered" in item["message"] for item in response.json()["issues"])
    assert [call for call in github.calls if call[0] != "GET"] == before


def test_clone_save_of_an_unscaffolded_repository_writes_both_files(
    client_with_github: Any,
    state_with_github: Any,
    github: Any,
    auth: dict[str, str],
    tmp_path: Path,
) -> None:
    github.add_repo("alex/fresh", files={})
    workspace = _open(client_with_github, auth, "alex/fresh")
    document = client_with_github.post(
        f"/api/workspaces/{workspace['id']}/scaffold",
        headers=auth,
        json={"template": "default"},
    ).json()["document"]
    clone = git_repo_with_origin(tmp_path / "clone", "git@github.com:alex/fresh.git")
    from mergecraft.friend.workspaces import local_workspace

    clone_workspace = local_workspace(clone)
    assert clone_workspace is not None
    add_clone(state_with_github, "alex/fresh", clone_workspace)

    response = _save(client_with_github, auth, workspace["id"], document, "clone")
    assert response.status_code == 200, response.text
    assert (clone / CONFIG_PATH).is_file()
    assert (clone / WORKFLOW_PATH).is_file()
    preview = client_with_github.post(
        f"/api/workspaces/{workspace['id']}/pipeline/preview",
        headers=auth,
        json={"document": document},
    ).json()
    files = {entry["path"]: entry for entry in preview["files"]}
    assert files[WORKFLOW_PATH]["before"] == files[WORKFLOW_PATH]["after"]


def test_local_save_with_a_stale_hash_is_409_and_writes_nothing(
    client: Any, auth: dict[str, str], friend_repo: Path
) -> None:
    (friend_repo / CONFIG_PATH).write_text(CONFIG_TEXT, encoding="utf-8")
    pipelined = client.get("/api/workspaces/local/pipeline", headers=auth).json()
    stale_hashes = dict(pipelined["hashes"])
    (friend_repo / CONFIG_PATH).write_text(CONFIG_TEXT + "\n# changed on disk\n", encoding="utf-8")
    before = (friend_repo / CONFIG_PATH).read_text(encoding="utf-8")
    response = _save(
        client,
        auth,
        "local",
        yaml.safe_load(CONFIG_TEXT),
        "clone",
        hashes=stale_hashes,
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "stale"
    assert (friend_repo / CONFIG_PATH).read_text(encoding="utf-8") == before


def test_github_error_during_the_stale_check_is_502(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.pipeline_repo("alex/sample")
    workspace = _open(client_with_github, auth)
    document = _edited(_document(client_with_github, auth, workspace["id"])["document"])
    github.fail(
        "GET",
        "repos/alex/sample/contents/.mergecraft/config.yaml",
        500,
        {"message": "server error"},
    )
    response = _save(client_with_github, auth, workspace["id"], document, "pull-request")
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "github-error"


def test_a_second_clone_save_of_the_same_document_succeeds(
    client_with_github: Any,
    state_with_github: Any,
    github: Any,
    auth: dict[str, str],
    tmp_path: Path,
) -> None:
    github.add_repo("alex/fresh", files={})
    workspace = _open(client_with_github, auth, "alex/fresh")
    document = client_with_github.post(
        f"/api/workspaces/{workspace['id']}/scaffold",
        headers=auth,
        json={"template": "default"},
    ).json()["document"]
    clone = git_repo_with_origin(tmp_path / "clone", "git@github.com:alex/fresh.git")
    from mergecraft.friend.workspaces import local_workspace

    clone_workspace = local_workspace(clone)
    assert clone_workspace is not None
    add_clone(state_with_github, "alex/fresh", clone_workspace)

    first = _save(client_with_github, auth, workspace["id"], document, "clone")
    assert first.status_code == 200, first.text
    second = _save(
        client_with_github,
        auth,
        workspace["id"],
        document,
        "clone",
        hashes=first.json()["hashes"],
    )
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "no-changes"


def test_unchanged_document_is_refused_before_it_writes(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.pipeline_repo("alex/sample")
    workspace = _open(client_with_github, auth)
    document = _edited(_document(client_with_github, auth, workspace["id"])["document"])
    first = _save(client_with_github, auth, workspace["id"], document, "commit")
    assert first.status_code == 200, first.text
    repo = github.repo("alex/sample")
    commits_before = repo.commits_on()
    refs_before = dict(repo.refs)
    response = _save(client_with_github, auth, workspace["id"], document, "commit")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "no-changes"
    assert repo.commits_on() == commits_before
    assert repo.refs == refs_before
    assert repo.pulls == []


def test_a_commit_save_updates_the_workspace_document(
    client_with_github: Any, github: Any, auth: dict[str, str]
) -> None:
    github.pipeline_repo("alex/sample")
    workspace = _open(client_with_github, auth)
    document = _edited(_document(client_with_github, auth, workspace["id"])["document"])
    assert _save(client_with_github, auth, workspace["id"], document, "commit").status_code == 200
    refreshed = _document(client_with_github, auth, workspace["id"])["document"]
    assert refreshed["agents"]["reviewer"]["timeoutS"] == 700
    preview = client_with_github.post(
        f"/api/workspaces/{workspace['id']}/pipeline/preview",
        headers=auth,
        json={"document": refreshed},
    ).json()
    files = {entry["path"]: entry for entry in preview["files"]}
    checked_entries = list(files.values())
    assert checked_entries
    assert all(entry["before"] == entry["after"] for entry in checked_entries)


def test_a_reused_branch_returns_the_existing_pull_request(
    client_with_github: Any,
    state_with_github: Any,
    github: Any,
    auth: dict[str, str],
) -> None:
    github.pipeline_repo("alex/sample")
    workspace = _open(client_with_github, auth)
    document = _edited(_document(client_with_github, auth, workspace["id"])["document"])
    first = _save(client_with_github, auth, workspace["id"], document, "pull-request")
    assert first.status_code == 200, first.text
    repo = github.repo("alex/sample")
    commits_after_first = repo.commits_on()
    remote = state_with_github.workspace(workspace["id"])
    remote.config_path.write_text(CONFIG_TEXT, encoding="utf-8")
    second = _save(client_with_github, auth, workspace["id"], document, "pull-request")
    assert second.status_code == 200, second.text
    assert second.json()["url"] == first.json()["url"]
    assert len(repo.pulls) == 1
    assert repo.commits_on() == commits_after_first
    assert len(_branch_refs(github)) == 1


def test_empty_read_versions_cannot_authorize_local_write(
    client: Any, auth: dict[str, str], friend_repo: Path
) -> None:
    path = friend_repo / ".mergecraft/config.yaml"
    before = path.read_bytes()
    document = client.get("/api/workspaces/local/pipeline", headers=auth).json()["document"]
    document["agents"]["reviewer"]["required"] = False
    response = _save(client, auth, "local", document, "clone", hashes={})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "stale"
    assert path.read_bytes() == before
