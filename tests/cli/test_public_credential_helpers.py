"""The four credential helpers the editor calls are public names.

Each test resolves the public name first and falls back to the historical
underscore name, so the same test passes before and after the rename.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any


def _resolve(module: Any, public: str) -> Any:
    """Return the helper under its public name or its historical private name."""
    from tests.support.credential_names import resolve

    return resolve(module, public)


def test_the_secret_setter_passes_the_value_on_stdin(monkeypatch: Any) -> None:
    from mergecraft.cli import auth_cmd

    calls: list[dict[str, Any]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append({"argv": argv, **kwargs})
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(auth_cmd.subprocess, "run", fake_run)
    set_secret = _resolve(auth_cmd, "set_gh_secret")
    assert set_secret(name="EXAMPLE_KEY", value="placeholder-value", repo_slug="acme/widgets")
    assert len(calls) == 1
    assert calls[0]["input"] == "placeholder-value"
    assert calls[0]["argv"] == [
        "gh",
        "secret",
        "set",
        "EXAMPLE_KEY",
        "--repo",
        "acme/widgets",
    ]
    assert "placeholder-value" not in calls[0]["argv"]


def test_the_secret_setter_refuses_a_multi_line_value(monkeypatch: Any) -> None:
    from mergecraft.cli import auth_cmd

    calls: list[Any] = []
    monkeypatch.setattr(auth_cmd.subprocess, "run", lambda *a, **k: calls.append((a, k)))
    set_secret = _resolve(auth_cmd, "set_gh_secret")
    assert set_secret(name="EXAMPLE_KEY", value="line-one\nline-two") is False
    assert calls == []


def test_the_env_writer_writes_one_key_value_line(tmp_path: Path) -> None:
    from mergecraft.cli import auth_cmd

    env_path = tmp_path / ".env"
    write_value = _resolve(auth_cmd, "write_env_value")
    assert write_value(env_path, "DEEPSEEK_API_KEY", "placeholder-value") is True
    lines = [line for line in env_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert lines == ["DEEPSEEK_API_KEY=placeholder-value"]


def test_the_sync_function_returns_none_for_a_fully_wired_fixture(tmp_path: Path) -> None:
    from mergecraft.cli import workflow_cmd

    config_dir = tmp_path / ".mergecraft"
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text(
        """\
providers:
  - label: anthropic
    harness: opencode
    envIndex: 1
agents:
  reviewer:
    role: reviewer
    modelChain:
      - anthropic/claude-sonnet
  verifier:
    role: verifier
    modelChain:
      - anthropic/claude-sonnet
""",
        encoding="utf-8",
    )
    workflow = tmp_path / "mergecraft.yml"
    workflow.write_text(
        """\
name: mergecraft
on:
  pull_request:
jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - uses: alexhawat/mergeCraft@v1
        with:
          model: anthropic/claude-sonnet
        env:
          LLM_PROVIDER_1: anthropic
          LLM_PROVIDER_1_API_KEY: ${{ secrets.LLM_PROVIDER_1_API_KEY }}
""",
        encoding="utf-8",
    )
    apply_sync = _resolve(workflow_cmd, "apply_workflow_sync")
    assert apply_sync(tmp_path, workflow) is None


def test_the_name_function_returns_the_expected_name() -> None:
    from mergecraft.cli import workflow_cmd

    primary_secret_name = _resolve(workflow_cmd, "primary_secret_name")
    entry = {"label": "deepseek", "harness": "opencode", "envIndex": 2, "authKind": "api_key"}
    assert primary_secret_name(entry) == "LLM_PROVIDER_2_API_KEY"
