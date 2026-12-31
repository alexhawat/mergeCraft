"""The capture prepares each CLI as the product does and never records a broken setup.

The first live run showed three gaps: Codex ignored the key in the environment
and failed every run with 401, Gemini refused to run outside a trusted
directory, and both failures were then written as the ``auth_error`` and
``truncated`` scenarios. The fakes here behave like those CLIs: the Codex fake
reads its key only from ``$CODEX_HOME/auth.json``, the Gemini fake refuses to
run without the headless trust flag. Every key is an obvious placeholder.
"""

from __future__ import annotations

import importlib
import json
import os
import stat
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tests.scripts.test_capture_external_shapes import (
    _capture,
    _env,
    _fake_cli,
    _pinned_versions,
)

if TYPE_CHECKING:
    from types import ModuleType

    import pytest


def _script() -> ModuleType:
    """Load a fresh copy of the capture script module."""
    return importlib.reload(importlib.import_module("scripts.capture_external_shapes"))


_VALID_KEY = "placeholder-openai-key-valid"
_LIMITED_KEY = "placeholder-openai-key-limited"
_GEMINI_KEY = "placeholder-gemini-key-valid"
_THREAD = "5d0c7e1a-2b3c-4d5e-8f90-a1b2c3d4e5f6"

_FAKE_CODEX = r"""
import json, os, sys

argv = sys.argv[1:]
if "--version" in argv:
    sys.stdout.write("codex-cli " + VERSION + "\n")
    raise SystemExit(0)
home = os.environ.get("CODEX_HOME", "")
auth = os.path.join(home, "auth.json") if home else ""
key = None
mode = None
if auth and os.path.isfile(auth):
    mode = os.stat(auth).st_mode & 0o777
    with open(auth, encoding="utf-8") as handle:
        stored = json.load(handle)
        key = stored.get("OPENAI_API_KEY") or (stored.get("tokens") or {}).get("access_token")
with open(os.environ["CAPTURE_SETUP_LOG"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps({"argv": argv, "home": home, "key": key, "mode": mode,
        "ambient": [name for name in ("OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_AUTH_JSON")
                    if name in os.environ]}) + "\n")
sys.stdin.read()
if BROKEN:
    key = None
sys.stdout.write(json.dumps({"type": "thread.started", "thread_id": THREAD}) + "\n")
if key == VALID:
    for number in range(8):
        sys.stdout.write(json.dumps({"type": "item.completed", "item": {"id": f"item_{number}"}}) + "\n")
    sys.stdout.write(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1}}) + "\n")
    raise SystemExit(0)
if key == LIMITED:
    sys.stdout.write(json.dumps({"type": "error", "message": "429 Too Many Requests"}) + "\n")
    raise SystemExit(1)
detail = "Missing bearer or basic authentication in header" if key is None else "invalid key"
sys.stdout.write(json.dumps({"type": "error", "message": "401 Unauthorized: " + detail}) + "\n")
raise SystemExit(1)
"""

_FAKE_GEMINI = r"""
import json, os, sys

argv = sys.argv[1:]
if "--version" in argv:
    sys.stdout.write(VERSION + "\n")
    raise SystemExit(0)
with open(os.environ["CAPTURE_SETUP_LOG"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps({"argv": argv, "home": os.environ.get("HOME", "")}) + "\n")
sys.stdin.read()
if "--skip-trust" not in argv:
    sys.stderr.write("Gemini CLI is not running in a trusted directory.\n")
    raise SystemExit(55)
sys.stdout.write(json.dumps({"type": "init", "session_id": "s"}) + "\n")
sys.stdout.write(json.dumps({"type": "message", "role": "assistant", "content": "OK"}) + "\n")
sys.stdout.write(json.dumps({"type": "result", "status": "success"}) + "\n")
raise SystemExit(0)
"""


def _write_fake(bin_dir: Path, name: str, body: str, **values: Any) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    for placeholder, value in values.items():
        body = body.replace(placeholder, repr(value))
    path = bin_dir / name
    path.write_text("#!" + sys.executable + "\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _fake_codex(bin_dir: Path, *, broken: bool = False) -> None:
    _write_fake(
        bin_dir,
        "codex",
        _FAKE_CODEX,
        VERSION=_pinned_versions()["codex"],
        VALID=_VALID_KEY,
        LIMITED=_LIMITED_KEY,
        THREAD=_THREAD,
        BROKEN=broken,
    )


def _setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    """PATH, keys and an isolated cache; return (bin dir, setup log, output dir)."""
    bin_dir = tmp_path / "bin"
    _env(bin_dir, monkeypatch, tmp_path)
    log = tmp_path / "logs" / "setup.log"
    log.parent.mkdir()
    monkeypatch.setenv("CAPTURE_SETUP_LOG", str(log))
    monkeypatch.setenv("OPENAI_API_KEY", _VALID_KEY)
    monkeypatch.setenv("GEMINI_API_KEY", _GEMINI_KEY)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    for name in ("RUNNER_TEMP", "GITHUB_WORKSPACE", "MERGECRAFT_CODEX_HOME_PARENT", "CI"):
        monkeypatch.delenv(name, raising=False)
    return bin_dir, log, tmp_path / "recorded"


def _calls(log: Path) -> list[dict[str, Any]]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def _index(out: Path) -> dict[tuple[str, str], dict[str, Any]]:
    entries = json.loads((out / "index.json").read_text(encoding="utf-8"))["captures"]
    keys = [(entry["source"], entry["scenario"]) for entry in entries]
    assert len(keys) == len(set(keys)), f"the index names a scenario twice: {keys}"
    return {(entry["source"], entry["scenario"]): entry for entry in entries}


def _manifest(out: Path, source: str, scenario: str) -> dict[str, Any]:
    path = _capture(out, source, scenario) / "manifest.json"
    loaded: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return loaded


def _files_holding(root: Path, value: str, *, skip: tuple[Path, ...]) -> list[Path]:
    """Files under ``root`` holding ``value``, outside the fakes and their own log."""
    return [
        path
        for path in root.rglob("*")
        if path.is_file()
        and not any(path.is_relative_to(directory) for directory in skip)
        and value in path.read_text(encoding="utf-8", errors="replace")
    ]


# --- 1. Codex reads its key from an isolated home, per scenario -------------------


def test_codex_gets_each_scenarios_key_through_an_isolated_auth_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _script()
    bin_dir, log, out = _setup(tmp_path, monkeypatch)
    monkeypatch.setenv("CAPTURE_RATE_LIMITED_KEY_CODEX", _LIMITED_KEY)
    _fake_codex(bin_dir)

    code = module.main(["--providers", "codex", "--out", str(out)])

    assert code == 0
    rows = _index(out)
    assert rows[("codex", "ok")]["status"] == "captured", rows[("codex", "ok")]
    assert rows[("codex", "auth_error")]["status"] == "captured"
    assert rows[("codex", "rate_limit")]["status"] == "captured"
    keys = [call["key"] for call in _calls(log)]
    # ok, auth_error, rate_limit, then error_exit0 (the ok stream carried no error).
    assert keys == [_VALID_KEY, "invalid-capture-key", _LIMITED_KEY, _VALID_KEY]
    checked_calls = list(_calls(log))
    assert checked_calls
    assert all(call["mode"] == 0o600 for call in checked_calls)
    assert "401" in (_capture(out, "codex", "auth_error") / "stream.ndjson").read_text(
        encoding="utf-8"
    )


def test_the_codex_home_and_its_key_do_not_outlive_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _script()
    bin_dir, log, out = _setup(tmp_path, monkeypatch)
    monkeypatch.setenv("CAPTURE_RATE_LIMITED_KEY_CODEX", _LIMITED_KEY)
    _fake_codex(bin_dir)

    assert module.main(["--providers", "codex", "--out", str(out)]) == 0

    homes = {call["home"] for call in _calls(log)}
    assert homes
    assert all(home and not Path(home).exists() for home in homes), homes
    assert os.environ["HOME"] not in {str(Path(home).parent) for home in homes}
    for value in (_VALID_KEY, _LIMITED_KEY):
        assert not _files_holding(tmp_path, value, skip=(log.parent, bin_dir)), value


def _sign_in(access_token: str) -> str:
    return json.dumps(
        {
            "auth_mode": "chatgpt",
            "OPENAI_API_KEY": None,
            "tokens": {
                "id_token": "placeholder-id-token",
                "access_token": access_token,
                "refresh_token": "placeholder-refresh-token",
                "account_id": "placeholder-account",
            },
            "last_refresh": "2026-12-24T00:00:00Z",
        }
    )


def test_codex_uses_the_chatgpt_sign_in_where_the_valid_key_would_go(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _script()
    bin_dir, log, out = _setup(tmp_path, monkeypatch)
    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.setenv("CODEX_API_KEY", "placeholder-ambient-key")
    monkeypatch.setenv("CAPTURE_RATE_LIMITED_KEY_CODEX", _LIMITED_KEY)
    monkeypatch.setenv("CODEX_AUTH_JSON", _sign_in(_VALID_KEY))
    _fake_codex(bin_dir)

    assert module.main(["--providers", "codex", "--out", str(out)]) == 0

    calls = _calls(log)
    keys = [call["key"] for call in calls]
    assert keys == [_VALID_KEY, "invalid-capture-key", _LIMITED_KEY, _VALID_KEY]
    assert calls
    assert all(call["mode"] == 0o600 for call in calls)
    assert all(call["ambient"] == [] for call in calls)
    assert not any(Path(call["home"]).exists() for call in calls)
    assert _index(out)[("codex", "ok")]["status"] == "captured"


def test_every_value_of_the_chatgpt_sign_in_is_refused_in_a_recording(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = _script()
    monkeypatch.setenv("CODEX_AUTH_JSON", _sign_in("placeholder-access-token"))

    literals = module._private_literals(None, [])

    assert {name: value for name, value in literals.items() if "sign-in" in name} == {
        "codex-sign-in-id_token": "placeholder-id-token",
        "codex-sign-in-access_token": "placeholder-access-token",
        "codex-sign-in-refresh_token": "placeholder-refresh-token",
        "codex-sign-in-account_id": "placeholder-account",
    }


def test_an_unusable_chatgpt_sign_in_stops_the_run_without_showing_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = _script()
    bin_dir, log, out = _setup(tmp_path, monkeypatch)
    monkeypatch.setenv("CODEX_AUTH_JSON", "placeholder-not-a-sign-in")
    _fake_codex(bin_dir)

    code = module.main(["--providers", "codex", "--scenarios", "ok", "--out", str(out)])

    assert code == 2
    assert _calls(log) == []
    err = capsys.readouterr().err
    assert "CODEX_AUTH_JSON is set but holds no usable ChatGPT sign-in" in err
    assert "placeholder-not-a-sign-in" not in err


# --- 2. Gemini runs headless outside a trusted directory ---------------------------


def test_gemini_runs_headless_with_the_trust_flag_and_an_isolated_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _script()
    bin_dir, log, out = _setup(tmp_path, monkeypatch)
    _write_fake(bin_dir, "gemini", _FAKE_GEMINI, VERSION=_pinned_versions()["gemini"])

    code = module.main(["--providers", "gemini-cli", "--scenarios", "ok", "--out", str(out)])

    assert code == 0
    assert _index(out)[("gemini-cli", "ok")]["status"] == "captured"
    assert "--skip-trust" in _manifest(out, "gemini-cli", "ok")["command"]
    (call,) = _calls(log)
    assert call["home"] != os.environ["HOME"]
    assert not Path(call["home"]).exists()


# --- 3. A setup that fails ok records no error scenario ----------------------------


def test_a_failed_ok_run_skips_every_scenario_that_needs_a_working_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _script()
    bin_dir, log, out = _setup(tmp_path, monkeypatch)
    monkeypatch.setenv("CAPTURE_RATE_LIMITED_KEY_CODEX", _LIMITED_KEY)
    _fake_codex(bin_dir, broken=True)

    code = module.main(["--providers", "codex", "--out", str(out)])

    assert code == 0
    rows = _index(out)
    assert rows[("codex", "ok")]["status"] == "not_captured"
    for scenario in ("auth_error", "rate_limit", "error_exit0", "truncated"):
        row = rows[("codex", scenario)]
        assert row["status"] == "not_captured", row
        assert "ok" in row["reason"], row
        assert "setup" in row["reason"], row
        assert not _capture(out, "codex", scenario).exists()
    assert len(_calls(log)) == 1, "a scenario ran after the ok run had failed"


def test_ok_runs_first_whatever_order_the_scenarios_are_named_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _script()
    bin_dir, log, out = _setup(tmp_path, monkeypatch)
    _fake_codex(bin_dir, broken=True)

    module.main(["--providers", "codex", "--scenarios", "auth_error,ok", "--out", str(out)])

    assert len(_calls(log)) == 1
    assert not _capture(out, "codex", "auth_error").exists()


def test_an_error_scenario_selected_without_ok_runs_and_says_its_setup_is_unverified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _script()
    bin_dir, _log, out = _setup(tmp_path, monkeypatch)
    _fake_codex(bin_dir)

    code = module.main(["--providers", "codex", "--scenarios", "auth_error", "--out", str(out)])

    assert code == 0
    assert _index(out)[("codex", "auth_error")]["status"] == "captured"
    notes = _manifest(out, "codex", "auth_error")["notes"]
    assert "setup unverified" in notes, notes


def test_truncated_is_cut_from_the_ok_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _script()
    bin_dir, log, out = _setup(tmp_path, monkeypatch)
    _fake_codex(bin_dir)

    code = module.main(["--providers", "codex", "--scenarios", "ok,truncated", "--out", str(out)])

    assert code == 0
    ok_lines = (_capture(out, "codex", "ok") / "stream.ndjson").read_text(encoding="utf-8")
    cut_lines = (_capture(out, "codex", "truncated") / "stream.ndjson").read_text(encoding="utf-8")
    assert 1 <= len(cut_lines.splitlines()) < len(ok_lines.splitlines())
    assert ok_lines.startswith(cut_lines)
    assert "turn.completed" not in cut_lines
    manifest = _manifest(out, "codex", "truncated")
    assert manifest["truncated_by_capture"] is True
    assert manifest["kept_lines"] == len(cut_lines.splitlines())
    assert len(_calls(log)) == 1, "truncated started a second run"


def test_a_short_ok_stream_is_still_cut_before_its_last_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Claude's ok stream had three lines; the first live run 'truncated' none of them."""
    module = _script()
    bin_dir, _log, out = _setup(tmp_path, monkeypatch)
    short = "".join(json.dumps({"type": kind}) + "\n" for kind in ("system", "assistant", "result"))
    _fake_cli(bin_dir, "claude", stdout=short)

    code = module.main(
        ["--providers", "claude-code", "--scenarios", "ok,truncated", "--out", str(out)]
    )

    assert code == 0
    cut = (_capture(out, "claude-code", "truncated") / "stream.ndjson").read_text(encoding="utf-8")
    assert cut.splitlines() == short.splitlines()[:2]


def test_truncated_without_ok_is_skipped_with_a_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _script()
    bin_dir, log, out = _setup(tmp_path, monkeypatch)
    _fake_codex(bin_dir)

    code = module.main(["--providers", "codex", "--scenarios", "truncated", "--out", str(out)])

    assert code == 0
    row = _index(out)[("codex", "truncated")]
    assert row["status"] == "not_captured"
    assert "ok" in row["reason"]
    assert not _calls(log)


# --- 4. Claude Code's ok run reads one file the capture wrote ----------------------

_FAKE_CLAUDE = r"""
import json, os, sys

argv = sys.argv[1:]
if "--version" in argv:
    sys.stdout.write(VERSION + " (Claude Code)\n")
    raise SystemExit(0)
prompt = sys.stdin.read()
cwd = os.getcwd()
note = os.path.join(cwd, NOTE)
seen = open(note, encoding="utf-8").read() if os.path.isfile(note) else None
with open(os.environ["CAPTURE_SETUP_LOG"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps({"argv": argv, "cwd": cwd, "prompt": prompt, "note": seen}) + "\n")
message = {"id": "msg_01Qw3rTy", "role": "assistant", "usage": {"input_tokens": 1, "output_tokens": 1}}
tool = "toolu_01AbCdEfGh"
use = {"type": "tool_use", "id": tool, "name": "Read", "input": {"file_path": note}}
answer = {"type": "tool_result", "tool_use_id": tool, "content": seen or "", "is_error": False}
events = [
    {"type": "system", "subtype": "init", "cwd": cwd},
    {"type": "assistant", "message": dict(message, content=[use]), "wire_tool_inputs": {tool: {}}},
    {"type": "user", "message": {"role": "user", "content": [answer]}, "tool_use_result": {"file": {"filePath": note}}},
    {"type": "assistant", "message": dict(message, id="msg_2", content=[{"type": "text", "text": "OK"}])},
    {"type": "result", "subtype": "success", "result": "OK", "is_error": False},
]
for event in events:
    sys.stdout.write(json.dumps(event) + "\n")
raise SystemExit(0)
"""


def _fake_claude(bin_dir: Path, module: Any) -> None:
    _write_fake(
        bin_dir,
        "claude",
        _FAKE_CLAUDE,
        VERSION=_pinned_versions()["claude"],
        NOTE=module.CLAUDE_OK_READ_FILE,
    )


def test_claude_ok_reads_a_note_the_capture_wrote_into_its_own_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The recorded ok run holds one harmless Read, so the tool-call shapes are recorded too.

    The CLI runs in the scenario's temporary directory, holding a note the
    capture wrote and nothing else, with the product's own argv: the
    ``--disallowedTools`` deny list keeps writes, commands and the web out of
    the run, and no permission-skipping flag is passed.
    """
    module = _script()
    bin_dir, log, out = _setup(tmp_path, monkeypatch)
    _fake_claude(bin_dir, module)

    code = module.main(
        ["--providers", "claude-code", "--scenarios", "ok,truncated", "--out", str(out)]
    )

    assert code == 0
    (call,) = _calls(log)
    assert call["note"] == module.CLAUDE_OK_READ_CONTENT
    assert Path(call["cwd"]) != Path.cwd()
    assert not Path(call["cwd"]).exists(), "the working directory outlived the run"
    assert sorted(path.name for path in tmp_path.rglob(module.CLAUDE_OK_READ_FILE)) == []
    assert module.CLAUDE_OK_READ_FILE in call["prompt"]
    assert "Read" in call["prompt"]
    denied = call["argv"][call["argv"].index("--disallowedTools") + 1].split(",")
    assert {"Bash", "Write", "Edit", "WebFetch"} <= set(denied)
    assert "--dangerously-skip-permissions" not in call["argv"]
    assert _manifest(out, "claude-code", "ok")["command"] == list(
        module.CAPTURE_INVOCATIONS["claude-code"]
    )

    stream = (_capture(out, "claude-code", "ok") / "stream.ndjson").read_text(encoding="utf-8")
    assert call["cwd"] not in stream
    events = [json.loads(line) for line in stream.splitlines()]
    assert [event["type"] for event in events] == [
        "system",
        "assistant",
        "user",
        "assistant",
        "result",
    ]
    init, call_event, answer = events[:3]
    note = "<WORKDIR>/" + module.CLAUDE_OK_READ_FILE
    use = call_event["message"]["content"][0]
    assert init["cwd"] == "<WORKDIR>"
    assert use["input"]["file_path"] == note
    assert answer["tool_use_result"]["file"]["filePath"] == note
    assert answer["message"]["content"][0]["tool_use_id"] == use["id"]
    assert list(call_event["wire_tool_inputs"]) == [use["id"]]
    cut = (_capture(out, "claude-code", "truncated") / "stream.ndjson").read_text(encoding="utf-8")
    assert cut.splitlines() == stream.splitlines()[:-1], "truncated must lose the result"


def test_only_the_claude_code_ok_run_is_asked_to_read_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Other scenarios and other CLIs keep the one-word prompt."""
    module = _script()
    bin_dir, log, out = _setup(tmp_path, monkeypatch)
    _fake_claude(bin_dir, module)

    claude_args = ["--providers", "claude-code", "--scenarios", "auth_error", "--out", str(out)]
    assert module.main(claude_args) == 0

    (call,) = _calls(log)
    assert module.CLAUDE_OK_READ_FILE not in call["prompt"]
    for source in ("codex", "gemini-cli", "opencode"):
        assert module._capture_prompt(source, "ok") == module.CAPTURE_PROMPT


_OPENCODE_KEY = "placeholder-opencode-key-valid"

_FAKE_OPENCODE = r"""
import json, os, sys

argv = sys.argv[1:]
if "--version" in argv:
    sys.stdout.write("opencode v" + VERSION + "\n")
    raise SystemExit(0)
names = ("OPENCODE_API_KEY", "OPENCODE_AUTH_JSON", "OPENCODE_CONFIG", "OPENCODE_CONFIG_DIR",
         "OPENCODE_CONFIG_CONTENT", "OPENCODE_DISABLE_PROJECT_CONFIG", "XDG_DATA_HOME")
seen = {name: os.environ.get(name) for name in names}
seen["listing"] = [os.listdir(seen[name]) for name in ("OPENCODE_CONFIG_DIR", "XDG_DATA_HOME")
                   if seen[name] and os.path.isdir(seen[name])]
with open(os.environ["CAPTURE_SETUP_LOG"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps({"argv": argv, "env": seen}) + "\n")
if seen["OPENCODE_API_KEY"] != VALID:
    sys.stdout.write(json.dumps({"type": "error", "error": {"message": "invalid key"}}) + "\n")
    raise SystemExit(1)
for kind in ("step_start", "text", "step_finish"):
    sys.stdout.write(json.dumps({"type": kind}) + "\n")
"""


def _opencode_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, model: str | None = None
) -> tuple[Path, Path]:
    bin_dir, log, out = _setup(tmp_path, monkeypatch)
    _write_fake(
        bin_dir,
        "opencode",
        _FAKE_OPENCODE,
        VERSION=_script()._pins()["@opencode/cli"],
        VALID=_OPENCODE_KEY,
    )
    monkeypatch.setenv("OPENCODE_API_KEY", _OPENCODE_KEY)
    if model is None:
        monkeypatch.delenv("CAPTURE_MODEL_OPENCODE", raising=False)
    else:
        monkeypatch.setenv("CAPTURE_MODEL_OPENCODE", model)
    return log, out


def test_opencode_gets_each_scenarios_key_in_the_variable_the_product_uses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.agents import opencode

    module = _script()
    log, out = _opencode_setup(tmp_path, monkeypatch)

    assert module.KEY_ENV_BY_SOURCE["opencode"] == opencode.OPENCODE_API_KEY_ENV
    code = module.main(
        ["--providers", "opencode", "--scenarios", "ok,auth_error", "--out", str(out)]
    )

    assert code == 0
    keys = [call["env"]["OPENCODE_API_KEY"] for call in _calls(log)]
    assert keys == [_OPENCODE_KEY, module.INVALID_CAPTURE_KEY]
    index = _index(out)
    assert index["opencode", "ok"]["status"] == "captured"
    assert index["opencode", "auth_error"]["status"] == "captured"
    assert _manifest(out, "opencode", "auth_error")["exit_code"] == 1


def test_opencode_runs_apart_from_the_operators_config_and_sign_ins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _script()
    log, out = _opencode_setup(tmp_path, monkeypatch)
    own = tmp_path / "operator"
    (own / "opencode").mkdir(parents=True)
    for name in ("OPENCODE_CONFIG_DIR", "XDG_DATA_HOME"):
        monkeypatch.setenv(name, str(own))
    monkeypatch.setenv("OPENCODE_CONFIG_CONTENT", '{"plugins": ["operator"]}')
    monkeypatch.setenv("OPENCODE_AUTH_JSON", "placeholder-stored-sign-in")

    assert module.main(["--providers", "opencode", "--scenarios", "ok", "--out", str(out)]) == 0

    (call,) = _calls(log)
    env = call["env"]
    assert env["OPENCODE_AUTH_JSON"] is None
    assert env["OPENCODE_CONFIG_CONTENT"] == "{}"
    assert env["OPENCODE_DISABLE_PROJECT_CONFIG"] == "1"
    assert env["listing"] == [[], []]
    for name in ("OPENCODE_CONFIG", "OPENCODE_CONFIG_DIR", "XDG_DATA_HOME"):
        assert not env[name].startswith(str(own))
        assert not Path(env[name]).exists(), f"{name} outlived the run"


def test_the_opencode_key_is_refused_in_a_recording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _script()
    _opencode_setup(tmp_path, monkeypatch)

    assert module._private_literals(None, [])["opencode-key"] == _OPENCODE_KEY


def test_the_opencode_model_is_passed_and_recorded_except_for_the_unknown_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _script()
    log, out = _opencode_setup(tmp_path, monkeypatch, model="opencode-go/some-model")

    code = module.main(
        ["--providers", "opencode", "--scenarios", "ok,error_exit0", "--out", str(out)]
    )

    assert code == 0
    models = [call["argv"][call["argv"].index("--model") + 1] for call in _calls(log)]
    assert models == ["opencode-go/some-model", module.ERROR_EXIT0_MODEL]
    checked_calls = list(_calls(log))
    assert checked_calls
    assert all(call["argv"].count("--model") == 1 for call in checked_calls)
    assert "--model opencode-go/some-model" in " ".join(_manifest(out, "opencode", "ok")["command"])
