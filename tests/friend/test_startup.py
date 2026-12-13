"""One real loopback start-up: uvicorn binds, the session route answers."""

from __future__ import annotations

import socket
import threading
from pathlib import Path
from typing import Any

import pytest

from tests.friend.conftest import TOKEN


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.mark.timeout(20)
def test_serves_session_on_loopback(friend_repo: Path, auth: dict[str, str]) -> None:
    import httpx
    import uvicorn

    from mergecraft.friend.server import create_friend_app
    from mergecraft.friend.state import FriendState
    from mergecraft.friend.workspaces import local_workspace

    workspace = local_workspace(friend_repo)
    assert workspace is not None
    port = _free_port()
    from tests.friend.support_github import UnavailableGitHub

    state = FriendState(token=TOKEN, port=port, workspaces=(workspace,), github=UnavailableGitHub())
    config = uvicorn.Config(
        create_friend_app(state),
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
    )
    started = threading.Event()

    class _StartedServer(uvicorn.Server):
        async def startup(self, sockets: Any = None) -> None:
            await super().startup(sockets)
            started.set()

    server = _StartedServer(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        assert started.wait(timeout=10), "server did not start"
        response = httpx.get(
            f"http://127.0.0.1:{port}/api/session",
            headers=auth,
            trust_env=False,
            timeout=5,
        )
        assert response.status_code == 200
        assert response.json()["version"]
    finally:
        server.should_exit = True
        thread.join(timeout=10)
    assert not thread.is_alive()
