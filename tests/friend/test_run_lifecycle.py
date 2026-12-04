"""Stopping a run, the grace period, the process group and server shutdown."""

from __future__ import annotations

import asyncio
import os
import signal
from pathlib import Path
from typing import Any

import pytest

from tests.friend import support_child
from tests.friend.conftest import PORT, TOKEN, build_client

pytestmark = pytest.mark.timeout(30)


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


def _start(client: Any, auth: dict[str, str], workspace_id: str, document: dict[str, Any]) -> str:
    response = client.post(
        f"/api/workspaces/{workspace_id}/runs",
        headers=auth,
        json={"mode": "dry-run", "document": document},
    )
    assert response.status_code == 200, response.text
    return str(response.json()["id"])


def _events(client: Any, auth: dict[str, str], run_id: str) -> list[dict[str, Any]]:
    response = client.get(f"/api/runs/{run_id}/events", headers=auth)
    return support_child.parse_events(response.text)


def _pid(record: Path) -> int:
    assert asyncio.run(support_child.wait_until(record.exists, 5.0))
    import json

    return int(json.loads(record.read_text(encoding="utf-8"))["pid"])


def test_delete_stops_the_child(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = support_child.install_spec(monkeypatch, tmp_path, sleep=30)
    workspace = _workspace(friend_repo)
    with _client(friend_repo) as client:
        run_id = _start(client, auth, workspace.id, _document(friend_repo))
        pid = _pid(record)
        stopped = client.delete(f"/api/runs/{run_id}", headers=auth)
        assert stopped.status_code == 200
        assert _events(client, auth, run_id)[-1] == {"exit": None, "reason": "stopped"}
    gone = asyncio.run(support_child.wait_until(lambda: not support_child.pid_alive(pid), 5.0))
    assert gone


def test_child_ignoring_sigterm_is_killed_after_the_grace_period(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = support_child.install_spec(monkeypatch, tmp_path, sleep=30, ignore_sigterm=True)
    workspace = _workspace(friend_repo)
    with _client(friend_repo, grace_seconds=0.5) as client:
        run_id = _start(client, auth, workspace.id, _document(friend_repo))
        pid = _pid(record)
        assert client.delete(f"/api/runs/{run_id}", headers=auth).status_code == 200
        assert _events(client, auth, run_id)[-1] == {"exit": None, "reason": "stopped"}
    gone = asyncio.run(support_child.wait_until(lambda: not support_child.pid_alive(pid), 5.0))
    assert gone


def test_grandchild_is_ended_with_the_group(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    grandchild_file = tmp_path / "grandchild.pid"
    support_child.install_spec(
        monkeypatch, tmp_path, sleep=30, grandchild_pid_file=str(grandchild_file)
    )
    workspace = _workspace(friend_repo)
    with _client(friend_repo) as client:
        run_id = _start(client, auth, workspace.id, _document(friend_repo))
        assert asyncio.run(support_child.wait_until(grandchild_file.exists, 5.0))
        grandchild = int(grandchild_file.read_text(encoding="utf-8"))
        assert client.delete(f"/api/runs/{run_id}", headers=auth).status_code == 200
        assert _events(client, auth, run_id)[-1] == {"exit": None, "reason": "stopped"}
    gone = asyncio.run(
        support_child.wait_until(lambda: not support_child.pid_alive(grandchild), 5.0)
    )
    assert gone


def test_server_shutdown_ends_an_active_run(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = support_child.install_spec(monkeypatch, tmp_path, sleep=30)
    workspace = _workspace(friend_repo)
    with _client(friend_repo) as client:
        _start(client, auth, workspace.id, _document(friend_repo))
        pid = _pid(record)
    gone = asyncio.run(support_child.wait_until(lambda: not support_child.pid_alive(pid), 10.0))
    assert gone


def test_no_zombie_after_normal_exit(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = support_child.install_spec(monkeypatch, tmp_path, stdout=["done"])
    workspace = _workspace(friend_repo)
    with _client(friend_repo) as client:
        run_id = _start(client, auth, workspace.id, _document(friend_repo))
        events = _events(client, auth, run_id)
    assert events[-1] == {"exit": 0}
    pid = _pid(record)
    assert not support_child.pid_alive(pid)


def test_stop_does_not_wait_forever_for_a_descendant_holding_the_pipes(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    grandchild_file = tmp_path / "isolated-grandchild.pid"
    record = support_child.install_spec(
        monkeypatch,
        tmp_path,
        sleep=30,
        grandchild_pid_file=str(grandchild_file),
        grandchild_isolated=True,
    )
    workspace = _workspace(friend_repo)
    with _client(friend_repo, grace_seconds=0.5) as client:
        run_id = _start(client, auth, workspace.id, _document(friend_repo))
        pid = _pid(record)
        assert asyncio.run(support_child.wait_until(grandchild_file.exists, 5.0))
        grandchild = int(grandchild_file.read_text(encoding="utf-8"))
        assert client.delete(f"/api/runs/{run_id}", headers=auth).status_code == 200
        assert _events(client, auth, run_id)[-1] == {"exit": None, "reason": "stopped"}
    try:
        gone = asyncio.run(support_child.wait_until(lambda: not support_child.pid_alive(pid), 5.0))
        assert gone
    finally:
        if support_child.pid_alive(grandchild):
            os.kill(grandchild, signal.SIGKILL)
