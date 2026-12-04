"""The run routes: start, stream, stop and refs (spec §5.8)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.friend import support_child
from tests.friend.conftest import PORT, TOKEN, build_client

pytestmark = pytest.mark.xfail(reason="green after W2", strict=True)


def _document(friend_repo: Path) -> dict[str, Any]:
    from mergecraft.config.io import load_config_dict

    return load_config_dict(friend_repo / ".mergecraft" / "config.yaml")


def _workspace(friend_repo: Path) -> Any:
    from mergecraft.friend.workspaces import local_workspace

    workspace = local_workspace(friend_repo)
    assert workspace is not None
    return workspace


def _client(friend_repo: Path, **manager_kwargs: Any) -> Any:
    from mergecraft.friend.runs import RunManager

    from mergecraft.friend.state import FriendState
    from tests.friend.support_github import UnavailableGitHub

    manager = RunManager(argv_prefix=support_child.argv_prefix(), **manager_kwargs)
    state = FriendState(
        token=TOKEN,
        port=PORT,
        workspaces=(_workspace(friend_repo),),
        github=UnavailableGitHub(),
        runs=manager,
    )
    return build_client(state)


def _body(document: dict[str, Any]) -> dict[str, Any]:
    return {"mode": "dry-run", "document": document}


def _start(client: Any, auth: dict[str, str], workspace_id: str, body: dict[str, Any]) -> str:
    response = client.post(f"/api/workspaces/{workspace_id}/runs", headers=auth, json=body)
    assert response.status_code == 200, response.text
    return str(response.json()["id"])


def _events(client: Any, auth: dict[str, str], run_id: str) -> list[dict[str, Any]]:
    response = client.get(f"/api/runs/{run_id}/events", headers=auth)
    assert response.status_code == 200
    return support_child.parse_events(response.text)


def test_post_returns_an_id_and_the_stream_reports_each_line(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    support_child.install_spec(monkeypatch, tmp_path, stdout=["one", "two"], stderr=["oops"])
    workspace = _workspace(friend_repo)
    with _client(friend_repo) as client:
        run_id = _start(client, auth, workspace.id, _body(_document(friend_repo)))
        events = _events(client, auth, run_id)
        assert isinstance(run_id, str)
        assert run_id
    assert support_child.lines_of(events, "stdout") == ["one", "two"]
    assert support_child.lines_of(events, "stderr") == ["oops"]
    assert events[-1] == {"exit": 0}


def test_keep_alive_comment_when_the_child_is_silent(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    support_child.install_spec(monkeypatch, tmp_path, sleep=0.5)
    workspace = _workspace(friend_repo)
    with _client(friend_repo, keep_alive_interval=0.1) as client:
        run_id = _start(client, auth, workspace.id, _body(_document(friend_repo)))
        response = client.get(f"/api/runs/{run_id}/events", headers=auth)
    assert response.headers["content-type"].startswith("text/event-stream")
    assert ": keep-alive" in response.text
    assert support_child.parse_events(response.text)[-1] == {"exit": 0}


def test_late_reader_replays_a_finished_run(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    support_child.install_spec(monkeypatch, tmp_path, stdout=["late"])
    workspace = _workspace(friend_repo)
    with _client(friend_repo) as client:
        run_id = _start(client, auth, workspace.id, _body(_document(friend_repo)))
        first = _events(client, auth, run_id)
        second = _events(client, auth, run_id)
    assert second == first
    assert support_child.lines_of(second, "stdout") == ["late"]


def test_line_over_the_limit_is_truncated(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    support_child.install_spec(monkeypatch, tmp_path, stdout=["a" * 9000])
    workspace = _workspace(friend_repo)
    with _client(friend_repo) as client:
        run_id = _start(client, auth, workspace.id, _body(_document(friend_repo)))
        events = _events(client, auth, run_id)
    assert len(support_child.lines_of(events, "stdout")[0]) == 8 * 1024


def test_more_lines_than_the_cap_emit_output_truncated_once(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    support_child.install_spec(monkeypatch, tmp_path, stdout=[str(n) for n in range(10)])
    workspace = _workspace(friend_repo)
    with _client(friend_repo, max_lines=3) as client:
        run_id = _start(client, auth, workspace.id, _body(_document(friend_repo)))
        events = _events(client, auth, run_id)
    assert support_child.lines_of(events, "stdout") == ["0", "1", "2", "output truncated"]
    assert events[-1] == {"exit": 0}


def test_disconnected_reader_does_not_stop_the_run(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    support_child.install_spec(monkeypatch, tmp_path, stdout=["first"], sleep=0.7)
    workspace = _workspace(friend_repo)
    with _client(friend_repo) as client:
        run_id = _start(client, auth, workspace.id, _body(_document(friend_repo)))
        with client.stream("GET", f"/api/runs/{run_id}/events", headers=auth) as response:
            iterator = response.iter_lines()
            first = json.loads(next(iterator).removeprefix("data: "))
            assert first == {"stream": "stdout", "line": "first"}
        events = _events(client, auth, run_id)
    assert events[-1] == {"exit": 0}
    assert support_child.lines_of(events, "stdout") == ["first"]


def test_refs_lists_branch_names(friend_repo: Path, auth: dict[str, str]) -> None:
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
        cwd=friend_repo,
        check=True,
    )
    subprocess.run(["git", "branch", "alpha"], cwd=friend_repo, check=True)
    subprocess.run(["git", "branch", "beta"], cwd=friend_repo, check=True)
    workspace = _workspace(friend_repo)
    with _client(friend_repo) as client:
        response = client.get(f"/api/workspaces/{workspace.id}/refs", headers=auth)
    assert response.status_code == 200
    refs = response.json()["refs"]
    assert "alpha" in refs
    assert "beta" in refs
    assert len(refs) <= 200


def test_every_route_needs_the_token(friend_repo: Path) -> None:
    workspace = _workspace(friend_repo)
    with _client(friend_repo) as client:
        assert client.post(f"/api/workspaces/{workspace.id}/runs", json={}).status_code == 401
        assert client.get(f"/api/workspaces/{workspace.id}/refs").status_code == 401
        assert client.get("/api/runs/run-1/events").status_code == 401
        assert client.delete("/api/runs/run-1").status_code == 401


def test_unknown_run_is_404(friend_repo: Path, auth: dict[str, str]) -> None:
    with _client(friend_repo) as client:
        assert client.get("/api/runs/run-none/events", headers=auth).status_code == 404
        assert client.delete("/api/runs/run-none", headers=auth).status_code == 404


def test_stream_carries_the_security_headers(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    support_child.install_spec(monkeypatch, tmp_path)
    workspace = _workspace(friend_repo)
    with _client(friend_repo) as client:
        run_id = _start(client, auth, workspace.id, _body(_document(friend_repo)))
        response = client.get(f"/api/runs/{run_id}/events", headers=auth)
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
