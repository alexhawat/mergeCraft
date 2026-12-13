"""A controllable child process the run-manager tests start instead of the CLI.

``RunManager`` builds the argv of ``mergecraft review`` itself. Tests pass this
script as the argv prefix (``[sys.executable, support_child.__file__]``) so a
run exercises the whole manager without a model, a network call or a real
review.

The test configures the child through two environment variables, which the run
manager passes on because the child's environment is the server's plus
``NO_COLOR`` and ``COLUMNS``:

* ``SUPPORT_CHILD_SPEC`` — a JSON file with the behaviour: ``stdout`` and
  ``stderr`` lines to print, ``sleep`` seconds, ``ignore_sigterm``,
  ``grandchild_pid_file`` and ``exit``.
* ``SUPPORT_CHILD_RECORD`` — where to write what the child received: ``argv``,
  ``cwd``, ``env``, ``pid`` and the text read from stdin.

The helpers below are shared by the ``tests/friend/test_run*.py`` modules.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

    import pytest

#: How often a wait helper re-checks its predicate.
POLL_SECONDS = 0.02


def read_spec() -> dict[str, Any]:
    """Return the behaviour spec the test wrote, or an empty spec."""
    path = os.environ.get("SUPPORT_CHILD_SPEC")
    if not path:
        return {}
    return json.loads(Path(path).read_text(encoding="utf-8"))


def publish(path: str, text: str) -> None:
    """Write *text* to *path* so a reader that sees the file sees all of it.

    ``Path.write_text`` creates the file empty and then writes it, and the
    tests poll for the file's existence before reading it. Writing a hidden
    sibling first and renaming it into place makes existence mean complete.
    """
    target = Path(path)
    partial = target.with_name(f".{target.name}.partial")
    partial.write_text(text, encoding="utf-8")
    os.replace(partial, target)


def write_record(payload: dict[str, Any]) -> None:
    """Write what this child received to ``SUPPORT_CHILD_RECORD``."""
    path = os.environ.get("SUPPORT_CHILD_RECORD")
    if path:
        publish(path, json.dumps(payload))


def main() -> int:
    """Run the behaviour the spec describes and return its exit code."""
    spec = read_spec()
    stdin_text = sys.stdin.read() if sys.stdin is not None else ""
    write_record(
        {
            "argv": sys.argv[1:],
            "cwd": os.getcwd(),
            "env": dict(os.environ),
            "pid": os.getpid(),
            "stdin": stdin_text,
        }
    )
    if spec.get("ignore_sigterm"):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    grandchild_file = spec.get("grandchild_pid_file")
    if grandchild_file:
        grandchild = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            start_new_session=bool(spec.get("grandchild_isolated")),
        )
        publish(grandchild_file, str(grandchild.pid))
    for line in spec.get("stdout", []):
        print(line, flush=True)
    for line in spec.get("stderr", []):
        print(line, file=sys.stderr, flush=True)
    pause = spec.get("sleep")
    if pause:
        time.sleep(float(pause))
    return int(spec.get("exit", 0))


def argv_prefix() -> list[str]:
    """Return the argv prefix that runs this script instead of the CLI."""
    return [sys.executable, str(Path(__file__).resolve())]


def install_spec(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    name: str = "child",
    **spec: Any,
) -> Path:
    """Write *spec* and point the child's two environment variables at it."""
    spec_path = tmp_path / f"{name}-spec.json"
    record_path = tmp_path / f"{name}-record.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    monkeypatch.setenv("SUPPORT_CHILD_SPEC", str(spec_path))
    monkeypatch.setenv("SUPPORT_CHILD_RECORD", str(record_path))
    return record_path


def parse_events(text: str) -> list[dict[str, Any]]:
    """Return the JSON payloads of every ``data:`` line in an SSE body."""
    events: list[dict[str, Any]] = []
    for block in text.split("\n\n"):
        for line in block.splitlines():
            if line.startswith("data: "):
                events.append(json.loads(line.removeprefix("data: ")))
    return events


def lines_of(events: list[dict[str, Any]], stream: str | None = None) -> list[str]:
    """Return the output lines of *events*, optionally only one stream's."""
    return [
        str(event["line"])
        for event in events
        if "line" in event and (stream is None or event.get("stream") == stream)
    ]


async def wait_until(predicate: Callable[[], bool], seconds: float) -> bool:
    """Await *predicate* becoming true, returning whether it did within *seconds*."""
    import asyncio

    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(POLL_SECONDS)
    return predicate()


def pid_alive(pid: int) -> bool:
    """Return whether *pid* still exists (a zombie counts as alive)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


if __name__ == "__main__":
    sys.exit(main())
