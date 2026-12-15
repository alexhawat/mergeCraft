"""One real hosted start-up over a Unix socket, stopped with ``SIGTERM``.

The serve-and-stop test runs on every platform; the "no TCP listener" proof
needs a per-process socket table and runs where ``/proc`` exists, as a skip
elsewhere rather than a silent pass.
"""

from __future__ import annotations

import os
import signal
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from tests.friend.hosted.conftest import FRAME_ANCESTOR
from tests.support import temp_socket

socket_dir = temp_socket.socket_dir

pytestmark = pytest.mark.timeout(30)

TOKEN_NAME = "token"
SOCKET_NAME = "friend.sock"


@dataclass
class _Hosted:
    """A running hosted child and the paths it serves."""

    child: subprocess.Popen[str]
    socket_path: Path
    token_path: Path
    token: str


def _proc_listen_rows(pids: set[int]) -> set[str]:
    """Return the Linux LISTEN rows that belong to *pids*."""
    inodes: set[str] = set()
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
            if len(fields) > 9 and fields[3] == "0A" and fields[9] in inodes:
                rows.add(f"{name} {fields[1]}")
    return rows


def _listeners(pid: int) -> list[str]:
    """Return the TCP sockets *pid* holds in LISTEN state.

    Linux answers from ``/proc`` for the child alone. A platform without a
    per-process socket table cannot answer, so it raises rather than reporting
    an empty list; the caller skips instead.
    """
    if not Path(f"/proc/{pid}").is_dir():
        raise AssertionError(f"no per-process socket table for pid {pid} on this platform")
    return sorted(_proc_listen_rows({pid}))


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


def _start(directory: Path) -> _Hosted:
    """Start the real hosted command in *directory* and return it once it has a token."""
    import mergecraft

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
    child = subprocess.Popen(
        argv,
        cwd=directory,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    _wait_for(token_path)
    return _Hosted(
        child=child,
        socket_path=socket_path,
        token_path=token_path,
        token=token_path.read_text(encoding="utf-8").strip(),
    )


def _stop(hosted: _Hosted) -> int:
    """Stop the child with ``SIGTERM`` and return its exit code."""
    child = hosted.child
    if child.poll() is None:
        child.send_signal(signal.SIGTERM)
    try:
        code = child.wait(timeout=15)
    except subprocess.TimeoutExpired:
        child.kill()
        out, err = child.communicate()
        pytest.fail(f"hosted child did not stop on SIGTERM: {out!r} {err!r}")
    _stdout, stderr = child.communicate(timeout=5)
    if code != 0:
        pytest.fail(f"hosted child exited {code}: {stderr}")
    return code


def test_the_socket_is_bound_at_its_final_mode(socket_dir: Path) -> None:
    """The socket the process serves is ``0660`` from the moment it exists.

    uvicorn would create the path under the process umask and chmod it after it
    starts listening, so a reader could observe a wider mode; the socket is
    bound here and handed to uvicorn instead.
    """
    from mergecraft.cli.friend_cmd import _bind_socket

    path = socket_dir / "bound.sock"
    previous = os.umask(0o022)
    try:
        bound = _bind_socket(path)
    finally:
        os.umask(previous)
    try:
        assert stat.S_ISSOCK(path.stat().st_mode)
        assert stat.S_IMODE(path.stat().st_mode) == 0o660
    finally:
        bound.close()
        path.unlink()


def test_hosted_process_serves_the_socket_and_stops_cleanly(socket_dir: Path) -> None:
    import httpx

    hosted = _start(socket_dir)
    try:
        assert hosted.token
        assert stat.S_IMODE(hosted.token_path.stat().st_mode) == 0o640

        transport = httpx.HTTPTransport(uds=str(hosted.socket_path))
        with httpx.Client(transport=transport, base_url="http://editor", timeout=5) as client:
            # The token file appears before uvicorn has rebound the socket, so
            # wait for the first answer instead of assuming the socket is live.
            anonymous = _await_meta(client)
            assert stat.S_IMODE(hosted.socket_path.stat().st_mode) == 0o660
            assert anonymous.status_code == 401
            authorised = client.get(
                "/api/hosted/meta", headers={"Authorization": f"Bearer {hosted.token}"}
            )
            assert authorised.status_code == 200
            from mergecraft.friend.hosted import CONTRACT_VERSION

            assert authorised.json()["contract"] == CONTRACT_VERSION
            # A compute request writes into a per-request temporary directory;
            # it must work in the real process, whose socket setup must not
            # leave a umask behind that makes every directory unwritable.
            checked = client.post(
                "/api/hosted/check",
                json={"configText": None},
                headers={"Authorization": f"Bearer {hosted.token}"},
            )
            assert checked.status_code == 200, checked.text
            assert checked.json() == {"issues": [], "document": {}}
    finally:
        _stop(hosted)
    assert not hosted.socket_path.exists()
    assert not hosted.token_path.exists()


@pytest.mark.skipif(
    not Path("/proc/self").is_dir(),
    reason="a per-process listener table needs /proc; enforced on Linux CI",
)
def test_hosted_child_holds_no_tcp_listener(socket_dir: Path) -> None:
    import httpx

    hosted = _start(socket_dir)
    try:
        transport = httpx.HTTPTransport(uds=str(hosted.socket_path))
        with httpx.Client(transport=transport, base_url="http://editor", timeout=5) as client:
            _await_meta(client)
        assert _listeners(hosted.child.pid) == []
    finally:
        _stop(hosted)
