"""Forbidden literals are checked on the text a capture writes, and the run registers its own.

The sanitiser checks every forbidden literal on the rewritten text, the text it
is about to write, not on the text it read: a value the rewrite removes does not
refuse the capture, a value left in (or introduced) does. A refusal names the
literal's label, never its value. The capture script registers the values of
the run it knows to be private (the token, the scratch repository's owner and
name, a non-default API host, the local user name, the home directory and the
host name) before it sends any request, and skips a value shorter than four
characters with a notice that names only its label.

Every value below is an obvious placeholder.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import urllib.parse
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from tests.scripts.test_capture_external_shapes import _env, _fake_cli

if TYPE_CHECKING:
    from types import ModuleType

_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
_REWRITTEN = "POST https://api.github.com/repos/octo-scratch/sandbox-repo/pulls/1/reviews"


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


def _sanitiser() -> ModuleType:
    path = _SCRIPTS / "capture_sanitiser.py"
    spec = importlib.util.spec_from_file_location("capture_sanitiser", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_a_literal_the_rewrite_removes_does_not_refuse() -> None:
    module = _sanitiser()

    try:
        content = module.sanitise_capture(_REWRITTEN, forbid_literals=("octo-scratch",)).content
    except module.SanitisationError as exc:
        pytest.fail(f"a literal the rewrite removes refused the capture: {exc}")

    assert "octo-scratch" not in content
    assert "repos/acme/demo" in content


def test_a_literal_the_rewrite_introduces_is_refused() -> None:
    module = _sanitiser()

    with pytest.raises(module.SanitisationError):
        module.sanitise_capture(_REWRITTEN, forbid_literals=("acme/demo",))


@pytest.mark.parametrize("shape", ["plain", "json", "url"])
def test_a_refusal_names_the_label_and_never_the_value(shape: str) -> None:
    module = _sanitiser()
    value = "zq-private value-7781"
    rendered = {
        "plain": f"note {value}",
        "json": json.dumps({"note": value}),
        "url": f"note {urllib.parse.quote(value, safe='')}",
    }[shape]

    with pytest.raises(module.SanitisationError) as caught:
        module.sanitise_capture(rendered, forbid_literals={"host-name": value})

    assert "host-name" in str(caught.value)
    assert value not in str(caught.value)


# --- the capture script registers the run's private values ---------------------------


def _stream_with(value: str) -> str:
    return '{"type": "result", "result": "seen ' + value + '"}\n'


def _run_capture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *,
    stream: str,
    module: ModuleType | None = None,
) -> tuple[int, str, Path]:
    module = module or _script()
    bin_dir = tmp_path / "bin"
    _fake_cli(bin_dir, "claude", stdout=stream)
    _env(bin_dir, monkeypatch, tmp_path)
    monkeypatch.setattr(module, "_capture_github", lambda *args, **kwargs: None)
    out = tmp_path / "recorded"
    code = module.main(
        [
            "--providers",
            "claude-code",
            "--scenarios",
            "ok",
            "--github-repo",
            "octo-scratch/sandbox-repo",
            "--out",
            str(out),
        ]
    )
    captured = capsys.readouterr()
    return code, captured.out + captured.err, out / "claude-code" / "ok" / "stream.ndjson"


def _private_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, str]:
    """Give the run a value of each kind it must register; return them by label."""
    import getpass
    import socket

    # A home directory outside tmp_path: the pytest-generated segments of a
    # tmp_path would be redacted by the rewrite and hide the value.
    home = "/zq-home-dir"
    monkeypatch.setenv("GH_TOKEN", "zq-token-fixture-0001")
    monkeypatch.setenv("HOME", home)
    monkeypatch.setattr(getpass, "getuser", lambda: "zq-operator-fixture")
    monkeypatch.setattr(socket, "gethostname", lambda: "zq-build-fixture")
    return {
        "github-token": "zq-token-fixture-0001",
        "repository-owner": "octo-scratch",
        "repository-name": "sandbox-repo",
        "user-name": "zq-operator-fixture",
        "home-directory": home,
        "host-name": "zq-build-fixture",
    }


@pytest.mark.parametrize(
    "label",
    [
        "github-token",
        "repository-owner",
        "repository-name",
        "user-name",
        "home-directory",
        "host-name",
    ],
)
def test_each_private_value_of_the_run_refuses_a_capture_that_holds_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    label: str,
) -> None:
    values = _private_run(monkeypatch, tmp_path)
    value = values[label]
    # A bare word survives every rewrite rule; a path is URL-encoded so the path
    # rule does not rewrite it first.
    held = urllib.parse.quote(value, safe="") if label == "home-directory" else value

    code, output, stream = _run_capture(
        tmp_path, monkeypatch, capsys, stream=_stream_with(f"{held} done")
    )

    assert code != 0
    assert label in output
    assert value not in output
    assert not stream.exists()


def test_a_non_default_api_host_is_registered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = _script()
    _private_run(monkeypatch, tmp_path)
    monkeypatch.setattr(module, "GITHUB_API_URL", "https://zq-ghe-host/api/v3", raising=False)

    code, output, stream = _run_capture(
        tmp_path, monkeypatch, capsys, stream=_stream_with("zq-ghe-host answered"), module=module
    )

    assert code != 0
    assert "api-host" in output
    assert "zq-ghe-host" not in output
    assert not stream.exists()


def test_a_clean_capture_is_still_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _private_run(monkeypatch, tmp_path)

    code, _, stream = _run_capture(
        tmp_path, monkeypatch, capsys, stream=_stream_with("nothing private")
    )

    assert code == 0
    assert stream.is_file()


def test_a_short_value_is_skipped_with_a_notice_that_names_only_its_label(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _private_run(monkeypatch, tmp_path)
    monkeypatch.setenv("GH_TOKEN", "q7z")

    code, output, stream = _run_capture(
        tmp_path, monkeypatch, capsys, stream=_stream_with("q7z is short")
    )

    assert code == 0
    assert stream.is_file()
    assert "github-token" in output
    assert "q7z" not in output


# --- case, every written file, common words --------------------------------------------


def test_a_literal_in_another_case_is_refused() -> None:
    module = _sanitiser()

    with pytest.raises(module.SanitisationError) as caught:
        module.sanitise_capture(
            '{"msg": "see ZqOctoCorp/Thing"}', forbid_literals={"repository-owner": "zqoctocorp"}
        )

    assert "repository-owner" in str(caught.value)


def test_an_index_reason_that_holds_a_private_value_is_not_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A CLI whose version output names the user never puts it in the index.

    The output is shown on stderr, withheld there by label; the index reason
    is a fixed sentence, so nothing has to be withheld from a written file and
    the run does not fail for it.
    """
    module = _script()
    _private_run(monkeypatch, tmp_path)
    bin_dir = tmp_path / "bin"
    _fake_cli(bin_dir, "claude", version="built by zq-operator-fixture")
    _env(bin_dir, monkeypatch, tmp_path)
    monkeypatch.setattr(module, "_capture_github", lambda *args, **kwargs: None)
    out = tmp_path / "recorded"

    code = module.main(["--providers", "claude-code", "--scenarios", "ok", "--out", str(out)])
    output = capsys.readouterr()

    assert code == 0
    assert "user-name" in output.err
    index = (out / "index.json").read_text(encoding="utf-8")
    assert "zq-operator-fixture" not in index
    assert "zq-operator-fixture" not in output.out + output.err
    entry = next(row for row in json.loads(index)["captures"] if row["scenario"] == "ok")
    assert entry["status"] == "not_captured"


def test_manifest_notes_that_hold_a_private_value_are_not_written(tmp_path: Path) -> None:
    module = _script()
    sanitiser = sys.modules["capture_sanitiser"]

    with pytest.raises(sanitiser.SanitisationError) as caught:
        module._write_provider_capture(
            tmp_path,
            "claude-code",
            "ok",
            tool_version="1.0.0",
            argv=["claude"],
            exit_code=0,
            stdout='{"type": "result"}\n',
            stderr="",
            truncated=False,
            kept_lines=None,
            notes="drift seen on zq-build-fixture",
            forbid_literals={"host-name": "zq-build-fixture"},
        )

    assert "host-name" in str(caught.value)
    assert not (tmp_path / "claude-code" / "ok" / "manifest.json").exists()


@pytest.mark.parametrize("word", ["user", "User", "runner", "admin", "owner"])
def test_a_private_value_that_is_a_word_of_the_formats_is_not_registered(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    word: str,
) -> None:
    import getpass

    _private_run(monkeypatch, tmp_path)
    monkeypatch.setattr(getpass, "getuser", lambda: word)

    code, output, stream = _run_capture(
        tmp_path,
        monkeypatch,
        capsys,
        stream='{"type": "result", "user": {"login": "x-placeholder", "type": "User"}}\n',
    )

    assert code == 0, output
    assert stream.is_file()
    notice = next(line for line in output.splitlines() if "not registering user-name" in line)
    assert word not in notice.replace("user-name", "")
