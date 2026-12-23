"""Run identifiers become stable placeholders that keep their shape.

A provider stream repeats the identifiers of one run on many lines: Claude
Code's ``session_id`` and ``uuid``, Codex's ``thread_id``, OpenCode's
``sessionID`` and the provider request ids. They are not credentials, but the
corpus is public, and a parser test that follows one session across lines needs
the same value on every line. The sanitiser therefore replaces each of them with
a placeholder that is the same for the same value inside one capture, different
for different values, and of the same shape: a UUID stays a UUID.

Every identifier below is invented for this test.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from tests.scripts.test_capture_external_shapes import _capture, _env, _fake_cli
from tests.scripts.test_capture_sanitiser import _sanitiser

if TYPE_CHECKING:
    from types import ModuleType

_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def _script() -> ModuleType:
    """Load the capture script from its source file."""
    path = _SCRIPTS / "capture_external_shapes.py"
    spec = importlib.util.spec_from_file_location("capture_external_shapes", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_SESSION = "3f2a9c4e-8b1d-4e7a-9c55-0d1e2f3a4b5c"
_EVENTS = (
    "7c1e5b2a-4d3f-4a8b-b9c0-1e2d3f4a5b6c",
    "a9b8c7d6-e5f4-4a3b-8c2d-1e0f9a8b7c6d",
    "0f1e2d3c-4b5a-4968-8776-655443322110",
)
_THREAD = "019a2b3c-4d5e-7f60-8a9b-0c1d2e3f4a5b"
_OPENCODE_SESSION = "ses_7f3c2a1b9e8d4c6f5a3b2c1d0e"
_REQUEST = "req_011CXyz9AbCdEfGhIjKlMn"


def _claude_stream() -> str:
    lines = [
        {"type": "system", "subtype": "init", "session_id": _SESSION, "uuid": _EVENTS[0]},
        {"type": "assistant", "session_id": _SESSION, "uuid": _EVENTS[1]},
        {"type": "result", "session_id": _SESSION, "uuid": _EVENTS[2], "request_id": _REQUEST},
        {"type": "result", "session_id": _SESSION, "uuid": _EVENTS[2], "request_id": _REQUEST},
    ]
    return "".join(json.dumps(line) + "\n" for line in lines)


def _rows(content: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in content.splitlines() if line.strip()]


def test_one_session_id_maps_to_one_placeholder_on_every_line() -> None:
    module = _sanitiser()

    rows = _rows(module.sanitise_capture(_claude_stream()).content)

    sessions = {row["session_id"] for row in rows}
    assert len(sessions) == 1, sessions
    assert _SESSION not in sessions
    assert "<redacted>" not in sessions


def test_different_event_uuids_map_to_different_placeholders() -> None:
    module = _sanitiser()

    rows = _rows(module.sanitise_capture(_claude_stream()).content)

    uuids = [row["uuid"] for row in rows]
    assert len(set(uuids[:3])) == 3, uuids
    assert uuids[2] == uuids[3]
    assert not set(uuids) & set(_EVENTS)
    assert rows[0]["session_id"] not in uuids


def test_a_uuid_placeholder_still_parses_as_a_uuid() -> None:
    module = _sanitiser()

    rows = _rows(module.sanitise_capture(_claude_stream()).content)

    values = [row[key] for row in rows for key in ("session_id", "uuid")]
    assert len(values) == 8
    assert [str(uuid.UUID(value)) for value in values] == values


def test_a_request_id_is_stable_across_lines() -> None:
    module = _sanitiser()

    rows = _rows(module.sanitise_capture(_claude_stream()).content)

    assert rows[2]["request_id"] == rows[3]["request_id"]
    assert rows[2]["request_id"] != "<redacted>"
    assert _REQUEST not in json.dumps(rows)


def test_codex_thread_id_and_opencode_session_id_are_stable() -> None:
    module = _sanitiser()
    stream = "".join(
        json.dumps(line) + "\n"
        for line in (
            {"type": "thread.started", "thread_id": _THREAD},
            {"type": "turn.completed", "thread_id": _THREAD},
            {"type": "step_start", "sessionID": _OPENCODE_SESSION},
            {"type": "step_finish", "sessionID": _OPENCODE_SESSION},
        )
    )

    rows = _rows(module.sanitise_capture(stream).content)

    assert rows[0]["thread_id"] == rows[1]["thread_id"]
    assert str(uuid.UUID(rows[0]["thread_id"])) == rows[0]["thread_id"]
    assert rows[0]["thread_id"] != _THREAD
    assert rows[2]["sessionID"] == rows[3]["sessionID"]
    assert rows[2]["sessionID"] not in {_OPENCODE_SESSION, "<redacted>"}


def test_a_uuid_in_free_text_matches_its_placeholder_in_json() -> None:
    module = _sanitiser()
    text = json.dumps({"session_id": _SESSION}) + "\n" + f"resuming session {_SESSION}\n"

    content = module.sanitise_capture(text).content

    placeholder = json.loads(content.splitlines()[0])["session_id"]
    assert content.splitlines()[1] == f"resuming session {placeholder}"


def test_the_run_id_rule_is_counted() -> None:
    module = _sanitiser()

    result = module.sanitise_capture(_claude_stream())

    rules = {entry["rule"]: entry["count"] for entry in result.rules}
    assert rules.get("run_id") == 4, rules


def test_verify_clean_refuses_a_residual_uuid_and_accepts_the_placeholder() -> None:
    module = _sanitiser()
    placeholder = _rows(module.sanitise_capture(_claude_stream()).content)[0]["session_id"]

    module.verify_clean(json.dumps({"session_id": placeholder}))
    with pytest.raises(module.SanitisationError, match="run_id"):
        module.verify_clean(json.dumps({"session_id": _SESSION}))


def test_the_stream_and_stderr_of_one_capture_share_placeholders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _script()
    bin_dir = tmp_path / "bin"
    _fake_cli(
        bin_dir,
        "claude",
        stdout=json.dumps({"type": "result", "session_id": _SESSION}) + "\n",
        stderr=f"session {_SESSION} finished\n",
    )
    _env(bin_dir, monkeypatch, tmp_path)
    out = tmp_path / "recorded"

    assert module.main(["--providers", "claude-code", "--scenarios", "ok", "--out", str(out)]) == 0

    directory = _capture(out, "claude-code", "ok")
    stream = json.loads((directory / "stream.ndjson").read_text(encoding="utf-8"))
    stderr = (directory / "stderr.txt").read_text(encoding="utf-8")
    assert stderr == f"session {stream['session_id']} finished\n"
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    rules = {entry["rule"]: entry["count"] for entry in manifest["sanitisation"]}
    assert rules.get("run_id") == 1, rules
