"""One real hosted start-up over a Unix socket, stopped with ``SIGTERM``.

Marked RED for the wave that adds the hosted branch. This is the plan's one
start-up test that binds a real socket.
"""

from __future__ import annotations

import os
import shutil
import signal
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from tests.friend.hosted.conftest import FRAME_ANCESTOR

pytestmark = [
    pytest.mark.xfail(reason="green after W2", strict=True),
    pytest.mark.timeout(30),
]

TOKEN_NAME = "token"
SOCKET_NAME = "friend.sock"


def _listeners(pid: int) -> list[str]:
    """Return the TCP rows *pid* holds in LISTEN state."""
    proc = Path(f"/proc/{pid}")
    if proc.is_dir():
        inodes: set[str] = set()
        for fd in (proc / "fd").iterdir():
            try:
                target = os.readlink(fd)
            except OSError:
                continue
            if target.startswith("socket:[") and target.endswith("]"):
                inodes.add(target[len("socket:[") : -1])
        rows: list[str] = []
        for name in ("tcp", "tcp6"):
            table = Path(f"/proc/net/{name}")
            if not table.is_file():
                continue
            for line in table.read_text(encoding="utf-8").splitlines()[1:]:
                fields = line.split()
                if len(fields) > 9 and fields[3] == "0A" and fields[9] in inodes:
                    rows.append(line)
        return rows
    if sys.platform == "darwin":
        lsof = shutil.which("lsof")
        if lsof is not None:
            result = subprocess.run(
                [lsof, "-nP", "-a", "-p", str(pid), "-iTCP", "-sTCP:LISTEN"],
                capture_output=True,
                text=True,
                check=False,
            )
            return [line for line in result.stdout.splitlines()[1:] if line.strip()]
    raise AssertionError("this platform offers no way to list a process's TCP listeners")


def _wait_for(path: Path, timeout: float = 10.0) -> None:
    import asyncio

    from tests.friend import support_child

    assert asyncio.run(support_child.wait_until(path.is_file, timeout)), f"{path} never appeared"


def test_hosted_process_serves_the_socket_and_stops_cleanly(tmp_path: Path) -> None:
    import httpx

    import mergecraft

    directory = tmp_path / "hosted"
    directory.mkdir()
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
    try:
        _wait_for(token_path)
        token = token_path.read_text(encoding="utf-8").strip()
        assert token
        assert stat.S_IMODE(socket_path.stat().st_mode) == 0o660
        assert stat.S_IMODE(token_path.stat().st_mode) == 0o640
        assert _listeners(child.pid) == []

        transport = httpx.HTTPTransport(uds=str(socket_path))
        with httpx.Client(transport=transport, base_url="http://editor", timeout=5) as client:
            anonymous = client.get("/api/hosted/meta")
            assert anonymous.status_code == 401
            authorised = client.get(
                "/api/hosted/meta", headers={"Authorization": f"Bearer {token}"}
            )
            assert authorised.status_code == 200
            assert authorised.json()["contract"] == 1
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
