"""The run manager: argv, environment, trust refusal, diff choice and limits."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.friend import support_child
from tests.friend.conftest import PORT, TOKEN, build_client

SUPPORT_CHILD = Path(__file__).with_name("support_child.py")

TRUST_ALTERNATIVES: dict[str, Any] = {
    "selfReview": "full",
    "agentSandbox": "never",
}
FORBIDDEN_TRUST_WORDS = ("trust", "sandbox", "selfreview", "tier")


def _document(friend_repo: Path) -> dict[str, Any]:
    from mergecraft.config.io import load_config_dict

    return load_config_dict(friend_repo / ".mergecraft" / "config.yaml")


def _state(
    workspaces: tuple[Any, ...],
    *,
    runs: Any,
) -> Any:
    from mergecraft.friend.state import FriendState
    from tests.friend.support_github import UnavailableGitHub

    return FriendState(
        token=TOKEN,
        port=PORT,
        workspaces=workspaces,
        github=UnavailableGitHub(),
        runs=runs,
    )


def _manager(**kwargs: Any) -> Any:
    from mergecraft.friend.runs import RunManager

    return RunManager(argv_prefix=support_child.argv_prefix(), **kwargs)


def _workspace(friend_repo: Path) -> Any:
    from mergecraft.friend.workspaces import local_workspace

    workspace = local_workspace(friend_repo)
    assert workspace is not None
    return workspace


def _client(friend_repo: Path, *, runs: Any | None = None, **manager_kwargs: Any) -> Any:
    manager = runs if runs is not None else _manager(**manager_kwargs)
    return build_client(_state((_workspace(friend_repo),), runs=manager))


def _runs_url(workspace_id: str) -> str:
    return f"/api/workspaces/{workspace_id}/runs"


def _post(client: Any, auth: dict[str, str], workspace_id: str, **body: Any) -> Any:
    return client.post(_runs_url(workspace_id), headers=auth, json=body)


def _dry_run_body(document: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"mode": "dry-run", "document": document, **extra}


def _review_body(document: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"mode": "review", "confirm": True, "document": document, **extra}


def _events(client: Any, auth: dict[str, str], run_id: str) -> list[dict[str, Any]]:
    response = client.get(f"/api/runs/{run_id}/events", headers=auth)
    assert response.status_code == 200
    return support_child.parse_events(response.text)


def _start(client: Any, auth: dict[str, str], workspace_id: str, body: dict[str, Any]) -> Any:
    response = _post(client, auth, workspace_id, **body)
    assert response.status_code == 200, response.text
    return response


def _record(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _commit(repo: Path) -> None:
    """Give the fixture repository a commit so a branch can point at one."""
    subprocess.run(
        [
            "git",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "user.name=Test",
            "commit",
            "--allow-empty",
            "-q",
            "-m",
            "base",
        ],
        cwd=repo,
        check=True,
    )


def test_argv_for_dry_run(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = support_child.install_spec(monkeypatch, tmp_path)
    workspace = _workspace(friend_repo)
    with _client(friend_repo) as client:
        run = _start(client, auth, workspace.id, _dry_run_body(_document(friend_repo)))
        events = _events(client, auth, run.json()["id"])
    assert events[-1] == {"exit": 0}
    argv = _record(record)["argv"]
    assert argv == ["review", "--cwd", str(friend_repo.resolve()), "--dry-run"]


def test_review_mode_has_no_dry_run_flag_and_needs_confirm(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = support_child.install_spec(monkeypatch, tmp_path)
    workspace = _workspace(friend_repo)
    document = _document(friend_repo)
    with _client(friend_repo) as client:
        refused = _post(client, auth, workspace.id, mode="review", document=document)
        assert refused.status_code == 400
        assert refused.json()["error"]["code"] == "confirm-required"
        assert not record.exists()
        run = _start(client, auth, workspace.id, _review_body(document))
        assert _events(client, auth, run.json()["id"])[-1] == {"exit": 0}
    argv = _record(record)["argv"]
    assert "--dry-run" not in argv
    assert argv[:4] == ["review", "--cwd", str(friend_repo.resolve())]


def test_review_mode_with_an_unsaved_document_is_409_and_starts_nothing(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = support_child.install_spec(monkeypatch, tmp_path)
    workspace = _workspace(friend_repo)
    document = _document(friend_repo)
    document["trust"]["agentSandbox"] = "never"
    with _client(friend_repo) as client:
        response = _post(client, auth, workspace.id, **_review_body(document))
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "save-first"
        assert not record.exists()


def test_review_mode_with_the_saved_document_runs(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = support_child.install_spec(monkeypatch, tmp_path)
    workspace = _workspace(friend_repo)
    with _client(friend_repo) as client:
        run = _start(client, auth, workspace.id, _review_body(_document(friend_repo)))
        assert _events(client, auth, run.json()["id"])[-1] == {"exit": 0}
    assert _record(record)["argv"][0] == "review"


def test_review_child_gets_no_config_override(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = support_child.install_spec(monkeypatch, tmp_path)
    workspace = _workspace(friend_repo)
    with _client(friend_repo) as client:
        run = _start(client, auth, workspace.id, _review_body(_document(friend_repo)))
        _events(client, auth, run.json()["id"])
    child = _record(record)
    assert "MERGECRAFT_CONFIG" not in child["env"]
    checked_arguments = list(child["argv"])
    assert checked_arguments
    assert not any("config" in argument for argument in checked_arguments)


def test_child_environment_adds_only_no_color_and_columns(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import os

    record = support_child.install_spec(monkeypatch, tmp_path)
    expected = {**os.environ, "NO_COLOR": "1", "COLUMNS": "120"}
    workspace = _workspace(friend_repo)
    with _client(friend_repo) as client:
        run = _start(client, auth, workspace.id, _review_body(_document(friend_repo)))
        _events(client, auth, run.json()["id"])
    assert _record(record)["env"] == expected


@pytest.mark.parametrize("key", sorted(TRUST_ALTERNATIVES))
def test_each_trust_key_alone_blocks_a_real_review(
    key: str,
    friend_repo: Path,
    auth: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    record = support_child.install_spec(monkeypatch, tmp_path)
    workspace = _workspace(friend_repo)
    document = _document(friend_repo)
    assert key in document["trust"]
    document["trust"][key] = TRUST_ALTERNATIVES[key]
    with _client(friend_repo) as client:
        response = _post(client, auth, workspace.id, **_review_body(document))
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "save-first"
        assert not record.exists()


def test_refusal_does_not_depend_on_other_edits(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = support_child.install_spec(monkeypatch, tmp_path)
    workspace = _workspace(friend_repo)

    def renamed(document: dict[str, Any]) -> dict[str, Any]:
        document["agents"]["reviewerRenamed"] = document["agents"].pop("reviewer2")
        return document

    with _client(friend_repo) as client:
        trust_and_roster = renamed(_document(friend_repo))
        trust_and_roster["trust"]["agentSandbox"] = "never"
        first = _post(client, auth, workspace.id, **_review_body(trust_and_roster))
        assert first.status_code == 409
        assert first.json()["error"]["code"] == "save-first"
        roster_only = _post(
            client, auth, workspace.id, **_review_body(renamed(_document(friend_repo)))
        )
        assert roster_only.status_code == 409
        assert roster_only.json()["error"]["code"] == "save-first"
        assert not record.exists()


def test_matching_document_starts_a_review_with_nothing_trust_related(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import os

    record = support_child.install_spec(monkeypatch, tmp_path)
    workspace = _workspace(friend_repo)
    document = dict(reversed(list(_document(friend_repo).items())))
    with _client(friend_repo) as client:
        run = _start(client, auth, workspace.id, _review_body(document))
        assert _events(client, auth, run.json()["id"])[-1] == {"exit": 0}
    child = _record(record)
    assert child["env"]["NO_COLOR"] == "1"
    assert child["env"]["COLUMNS"] == "120"
    added = set(child["env"]) - set(os.environ)
    assert added <= {"NO_COLOR", "COLUMNS"}
    offending = [
        name for name in added if any(word in name.lower() for word in FORBIDDEN_TRUST_WORDS)
    ]
    offending.extend(
        argument
        for argument in child["argv"]
        if any(word in argument.lower() for word in FORBIDDEN_TRUST_WORDS)
    )
    assert offending == []


def test_comparison_is_on_parsed_values_not_text(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    support_child.install_spec(monkeypatch, tmp_path)
    workspace = _workspace(friend_repo)
    text = (friend_repo / ".mergecraft" / "config.yaml").read_text(encoding="utf-8")
    assert "# Pipeline for the fixture repository" in text
    with _client(friend_repo) as client:
        run = _start(client, auth, workspace.id, _review_body(_document(friend_repo)))
        assert _events(client, auth, run.json()["id"])[-1] == {"exit": 0}


def test_environment_adds_no_color_and_columns(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import os

    record = support_child.install_spec(monkeypatch, tmp_path)
    workspace = _workspace(friend_repo)
    with _client(friend_repo) as client:
        run = _start(client, auth, workspace.id, _dry_run_body(_document(friend_repo)))
        _events(client, auth, run.json()["id"])
    assert _record(record)["env"] == {**os.environ, "NO_COLOR": "1", "COLUMNS": "120"}


def test_stdin_is_closed(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = support_child.install_spec(monkeypatch, tmp_path)
    workspace = _workspace(friend_repo)
    with _client(friend_repo) as client:
        run = _start(client, auth, workspace.id, _dry_run_body(_document(friend_repo)))
        _events(client, auth, run.json()["id"])
    assert _record(record)["stdin"] == ""


def test_cwd_is_the_workspace_root(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = support_child.install_spec(monkeypatch, tmp_path)
    workspace = _workspace(friend_repo)
    with _client(friend_repo) as client:
        run = _start(client, auth, workspace.id, _dry_run_body(_document(friend_repo)))
        _events(client, auth, run.json()["id"])
    assert _record(record)["cwd"] == str(friend_repo.resolve())


def test_worktree_diff_adds_no_option(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = support_child.install_spec(monkeypatch, tmp_path)
    workspace = _workspace(friend_repo)
    with _client(friend_repo) as client:
        run = _start(
            client,
            auth,
            workspace.id,
            _dry_run_body(_document(friend_repo), diff={"kind": "worktree"}),
        )
        _events(client, auth, run.json()["id"])
    assert _record(record)["argv"] == [
        "review",
        "--cwd",
        str(friend_repo.resolve()),
        "--dry-run",
    ]


def test_known_branch_adds_base(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _commit(friend_repo)
    subprocess.run(["git", "branch", "topic"], cwd=friend_repo, check=True)
    record = support_child.install_spec(monkeypatch, tmp_path)
    workspace = _workspace(friend_repo)
    with _client(friend_repo) as client:
        run = _start(
            client,
            auth,
            workspace.id,
            _dry_run_body(_document(friend_repo), diff={"kind": "branch", "base": "topic"}),
        )
        _events(client, auth, run.json()["id"])
    assert _record(record)["argv"][-2:] == ["--base", "topic"]


@pytest.mark.parametrize("base", ["does-not-exist", "-rf", "topic branch"])
def test_unknown_or_unsafe_branch_is_400_and_starts_nothing(
    base: str,
    friend_repo: Path,
    auth: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _commit(friend_repo)
    subprocess.run(["git", "branch", "topic"], cwd=friend_repo, check=True)
    record = support_child.install_spec(monkeypatch, tmp_path)
    workspace = _workspace(friend_repo)
    with _client(friend_repo) as client:
        response = _post(
            client,
            auth,
            workspace.id,
            **_dry_run_body(_document(friend_repo), diff={"kind": "branch", "base": base}),
        )
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "bad-diff"
        assert not record.exists()


def test_patch_is_written_to_a_temp_file_and_removed(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = support_child.install_spec(monkeypatch, tmp_path)
    workspace = _workspace(friend_repo)
    patch = "diff --git a/README.md b/README.md\n--- a/README.md\n+++ b/README.md\n"
    with _client(friend_repo) as client:
        run = _start(
            client,
            auth,
            workspace.id,
            _dry_run_body(_document(friend_repo), diff={"kind": "patch", "text": patch}),
        )
        assert _events(client, auth, run.json()["id"])[-1] == {"exit": 0}
    argv = _record(record)["argv"]
    assert "--diff" in argv
    patch_path = Path(argv[argv.index("--diff") + 1])
    assert not patch_path.exists()


def test_oversize_patch_is_413(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    register = support_child.install_spec(monkeypatch, tmp_path)
    workspace = _workspace(friend_repo)
    body = _dry_run_body(
        _document(friend_repo),
        diff={"kind": "patch", "text": "x" * (1024 * 1024 + 1)},
    )
    with _client(friend_repo) as client:
        response = _post(client, auth, workspace.id, **body)
        assert response.status_code == 413
        assert not register.exists()


def test_unsaved_document_reaches_the_child_through_a_temp_file_and_the_tree_is_untouched(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import yaml

    record = support_child.install_spec(monkeypatch, tmp_path)
    workspace = _workspace(friend_repo)
    document = _document(friend_repo)
    document["agents"]["reviewerRenamed"] = document["agents"].pop("reviewer2")
    before = subprocess.run(
        ["git", "status", "--short"], cwd=friend_repo, capture_output=True, text=True, check=True
    ).stdout
    with _client(friend_repo) as client:
        run = _start(client, auth, workspace.id, _dry_run_body(document))
        assert _events(client, auth, run.json()["id"])[-1] == {"exit": 0}
        child = _record(record)
        named = Path(child["env"]["MERGECRAFT_CONFIG"])
        assert named.is_file()
        assert yaml.safe_load(named.read_text(encoding="utf-8")) == document
    after = subprocess.run(
        ["git", "status", "--short"], cwd=friend_repo, capture_output=True, text=True, check=True
    ).stdout
    assert after == before


def test_second_start_is_409_busy(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    support_child.install_spec(monkeypatch, tmp_path, sleep=30)
    workspace = _workspace(friend_repo)
    with _client(friend_repo) as client:
        first = _start(client, auth, workspace.id, _dry_run_body(_document(friend_repo)))
        first_id = first.json()["id"]
        second = _post(client, auth, workspace.id, **_dry_run_body(_document(friend_repo)))
        assert second.status_code == 409
        assert second.json()["error"]["code"] == "busy"
        assert second.json()["error"]["id"] == first_id
        stopped = client.delete(f"/api/runs/{first_id}", headers=auth)
        assert stopped.status_code == 200
        assert _events(client, auth, first_id)[-1] == {"exit": None, "reason": "stopped"}


def test_remote_workspace_is_409_needs_clone(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from mergecraft.friend.workspaces import Workspace

    record = support_child.install_spec(monkeypatch, tmp_path)
    remote = Workspace(
        id="remote-0",
        kind="remote",
        root=tmp_path,
        repo="owner/repo",
        label="owner/repo",
        writable=False,
    )
    manager = _manager()
    with build_client(_state((_workspace(friend_repo), remote), runs=manager)) as client:
        response = _post(client, auth, remote.id, **_dry_run_body(_document(friend_repo)))
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "needs-clone"
        assert not record.exists()


def test_time_limit_ends_the_run_with_reason_timeout(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = support_child.install_spec(monkeypatch, tmp_path, sleep=30)
    workspace = _workspace(friend_repo)
    with _client(friend_repo, dry_run_timeout=1.0) as client:
        run = _start(client, auth, workspace.id, _dry_run_body(_document(friend_repo)))
        events = _events(client, auth, run.json()["id"])
        assert events[-1] == {"exit": None, "reason": "timeout"}
        pid = _record(record)["pid"]
    gone = asyncio.run(support_child.wait_until(lambda: not support_child.pid_alive(pid), 5.0))
    assert gone


def test_local_overlay_that_changes_trust_blocks_a_real_review(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = support_child.install_spec(monkeypatch, tmp_path)
    (friend_repo / ".mergecraft" / "config.local.yaml").write_text(
        "trust:\n  selfReview: full\n", encoding="utf-8"
    )
    workspace = _workspace(friend_repo)
    with _client(friend_repo) as client:
        response = _post(client, auth, workspace.id, **_review_body(_document(friend_repo)))
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "save-first"
        assert not record.exists()


def test_dry_run_sends_the_page_document_with_an_overlay_present(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import yaml

    record = support_child.install_spec(monkeypatch, tmp_path)
    (friend_repo / ".mergecraft" / "config.local.yaml").write_text(
        "trust:\n  selfReview: full\n", encoding="utf-8"
    )
    workspace = _workspace(friend_repo)
    document = _document(friend_repo)
    with _client(friend_repo) as client:
        run = _start(client, auth, workspace.id, _dry_run_body(document))
        assert _events(client, auth, run.json()["id"])[-1] == {"exit": 0}
        named = Path(_record(record)["env"]["MERGECRAFT_CONFIG"])
        assert yaml.safe_load(named.read_text(encoding="utf-8")) == document


@pytest.mark.parametrize(("method", "path"), [("PUT", "pipeline"), ("POST", "save")])
def test_save_during_run(
    friend_repo: Path,
    auth: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    method: str,
    path: str,
) -> None:
    support_child.install_spec(monkeypatch, tmp_path, sleep=30)
    workspace = _workspace(friend_repo)
    with _client(friend_repo) as client:
        loaded = client.get("/api/workspaces/local/pipeline", headers=auth).json()
        first = _start(client, auth, workspace.id, _dry_run_body(loaded["document"]))
        before = workspace.config_path.read_bytes()
        body = {"document": loaded["document"], "hashes": loaded["hashes"]}
        if method == "POST":
            body["target"] = "clone"
        try:
            response = client.request(
                method, f"/api/workspaces/local/{path}", headers=auth, json=body
            )
            assert response.status_code == 409
            assert response.json()["error"]["code"] == "busy"
            assert workspace.config_path.read_bytes() == before
        finally:
            client.delete("/api/runs/" + first.json()["id"], headers=auth)
