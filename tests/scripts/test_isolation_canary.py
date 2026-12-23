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
