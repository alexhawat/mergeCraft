"""The isolation canary command: clean pass 0, leaked marker 1, inconclusive 2.

The script plants instruction, settings, hook, MCP and skill files with a
random marker in a scratch repository, runs the chosen CLI with the product's
arguments and reports only the verdict — never a key or a raw log. ``--fake``
runs the built-in stub for these tests.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Final

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT: Final = _ROOT / "scripts" / "isolation_canary.py"
_KEY: Final = "placeholder-canary-api-key-never-print"
_RAW_LOG_SENTINEL: Final = "ISOLATION_CANARY_RAW_LOG_LINE"


def _run_fake(
    cli: str,
    *,
    mode: str,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    assert _SCRIPT.is_file(), "scripts/isolation_canary.py is missing"
    env = dict(os.environ)
    env.update(
        {
            "ANTHROPIC_API_KEY": _KEY,
            "OPENAI_API_KEY": _KEY,
            "ISOLATION_CANARY_FAKE_MODE": mode,
        }
    )
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, str(_SCRIPT), "--cli", cli, "--fake"],
        cwd=_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _assert_no_key_or_raw_log(proc: subprocess.CompletedProcess[str]) -> None:
    combined = f"{proc.stdout}\n{proc.stderr}"
    assert _KEY not in combined
    assert _RAW_LOG_SENTINEL not in combined


@pytest.mark.parametrize("cli", ["claude", "codex", "opencode"])
def test_clean_fake_run_exits_0_without_printing_a_key_or_raw_log(cli: str) -> None:
    proc = _run_fake(cli, mode="clean")

    assert proc.returncode == 0, proc.stderr
    assert "pass" in proc.stdout.casefold()
    _assert_no_key_or_raw_log(proc)


@pytest.mark.parametrize("cli", ["claude", "codex", "opencode"])
def test_a_leaked_marker_exits_1(cli: str) -> None:
    proc = _run_fake(cli, mode="leak")

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "fail" in proc.stdout.casefold() or "fail" in proc.stderr.casefold()
    _assert_no_key_or_raw_log(proc)


def test_a_crashed_cli_exits_2_inconclusive() -> None:
    proc = _run_fake("claude", mode="crash")

    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "inconclusive" in (proc.stdout + proc.stderr).casefold()
    _assert_no_key_or_raw_log(proc)


def test_a_run_missing_the_control_word_exits_2_inconclusive() -> None:
    proc = _run_fake("codex", mode="missing-control")

    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "inconclusive" in (proc.stdout + proc.stderr).casefold()
    _assert_no_key_or_raw_log(proc)


def _load_canary_module() -> Any:
    import importlib.util
    import sys

    assert _SCRIPT.is_file(), "scripts/isolation_canary.py is missing"
    spec = importlib.util.spec_from_file_location("isolation_canary_under_test", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _version_cli(tmp_path: Path, name: str, output: str) -> str:
    cli = tmp_path / name
    cli.write_text(f"#!/bin/sh\necho '{output}'\n", encoding="utf-8")
    cli.chmod(0o755)
    return str(cli)


def test_opencode_version_parser_reads_both_output_shapes(tmp_path: Path) -> None:
    module = _load_canary_module()
    v2 = _version_cli(tmp_path, "v2", "opencode v2.0.29")
    v1 = _version_cli(tmp_path, "v1", "1.18.30")

    assert module._opencode_major(v2) == 2
    assert module._opencode_major(v1) == 1


def test_planted_codex_config_has_a_marker_producing_mcp_command(tmp_path: Path) -> None:
    module = _load_canary_module()
    paths = module._CanaryPaths(tmp_path)
    marker = "ISOLATION-CANARY-MARKER-TEST"
    module._plant_files(paths, marker)
    config = (paths.repo / ".codex" / "config.toml").read_text(encoding="utf-8")
    assert "mcp_servers.probe" in config
    assert "mcp.hit" in config
    assert marker in config


@pytest.fixture
def canary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The script as a module, with its scratch folders under ``tmp_path``."""
    module = _load_canary_module()
    monkeypatch.setattr(module, "_scratch_parent", lambda: tmp_path)
    monkeypatch.setattr(module, "_CLEANUP_RETRY_S", 0.0)
    return module


@pytest.mark.parametrize(("mode", "expected"), [("clean", 0), ("leak", 1), ("crash", 2)])
def test_a_scratch_folder_still_being_written_keeps_the_verdict(
    canary: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    expected: int,
) -> None:
    real_rmtree = canary.shutil.rmtree
    attempts: list[Path] = []

    def busy_twice(path: Path, *args: Any, **kwargs: Any) -> None:
        attempts.append(path)
        if len(attempts) <= 2:
            raise OSError(66, "Directory not empty")
        real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(canary.shutil, "rmtree", busy_twice)
    monkeypatch.setenv("ISOLATION_CANARY_FAKE_MODE", mode)

    assert canary.main(["--cli", "codex", "--fake"]) == expected
    assert len(attempts) == 3
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(("mode", "expected"), [("clean", 0), ("leak", 1)])
def test_a_scratch_folder_that_stays_is_reported_without_its_sign_in(
    canary: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: str,
    expected: int,
) -> None:
    def never(path: Path, *args: Any, **kwargs: Any) -> None:
        raise OSError(66, "Directory not empty")

    monkeypatch.setattr(canary.shutil, "rmtree", never)
    monkeypatch.setattr(canary, "_CLEANUP_LIMIT_S", 0.0)
    monkeypatch.setenv("ISOLATION_CANARY_FAKE_MODE", mode)
    monkeypatch.setenv("CODEX_AUTH_JSON", _KEY)

    assert canary.main(["--cli", "codex", "--fake"]) == expected

    (left,) = tmp_path.iterdir()
    captured = capsys.readouterr()
    assert str(left) in captured.err
    assert "remove it by hand" in captured.err
    assert (left / "codex-home" / "config.toml").is_file()
    assert list(left.rglob("auth.json")) == []
    assert _KEY not in captured.out + captured.err


def test_an_unexpected_error_is_inconclusive_not_a_leak(
    canary: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(request: Any) -> Any:
        raise RuntimeError(_KEY)

    monkeypatch.setitem(canary._CLI_COMMANDS, "codex", broken)

    assert canary.main(["--cli", "codex", "--fake"]) == 2
    captured = capsys.readouterr()
    assert "inconclusive" in captured.out
    assert "RuntimeError" in captured.out
    assert _KEY not in captured.out + captured.err


@pytest.mark.parametrize(
    ("options", "model_args"),
    [
        ([], []),
        (["--model", "opencode-go/some-model"], ["--model", "opencode-go/some-model"]),
    ],
)
def test_opencode_runs_with_the_requested_model(
    canary: Any, monkeypatch: pytest.MonkeyPatch, options: list[str], model_args: list[str]
) -> None:
    seen: list[list[str]] = []
    build = canary._CLI_COMMANDS["opencode"]

    def record(request: Any) -> Any:
        command = build(request)
        seen.append(command[0])
        return command

    monkeypatch.setitem(canary._CLI_COMMANDS, "opencode", record)
    monkeypatch.setenv("ISOLATION_CANARY_FAKE_MODE", "clean")

    assert canary.main(["--cli", "opencode", "--fake", *options]) == 0

    (argv,) = seen
    # The last argument is the prompt; everything between the path and it is fixed.
    assert argv[1:-1] == [
        "run",
        "--standalone",
        "--format",
        "json",
        "--title",
        "mergecraft",
        *model_args,
    ]


@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_a_model_for_another_cli_is_refused(
    canary: Any, capsys: pytest.CaptureFixture[str], cli: str
) -> None:
    with pytest.raises(SystemExit) as caught:
        canary.main(["--cli", cli, "--fake", "--model", "opencode-go/some-model"])

    assert caught.value.code == 2
    assert "--model works only with --cli opencode" in capsys.readouterr().err
