"""The operator capture script writes labelled, sanitised captures (D2 to D7, D15).

Every CLI here is a fake on a temporary ``PATH`` and every GitHub call is an
``httpx.MockTransport``; the script writes only under ``--out``. Nothing in this
module touches a real provider, a real token or a real repository.
"""

from __future__ import annotations

import importlib.util
import json
import os
import stat
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest

if TYPE_CHECKING:
    from types import ModuleType

_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"

_GH_TOKEN = "ghp_" + "A" * 36
_EMAIL = "someone@corp.example"

_OK_STDOUT = (
    '{"type": "system", "api_key": "' + _GH_TOKEN + '"}\n'
    '{"type": "result", "result": "contact ' + _EMAIL + '", '
    '"usage": {"input_tokens": 1, "output_tokens": 1}}\n'
)

_FAKE_CLI = r"""
import json, os, sys

argv = sys.argv[1:]
log = os.environ.get("CAPTURE_ARGV_LOG")
if log:
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(argv) + "\n")
if "--version" in argv:
    sys.stdout.write(VERSION + "\n")
    sys.stdout.flush()
    raise SystemExit(0)
sys.stdout.write(STDOUT)
sys.stdout.flush()
sys.stderr.write(STDERR)
sys.stderr.flush()
raise SystemExit(EXIT_CODE)
"""


def _script() -> ModuleType:
    path = _SCRIPTS / "capture_external_shapes.py"
    assert path.is_file(), "scripts/capture_external_shapes.py is missing"
    spec = importlib.util.spec_from_file_location("capture_external_shapes", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _pinned_versions() -> dict[str, str]:
    """Binary name -> the version the script requires, read through its own ``_pins()``.

    The pin lives in ``docker/agent-clis/package.json``, which Dependabot moves;
    a literal table here would fail every agent-CLI bump until hand-edited.
    """
    module = _script()
    pins = module._pins()
    return {
        module.CAPTURE_INVOCATIONS[source][0]: pins[package]
        for source, package in module.PACKAGE_BY_SOURCE.items()
    }


def _fake_cli(
    bin_dir: Path,
    name: str,
    *,
    version: str | None = None,
    stdout: str = _OK_STDOUT,
    stderr: str = "",
    exit_code: int = 0,
) -> Path:
    """Write an executable fake CLI that records its argv and prints ``stdout``."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = (
        "#!"
        + sys.executable
        + "\n"
        + _FAKE_CLI.replace("VERSION", repr(version or _pinned_versions()[name]))
        .replace("STDOUT", repr(stdout))
        .replace("STDERR", repr(stderr))
        .replace("EXIT_CODE", str(exit_code))
    )
    path = bin_dir / name
    path.write_text(script, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _env(bin_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    log = tmp_path / "argv.log"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CAPTURE_ARGV_LOG", str(log))
    return log


def _capture(out: Path, source: str, scenario: str) -> Path:
    return out / source / scenario


def test_an_ok_capture_is_labelled_and_sanitised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _script()
    bin_dir = tmp_path / "bin"
    _fake_cli(bin_dir, "claude")
    _env(bin_dir, monkeypatch, tmp_path)
    out = tmp_path / "recorded"

    code = module.main(["--providers", "claude-code", "--scenarios", "ok", "--out", str(out)])

    assert code == 0
    directory = _capture(out, "claude-code", "ok")
    stream = (directory / "stream.ndjson").read_text(encoding="utf-8")
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    assert (directory / "stderr.txt").is_file()
    assert manifest["source"] == "claude-code"
    assert manifest["scenario"] == "ok"
    assert manifest["tool_version"] == _pinned_versions()["claude"]
    assert manifest["captured_on"]
    assert manifest["exit_code"] == 0
    assert manifest["command"]
    assert _GH_TOKEN not in stream
    assert _EMAIL not in stream
    assert "@example.invalid" in stream
    assert str(bin_dir) not in json.dumps(manifest)


def test_an_auth_error_keeps_the_exit_code_and_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _script()
    bin_dir = tmp_path / "bin"
    _fake_cli(bin_dir, "claude", stdout="", stderr="invalid x-api-key\n", exit_code=1)
    _env(bin_dir, monkeypatch, tmp_path)
    out = tmp_path / "recorded"

    code = module.main(
        ["--providers", "claude-code", "--scenarios", "auth_error", "--out", str(out)]
    )

    assert code == 0
    directory = _capture(out, "claude-code", "auth_error")
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["exit_code"] == 1
    assert "invalid x-api-key" in (directory / "stderr.txt").read_text(encoding="utf-8")


def test_an_exit_zero_error_event_is_also_filed_under_error_exit0(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _script()
    bin_dir = tmp_path / "bin"
    error_stream = '{"type": "error", "message": "provider refused the request"}\n'
    _fake_cli(bin_dir, "claude", stdout=error_stream, exit_code=0)
    _env(bin_dir, monkeypatch, tmp_path)
    out = tmp_path / "recorded"

    code = module.main(
        ["--providers", "claude-code", "--scenarios", "ok,error_exit0", "--out", str(out)]
    )

    assert code == 0
    directory = _capture(out, "claude-code", "error_exit0")
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["exit_code"] == 0
    assert "error" in (directory / "stream.ndjson").read_text(encoding="utf-8")


def test_a_truncated_capture_keeps_complete_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``truncated`` is cut from the ok stream, so it needs ``ok`` in the same run."""
    module = _script()
    bin_dir = tmp_path / "bin"
    endless = "".join(
        json.dumps({"type": "item.completed", "seq": number}) + "\n" for number in range(2000)
    )
    _fake_cli(bin_dir, "claude", stdout=endless)
    _env(bin_dir, monkeypatch, tmp_path)
    out = tmp_path / "recorded"

    code = module.main(
        ["--providers", "claude-code", "--scenarios", "ok,truncated", "--out", str(out)]
    )

    assert code == 0
    directory = _capture(out, "claude-code", "truncated")
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    lines = (directory / "stream.ndjson").read_text(encoding="utf-8").splitlines()
    assert manifest["truncated_by_capture"] is True
    assert manifest["kept_lines"] == len(lines)
    assert manifest["exit_code"] is None
    assert 1 <= len(lines) < 2000
    for line in lines:
        json.loads(line)


def test_a_cli_version_that_differs_from_the_pin_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _script()
    bin_dir = tmp_path / "bin"
    assert _pinned_versions()["claude"] != "9.9.9", "the drift version must differ from the pin"
    _fake_cli(bin_dir, "claude", version="9.9.9")
    _env(bin_dir, monkeypatch, tmp_path)
    out = tmp_path / "recorded"

    refused = module.main(["--providers", "claude-code", "--scenarios", "ok", "--out", str(out)])

    assert refused != 0
    assert not _capture(out, "claude-code", "ok").exists()
    index = json.loads((out / "index.json").read_text(encoding="utf-8"))
    refused_entry = next(entry for entry in index["captures"] if entry["scenario"] == "ok")
    assert refused_entry["status"] == "not_captured"
    assert "differs from the pin" in refused_entry["reason"]

    allowed = module.main(
        [
            "--providers",
            "claude-code",
            "--scenarios",
            "ok",
            "--out",
            str(out),
            "--allow-version-drift",
        ]
    )

    assert allowed == 0
    manifest = json.loads(
        (_capture(out, "claude-code", "ok") / "manifest.json").read_text(encoding="utf-8")
    )
    assert "9.9.9" in manifest["notes"]


def test_the_pin_is_read_from_the_pins_file_and_a_mismatch_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Synthetic pins, not the live ones: the refusal compares against ``PINS_FILE``.

    The other tests derive the fake CLI's version from the same ``_pins()`` the
    script uses, so on their own they could not tell a script that reads the
    pin from one that ignores it. Here the pins file names a version no real
    release has; a CLI reporting it is captured, and a CLI reporting the live
    pin is refused.
    """
    module = _script()
    live = _pinned_versions()["claude"]
    synthetic = "0.0.7"
    assert live != synthetic
    pins_file = tmp_path / "package.json"
    pins_file.write_text(
        json.dumps({"dependencies": {"@anthropic-ai/claude-code": synthetic}}), encoding="utf-8"
    )
    monkeypatch.setattr(module, "PINS_FILE", pins_file)
    bin_dir = tmp_path / "bin"
    _env(bin_dir, monkeypatch, tmp_path)
    args = ["--providers", "claude-code", "--scenarios", "ok"]

    _fake_cli(bin_dir, "claude", version=synthetic)
    matched = tmp_path / "matched"
    assert module.main([*args, "--out", str(matched)]) == 0
    manifest = json.loads(
        (_capture(matched, "claude-code", "ok") / "manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["tool_version"] == synthetic

    _fake_cli(bin_dir, "claude", version=live)
    drifted = tmp_path / "drifted"
    assert module.main([*args, "--out", str(drifted)]) != 0
    assert not _capture(drifted, "claude-code", "ok").exists()
    index = json.loads((drifted / "index.json").read_text(encoding="utf-8"))
    refused = next(entry for entry in index["captures"] if entry["scenario"] == "ok")
    assert refused["status"] == "not_captured"
    assert refused["reason"] == (
        f"claude {live} differs from the pin {synthetic}; re-run with --allow-version-drift"
    )


def test_a_second_provider_records_its_own_error_exit0_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One provider's derived capture must not decide another provider's index row (WV finding)."""
    module = _script()
    bin_dir = tmp_path / "bin"
    error_stream = '{"type": "error", "message": "provider refused the request"}\n'
    _fake_cli(bin_dir, "claude", stdout=error_stream, exit_code=0)
    _fake_cli(
        bin_dir,
        "codex",
        stdout='{"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}}\n',
    )
    _env(bin_dir, monkeypatch, tmp_path)
    out = tmp_path / "recorded"

    assert (
        module.main(
            [
                "--providers",
                "claude-code,codex",
                "--scenarios",
                "ok,error_exit0",
                "--out",
                str(out),
            ]
        )
        == 0
    )

    index = json.loads((out / "index.json").read_text(encoding="utf-8"))
    rows = {(entry["source"], entry["scenario"]): entry for entry in index["captures"]}
    assert rows[("claude-code", "error_exit0")]["status"] == "captured"
    assert rows[("codex", "error_exit0")]["status"] == "not_captured"
    assert rows[("codex", "error_exit0")]["reason"] != "not selected for this run"
    assert "error event" in rows[("codex", "error_exit0")]["reason"]


def test_the_github_created_review_body_leaks_no_owner_or_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A created review's URL fields carry the real owner and login (round 3 finding)."""
    module = _script()
    created: dict[str, Any] = {
        "id": 4242,
        "html_url": "https://github.com/octo-org/secret-name/pull/7#pullrequestreview-1234567890",
        "user": {
            "id": 4242,
            "login": "alice",
            "html_url": "https://github.com/alice",
            "avatar_url": "https://avatars.githubusercontent.com/u/4242?v=4",
        },
        "state": "COMMENTED",
    }

    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/git/ref/heads/main"):
            return httpx.Response(200, request=request, json={"object": {"sha": "a" * 40}})
        if path.endswith("/git/refs") and request.method == "POST":
            return httpx.Response(201, request=request, json={"ref": "refs/heads/capture"})
        if "/contents/" in path:
            return httpx.Response(201, request=request, json={"commit": {"sha": "b" * 40}})
        if path.endswith("/pulls") and request.method == "POST":
            return httpx.Response(
                201, request=request, json={"number": 7, "head": {"sha": "c" * 40}}
            )
        if path.endswith("/reviews"):
            return httpx.Response(201, request=request, json=created)
        if request.method == "DELETE":
            return httpx.Response(204, request=request)
        return httpx.Response(200, request=request, json={"default_branch": "main"})

    monkeypatch.setattr(
        module,
        "_make_client",
        lambda token: httpx.Client(
            base_url="https://api.github.com", transport=httpx.MockTransport(_handler)
        ),
    )
    monkeypatch.setenv("GH_TOKEN", "public-parser-fixture")
    _env(tmp_path / "bin", monkeypatch, tmp_path)
    out = tmp_path / "recorded"

    code = module.main(
        [
            "--github-repo",
            "octo-scratch/sandbox-repo",
            "--scenarios",
            "review_created",
            "--out",
            str(out),
        ]
    )

    assert code == 0
    body = json.loads(
        (_capture(out, "github-rest", "review_created") / "response.json").read_text(
            encoding="utf-8"
        )
    )
    before_fragment, fragment = body["html_url"].split("#", 1)
    assert before_fragment == "https://github.com/acme/demo/pull/7"
    assert fragment.startswith("pullrequestreview-")
    assert body["user"]["html_url"] == f"https://github.com/{body['user']['login']}"
    avatar_tail = body["user"]["avatar_url"].rsplit("/u/", 1)[-1].split("?")[0]
    assert int(avatar_tail) == body["user"]["id"]
    rendered = json.dumps(body)
    assert "octo-org" not in rendered
    assert "secret-name" not in rendered
    assert "alice" not in rendered
    assert "1234567890" not in rendered


def test_an_ok_run_that_exits_non_zero_is_not_a_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A non-zero exit is not the ok shape (round 1 Minor finding)."""
    module = _script()
    bin_dir = tmp_path / "bin"
    _fake_cli(bin_dir, "claude", stdout="", stderr="crashed\n", exit_code=9)
    _env(bin_dir, monkeypatch, tmp_path)
    out = tmp_path / "recorded"

    code = module.main(["--providers", "claude-code", "--scenarios", "ok", "--out", str(out)])

    assert code == 0
    assert not _capture(out, "claude-code", "ok").exists()
    index = json.loads((out / "index.json").read_text(encoding="utf-8"))
    row = next(entry for entry in index["captures"] if entry["scenario"] == "ok")
    assert row["status"] == "not_captured"
    assert "exited 9" in row["reason"]


def test_a_422_scenario_does_not_accept_a_server_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each scenario records only the status it names (round 1 Minor finding)."""
    module = _script()
    server_error: dict[str, Any] = {"message": "Server Error"}

    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/git/ref/heads/main"):
            return httpx.Response(200, request=request, json={"object": {"sha": "a" * 40}})
        if path.endswith("/git/refs") and request.method == "POST":
            return httpx.Response(201, request=request, json={"ref": "refs/heads/capture"})
        if "/contents/" in path:
            return httpx.Response(201, request=request, json={"commit": {"sha": "b" * 40}})
        if path.endswith("/pulls") and request.method == "POST":
            return httpx.Response(
                201, request=request, json={"number": 7, "head": {"sha": "c" * 40}}
            )
        if path.endswith("/reviews"):
            return _refusal(request, 500, server_error)
        if request.method == "DELETE":
            return httpx.Response(204, request=request)
        return httpx.Response(200, request=request, json={"default_branch": "main"})

    monkeypatch.setattr(
        module,
        "_make_client",
        lambda token: httpx.Client(
            base_url="https://api.github.com", transport=httpx.MockTransport(_handler)
        ),
    )
    monkeypatch.setenv("GH_TOKEN", "public-parser-fixture")
    _env(tmp_path / "bin", monkeypatch, tmp_path)
    out = tmp_path / "recorded"

    code = module.main(
        [
            "--github-repo",
            "octo-scratch/sandbox-repo",
            "--scenarios",
            "review_422_unanchorable",
            "--out",
            str(out),
        ]
    )

    assert code == 0
    assert not _capture(out, "github-rest", "review_422_unanchorable").exists()


def test_the_mergecraft_repository_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _script()
    _env(tmp_path / "bin", monkeypatch, tmp_path)

    code = module.main(
        [
            "--github-repo",
            "alexhawat/mergeCraft",
            "--scenarios",
            "review_422_unanchorable",
            "--out",
            str(tmp_path / "recorded"),
        ]
    )

    assert code != 0
    assert not (tmp_path / "recorded" / "github-rest").exists()


def _refusal(
    request: httpx.Request,
    status: int,
    body: dict[str, Any],
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    """Build a scripted GitHub refusal without an inline external-shape literal."""
    return httpx.Response(status, request=request, json=body, headers=headers or {})


def test_the_github_flow_records_a_refused_review_and_cleans_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _script()
    seen: list[tuple[str, str]] = []
    refusal: dict[str, Any] = {"message": "Unprocessable Entity"}
    refusal["errors"] = ["Pull request review thread line must be part of the diff"]

    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        seen.append((request.method, path))
        if path.endswith("/git/refs") and request.method == "POST":
            return httpx.Response(
                201, request=request, json={"ref": "refs/heads/mergecraft-capture"}
            )
        if "/contents/" in path:
            return httpx.Response(201, request=request, json={"content": {"sha": "b" * 40}})
        if path.endswith("/pulls") and request.method == "POST":
            return httpx.Response(
                201, request=request, json={"number": 7, "head": {"sha": "c" * 40}}
            )
        if path.endswith("/reviews"):
            return _refusal(request, 422, refusal, {"retry-after": "1"})
        if request.method == "DELETE":
            return httpx.Response(204, request=request)
        return httpx.Response(200, request=request, json={"number": 7})

    monkeypatch.setattr(
        module,
        "_make_client",
        lambda token: httpx.Client(
            base_url="https://api.github.com", transport=httpx.MockTransport(_handler)
        ),
    )
    monkeypatch.setenv("GH_TOKEN", "public-parser-fixture")
    _env(tmp_path / "bin", monkeypatch, tmp_path)
    out = tmp_path / "recorded"

    code = module.main(
        [
            "--github-repo",
            "octo-scratch/sandbox-repo",
            "--scenarios",
            "review_422_unanchorable",
            "--out",
            str(out),
        ]
    )

    assert code == 0
    directory = _capture(out, "github-rest", "review_422_unanchorable")
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    body = json.loads((directory / "response.json").read_text(encoding="utf-8"))
    assert manifest["http_status"] == 422
    assert manifest["headers"]["retry-after"] == "1"
    assert "x-request-id" not in manifest["headers"]
    assert body["message"]
    assert any(method == "PATCH" and "/pulls/" in path for method, path in seen), seen
    assert any(method == "DELETE" and "/git/refs/" in path for method, path in seen), seen


def test_the_index_names_every_scenario(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _script()
    bin_dir = tmp_path / "bin"
    _fake_cli(bin_dir, "claude")
    _env(bin_dir, monkeypatch, tmp_path)
    out = tmp_path / "recorded"

    assert module.main(["--providers", "claude-code", "--scenarios", "ok", "--out", str(out)]) == 0

    index = json.loads((out / "index.json").read_text(encoding="utf-8"))
    entries = {(entry["source"], entry["scenario"]): entry for entry in index["captures"]}
    assert entries[("claude-code", "ok")]["status"] == "captured"
    uncaptured = [entry for entry in index["captures"] if entry["status"] == "not_captured"]
    assert uncaptured, "the index never records why a scenario was not captured"
    assert all(entry.get("reason") for entry in uncaptured)


def test_dry_run_prints_a_command_per_scenario_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = _script()
    _env(tmp_path / "bin", monkeypatch, tmp_path)
    out = tmp_path / "recorded"

    code = module.main(
        [
            "--dry-run",
            "--providers",
            "claude-code",
            "--github-repo",
            "octo-scratch/sandbox-repo",
            "--out",
            str(out),
        ]
    )

    printed = capsys.readouterr()
    assert code == 0
    assert not out.exists()
    assert "claude-code/ok" in printed.out
    assert "github-rest/review_422_unanchorable" in printed.out
    assert "<PROMPT>" in printed.out


def test_nothing_is_written_outside_the_output_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _script()
    bin_dir = tmp_path / "bin"
    _fake_cli(bin_dir, "claude")
    _env(bin_dir, monkeypatch, tmp_path)
    out = tmp_path / "recorded"

    assert module.main(["--providers", "claude-code", "--scenarios", "ok", "--out", str(out)]) == 0

    outside = [
        path
        for path in tmp_path.rglob("*")
        if path.is_file()
        and path.name != "argv.log"
        and not path.is_relative_to(out)
        and not path.is_relative_to(bin_dir)
    ]
    assert not outside


class _FakeGitHub:
    """A scratch repository that keeps GitHub's ref and contents contracts.

    Creating a ref that already exists is refused with 422. Updating an existing
    file without the current blob ``sha`` is refused with 422; a matching ``sha``
    writes a new commit and advances the branch head. A review is accepted with
    ``review_status`` on any commit of the pull request, the head or an earlier
    one, as the first live run recorded (200), and refused with 422 on a commit
    that is not part of it.
    """

    def __init__(self, *, existing_refs: set[str] | None = None, review_status: int = 200) -> None:
        self.review_status = review_status
        self.refs: dict[str, str] = dict.fromkeys(existing_refs or set(), "f" * 40)
        self.blob_shas: list[str] = []
        self.heads: list[str] = []
        self.created_refs: list[str] = []
        self.seen: list[tuple[str, str]] = []
        self.content_puts: list[dict[str, Any]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.seen.append((request.method, path))
        body = json.loads(request.content) if request.content else {}
        if request.method == "GET" and path.endswith("/git/ref/heads/main"):
            return httpx.Response(200, request=request, json={"object": {"sha": "a" * 40}})
        if request.method == "POST" and path.endswith("/git/refs"):
            ref = body["ref"]
            if ref in self.refs:
                return _refusal(request, 422, {"message": "Reference already exists"})
            self.refs[ref] = body["sha"]
            self.created_refs.append(ref)
            return httpx.Response(201, request=request, json={"ref": ref})
        if request.method == "PUT" and "/contents/" in path:
            self.content_puts.append(body)
            if self.blob_shas and body.get("sha") != self.blob_shas[-1]:
                return _refusal(request, 422, {"message": "sha wasn't supplied"})
            number = len(self.heads) + 1
            self.blob_shas.append(f"{number:x}" * 40)
            commit = f"{number + 1:x}" * 40
            self.heads.append(commit)
            status = 201 if number == 1 else 200
            return httpx.Response(
                status,
                request=request,
                json={"content": {"sha": self.blob_shas[-1]}, "commit": {"sha": commit}},
            )
        if request.method == "POST" and path.endswith("/pulls"):
            return httpx.Response(
                201, request=request, json={"number": 7, "head": {"sha": self.heads[-1]}}
            )
        if path.endswith("/reviews"):
            if body.get("commit_id") not in self.heads:
                return _refusal(request, 422, {"message": "Unprocessable Entity"})
            return httpx.Response(
                self.review_status, request=request, json={"id": 1, "state": "COMMENTED"}
            )
        if request.method == "DELETE":
            return httpx.Response(204, request=request)
        return httpx.Response(200, request=request, json={"default_branch": "main"})


def _run_against(
    fake: _FakeGitHub,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
) -> tuple[int, Path]:
    module = _script()
    monkeypatch.setattr(
        module,
        "_make_client",
        lambda token: httpx.Client(
            base_url="https://api.github.com", transport=httpx.MockTransport(fake.handler)
        ),
    )
    monkeypatch.setenv("GH_TOKEN", "public-parser-fixture")
    _env(tmp_path / "bin", monkeypatch, tmp_path)
    out = tmp_path / "recorded"
    code = module.main(
        ["--github-repo", "octo-scratch/sandbox-repo", "--scenarios", scenario, "--out", str(out)]
    )
    return code, out


def test_a_refused_ref_creation_aborts_without_deleting_any_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A branch this run did not create is never deleted by its cleanup."""
    fake = _FakeGitHub()

    def _refuse_every_ref(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/git/refs"):
            fake.seen.append((request.method, request.url.path))
            return _refusal(request, 422, {"message": "Reference already exists"})
        return _FakeGitHub.handler(fake, request)

    monkeypatch.setattr(fake, "handler", _refuse_every_ref)

    code, out = _run_against(fake, tmp_path, monkeypatch, "review_created")

    assert code != 0
    checked_items = list(fake.seen)
    assert checked_items
    assert not any(method == "DELETE" for method, _ in checked_items), fake.seen
    checked_items = list(fake.seen)
    assert checked_items
    assert not any("/contents/" in path or path.endswith("/pulls") for _, path in checked_items)
    assert not _capture(out, "github-rest", "review_created").exists()


def test_each_run_creates_and_deletes_only_its_own_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A branch left by an earlier run does not collide with, or get deleted by, this run."""
    fake = _FakeGitHub(existing_refs={"refs/heads/mergecraft-capture"})

    code, _ = _run_against(fake, tmp_path, monkeypatch, "review_created")

    assert code == 0
    assert len(fake.created_refs) == 1
    created = fake.created_refs[0]
    assert created != "refs/heads/mergecraft-capture"
    deleted = [path for method, path in fake.seen if method == "DELETE"]
    assert deleted == [f"/repos/octo-scratch/sandbox-repo/git/{created}"]


def test_the_stale_commit_scenario_advances_the_head_and_records_the_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second write is an update, so it carries the blob sha and moves the head.

    GitHub accepts a review on an earlier commit of the pull request (the first
    live run got 200, not 422); the capture records that answer and its status.
    """
    fake = _FakeGitHub()

    code, out = _run_against(fake, tmp_path, monkeypatch, "review_stale_commit")

    assert code == 0
    assert len(fake.content_puts) == 2
    assert "sha" not in fake.content_puts[0]
    assert fake.content_puts[1]["sha"] == fake.blob_shas[0]
    assert len(fake.heads) == 2
    manifest = json.loads(
        (_capture(out, "github-rest", "review_stale_commit") / "manifest.json").read_text(
            encoding="utf-8"
        )
    )
    assert manifest["http_status"] == 200


@pytest.mark.parametrize("status", [200, 201])
def test_a_created_review_is_captured_with_the_status_github_sent(
    status: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GitHub answered a created review with 200 in the first live run; 201 is accepted too."""
    fake = _FakeGitHub(review_status=status)

    code, out = _run_against(fake, tmp_path, monkeypatch, "review_created")

    assert code == 0
    manifest = json.loads(
        (_capture(out, "github-rest", "review_created") / "manifest.json").read_text(
            encoding="utf-8"
        )
    )
    assert manifest["http_status"] == status
    index = json.loads((out / "index.json").read_text(encoding="utf-8"))
    row = next(entry for entry in index["captures"] if entry["scenario"] == "review_created")
    assert row["status"] == "captured"


def test_a_review_on_a_commit_outside_the_pull_request_still_expects_422(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _FakeGitHub()

    code, out = _run_against(fake, tmp_path, monkeypatch, "review_422_commit_not_in_pr")

    assert code == 0
    manifest = json.loads(
        (_capture(out, "github-rest", "review_422_commit_not_in_pr") / "manifest.json").read_text(
            encoding="utf-8"
        )
    )
    assert manifest["http_status"] == 422
