"""One real hosted start-up over a Unix socket, stopped with ``SIGTERM``.

Marked RED for the wave that adds the hosted branch. This is the plan's one
start-up test that binds a real socket.
"""

from __future__ import annotations

import os
import signal
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.friend.hosted.conftest import FRAME_ANCESTOR
from tests.support import temp_socket

socket_dir = temp_socket.socket_dir

pytestmark = pytest.mark.timeout(30)

TOKEN_NAME = "token"
SOCKET_NAME = "friend.sock"


def _listen_rows() -> set[str]:
    """Return every TCP endpoint in LISTEN state, as ``proto address`` strings."""
    if sys.platform == "darwin":
        result = subprocess.run(
            ["netstat", "-an", "-p", "tcp"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        rows: set[str] = set()
        for line in result.stdout.splitlines()[1:]:
            fields = line.split()
            if len(fields) >= 6 and fields[-1] == "LISTEN":
                rows.add(f"{fields[0]} {fields[3]}")
        return rows
    return _proc_listen_rows()


def _proc_listen_rows(pids: set[int] | None = None) -> set[str]:
    """Return the Linux LISTEN rows, optionally only for the given pids."""
    inodes: set[str] = set()
    if pids is not None:
        for pid in pids:
            for fd in Path(f"/proc/{pid}/fd").iterdir():
                try:
                    target = os.readlink(fd)
                except OSError:
                    continue
                if target.startswith("socket:[") and target.endswith("]"):
                    inodes.add(target[len("socket:[") : -1])
    rows: set[str] = set()
    for name in ("tcp", "tcp6"):
        table = Path(f"/proc/net/{name}")
        if not table.is_file():
            continue
        for line in table.read_text(encoding="utf-8").splitlines()[1:]:
            fields = line.split()
            if len(fields) > 9 and fields[3] == "0A" and (pids is None or fields[9] in inodes):
                rows.add(f"{name} {fields[1]}")
    return rows


def _listeners(pid: int, baseline: set[str]) -> list[str]:
    """Return the TCP sockets *pid* holds in LISTEN state."""
    if Path(f"/proc/{pid}").is_dir():
        return sorted(_proc_listen_rows({pid}))
    if sys.platform == "darwin":
        # macOS has no /proc: compare the system's LISTEN set to the one taken
        # before the child started.
        return sorted(_listen_rows() - baseline)
    raise AssertionError("this platform offers no way to list a process's TCP listeners")


def _await_meta(client: Any, timeout: float = 10.0) -> Any:
    """Return the first ``meta`` answer, retrying until the socket serves."""
    import asyncio

    import httpx

    from tests.friend import support_child

    seen: dict[str, Any] = {}

    def ready() -> bool:
        try:
            seen["response"] = client.get("/api/hosted/meta")
        except httpx.ConnectError:
            return False
        return True

    assert asyncio.run(support_child.wait_until(ready, timeout)), "socket never served"
    return seen["response"]


def _wait_for(path: Path, timeout: float = 10.0) -> None:
    import asyncio

    from tests.friend import support_child

    assert asyncio.run(support_child.wait_until(path.is_file, timeout)), f"{path} never appeared"


def test_hosted_process_serves_the_socket_and_stops_cleanly(socket_dir: Path) -> None:
    import httpx

    import mergecraft

    directory = socket_dir
    socket_path = directory / SOCKET_NAME
    token_path = directory / TOKEN_NAME
    source_root = str(Path(mergecraft.__file__).resolve().parents[1])
    env = {
        **os.environ,
        "NO_COLOR": "1",
        "COLUMNS": "200",
        "PYTHONPATH": os.pathsep.join([source_root, os.environ.get("PYTHONPATH", "")]).strip(
            os.pathsep
        ),
    }
    argv = [
        sys.executable,
        "-m",
        "mergecraft",
        "friend",
        "--hosted",
        "--socket",
        str(socket_path),
        "--token-file",
        str(token_path),
        "--frame-ancestor",
        FRAME_ANCESTOR,
    ]
    baseline = _listen_rows() if sys.platform == "darwin" else set()
    child = subprocess.Popen(
        argv,
        cwd=directory,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        _wait_for(token_path)
        token = token_path.read_text(encoding="utf-8").strip()
        assert token
        assert stat.S_IMODE(socket_path.stat().st_mode) == 0o660
        assert stat.S_IMODE(token_path.stat().st_mode) == 0o640
        assert _listeners(child.pid, baseline) == []

        transport = httpx.HTTPTransport(uds=str(socket_path))
        with httpx.Client(transport=transport, base_url="http://editor", timeout=5) as client:
            # The token file appears before uvicorn has rebound the socket, so
            # wait for the first answer instead of assuming the socket is live.
            anonymous = _await_meta(client)
            assert anonymous.status_code == 401
            authorised = client.get(
                "/api/hosted/meta", headers={"Authorization": f"Bearer {token}"}
            )
            assert authorised.status_code == 200
            assert authorised.json()["contract"] == 1
            # A compute request writes into a per-request temporary directory;
            # it must work in the real process, whose socket setup must not
            # leave a umask behind that makes every directory unwritable.
            checked = client.post(
                "/api/hosted/check",
                json={"configText": None},
                headers={"Authorization": f"Bearer {token}"},
            )
            assert checked.status_code == 200, checked.text
            assert checked.json() == {"issues": [], "document": {}}
    finally:
        if child.poll() is None:
            child.send_signal(signal.SIGTERM)
        try:
            code = child.wait(timeout=15)
        except subprocess.TimeoutExpired:
            child.kill()
            out, err = child.communicate()
            pytest.fail(f"hosted child did not stop on SIGTERM: {out!r} {err!r}")
        _stdout, stderr = child.communicate(timeout=5)
    assert code == 0, stderr
    assert not socket_path.exists()
    assert not token_path.exists()
