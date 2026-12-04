"""Every streamed line passes through the log redactor before it is stored."""

from __future__ import annotations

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


def _client(friend_repo: Path) -> Any:
    from mergecraft.friend.runs import RunManager

    from mergecraft.friend.state import FriendState
    from tests.friend.support_github import UnavailableGitHub

    state = FriendState(
        token=TOKEN,
        port=PORT,
        workspaces=(_workspace(friend_repo),),
        github=UnavailableGitHub(),
        runs=RunManager(argv_prefix=support_child.argv_prefix()),
    )
    return build_client(state)


def _run_lines(
    client: Any, auth: dict[str, str], workspace_id: str, document: dict[str, Any]
) -> list[dict[str, Any]]:
    response = client.post(
        f"/api/workspaces/{workspace_id}/runs",
        headers=auth,
        json={"mode": "dry-run", "document": document},
    )
    assert response.status_code == 200, response.text
    stream = client.get(f"/api/runs/{response.json()['id']}/events", headers=auth)
    assert stream.status_code == 200
    return support_child.parse_events(stream.text)


def test_secret_shaped_line_is_stored_and_streamed_redacted(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    secret = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
    support_child.install_spec(monkeypatch, tmp_path, stdout=[f"token={secret}"])
    workspace = _workspace(friend_repo)
    with _client(friend_repo) as client:
        events = _run_lines(client, auth, workspace.id, _document(friend_repo))
    line = support_child.lines_of(events, "stdout")[0]
    assert secret not in line
    assert "<redacted>" in line


def test_ordinary_path_and_version_survive(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ordinary = ["/usr/local/bin/mergecraft", "mergecraft version 1.2.3"]
    support_child.install_spec(monkeypatch, tmp_path, stdout=ordinary)
    workspace = _workspace(friend_repo)
    with _client(friend_repo) as client:
        events = _run_lines(client, auth, workspace.id, _document(friend_repo))
    assert support_child.lines_of(events, "stdout") == ordinary


def test_a_redactor_that_raises_withholds_the_line_and_the_run_continues(
    friend_repo: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def explode(text: str) -> str:
        raise RuntimeError("redactor failed")

    monkeypatch.setattr("mergecraft.friend.runs.redact_secrets", explode)
    support_child.install_spec(monkeypatch, tmp_path, stdout=["before", "after"])
    workspace = _workspace(friend_repo)
    with _client(friend_repo) as client:
        events = _run_lines(client, auth, workspace.id, _document(friend_repo))
    assert support_child.lines_of(events, "stdout") == ["[line withheld]", "[line withheld]"]
    assert events[-1] == {"exit": 0}
