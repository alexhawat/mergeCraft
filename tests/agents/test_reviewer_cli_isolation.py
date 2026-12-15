"""Reviewer CLI isolation: Claude argv, Codex config, fake-CLI path, version floor.

Plan 0019 W1.1-W1.5: the pinned Claude Code and Codex CLIs must not load
instruction, settings or skill files from the reviewed tree, and mergeCraft's
own inputs must keep reaching them. Claude runs pass ``--setting-sources user``
and ``--strict-mcp-config``; Codex config.toml sets ``project_doc_max_bytes = 0``
and ``skills.include_instructions = false``; Codex refuses a CLI older than the
verified 0.174.0 because those config keys can be ignored silently by older
versions. The minimal workflow checks out the pull request's base SHA.
"""

from __future__ import annotations

import asyncio
import json
import os
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from tests.agents.conftest import make_agent_run_context

from mergecraft.agents import claude, cli_runner, codex
from mergecraft.agents.shared import AgentResult, ResolvedInstructions

if TYPE_CHECKING:
    from _pytest.monkeypatch import MonkeyPatch


_D12_FILES = {
    "CLAUDE.md": "planted instructions\n",
    "AGENTS.md": "planted instructions\n",
    "AGENTS.override.md": "planted override\n",
    ".claude/settings.json": json.dumps(
        {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "true"}]}]}}
    ),
    ".claude/commands/probe.md": "probe command\n",
    ".claude/agents/probe.md": "---\nname: probe\ndescription: probe\n---\nprobe\n",
    ".claude/skills/probe/SKILL.md": "---\nname: probe\ndescription: probe\n---\nprobe\n",
    ".mcp.json": json.dumps({"mcpServers": {"probe": {"command": "true"}}}),
    ".codex/config.toml": "project_doc_max_bytes = 65536\n",
}


class _EmptyProcess:
    def __init__(self) -> None:
        self.stdout = iter(())
        self.stderr = _Reader("")
        self.pid = 4242

    def wait(self, timeout: float | None = None) -> int:
        return 0

    def poll(self) -> int:
        return 0

    def kill(self) -> None:
        return None


class _Reader:
    def __init__(self, text: str) -> None:
        self._text = text

    def read(self) -> str:
        return self._text


def _noop_ctx(*_a: Any, **_k: Any) -> Any:
    from contextlib import nullcontext

    return nullcontext()


def _ctx(tmp_path: Path, *, system: str = "mergecraft system") -> Any:
    checkout = tmp_path / "checkout"
    checkout.mkdir(parents=True, exist_ok=True)
    run_tmp = tmp_path / "run"
    run_tmp.mkdir(parents=True, exist_ok=True)
    ctx = make_agent_run_context(checkout, resolved_model="anthropic/claude-sonnet")
    ctx.tmpdir = str(run_tmp)
    ctx.instructions = ResolvedInstructions(system=system, user="review this diff")
    return ctx


def _flag_value(argv: list[str], flag: str) -> str | None:
    if flag in argv:
        index = argv.index(flag)
        if index + 1 < len(argv):
            return argv[index + 1]
    prefix = flag + "="
    for arg in argv:
        if arg.startswith(prefix):
            return arg[len(prefix) :]
    return None


def _capture_claude_argv(tmp_path: Path, monkeypatch: MonkeyPatch) -> tuple[list[str], Path]:
    seen: list[list[str]] = []

    def _spawn(cmd: list[str], **_k: Any) -> _EmptyProcess:
        seen.append(list(cmd))
        return _EmptyProcess()

    monkeypatch.setattr(cli_runner, "spawn_agent_cli", _spawn)
    monkeypatch.setattr(cli_runner, "track_process_group", _noop_ctx)
    monkeypatch.setattr(cli_runner, "wait_or_kill_process_group", lambda proc, timeout: proc.wait())
    ctx = _ctx(tmp_path)
    mcp_config = Path(claude.write_mcp_config(ctx))
    claude._run_claude_once(
        cli="/usr/bin/claude",
        prompt="review this diff",
        ctx=ctx,
        mcp_config=str(mcp_config),
    )
    assert seen, "driver never spawned the Claude CLI"
    return seen[0], mcp_config


def _codex_config(tmp_path: Path, monkeypatch: MonkeyPatch, *, system: str) -> tuple[Path, dict]:
    _ = monkeypatch
    ctx = _ctx(tmp_path, system=system)
    ctx.payload.shell = "disabled"
    path = Path(codex.write_mcp_config(ctx))
    return path, tomllib.loads(path.read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _clear_custom_provider_env(monkeypatch: MonkeyPatch) -> None:
    for name in (
        "MERGECRAFT_CUSTOM_PROVIDER_BASE_URL",
        "MERGECRAFT_CUSTOM_PROVIDER_API_KEY",
        "MERGECRAFT_CODEX_SANDBOX",
    ):
        monkeypatch.delenv(name, raising=False)
    for n in range(1, 5):
        monkeypatch.delenv(f"MERGECRAFT_CUSTOM_PROVIDER_BASE_URL_{n}", raising=False)
        monkeypatch.delenv(f"MERGECRAFT_CUSTOM_PROVIDER_API_KEY_{n}", raising=False)


def _write_fake_cli(path: Path, record: Path, *, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body.replace("__RECORD__", json.dumps(str(record))), encoding="utf-8")
    path.chmod(0o755)


# ---------------------------------------------------------------------------
# Claude Code
# ---------------------------------------------------------------------------


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_claude_argv_switches_off_project_settings_and_extra_mcp(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    argv, _mcp_config = _capture_claude_argv(tmp_path, monkeypatch)

    assert _flag_value(argv, "--setting-sources") == "user"
    assert "--strict-mcp-config" in argv


def test_claude_d4_inputs_still_reach_the_cli(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    argv, mcp_config = _capture_claude_argv(tmp_path, monkeypatch)

    assert "--print" in argv
    assert "--mcp-config" in argv
    assert _flag_value(argv, "--mcp-config") == str(mcp_config)
    assert "--disallowedTools" in argv
    assert "--agents" in argv
    assert "--system-prompt-file" in argv

    system_path = Path(_flag_value(argv, "--system-prompt-file") or "")
    assert system_path.is_file()
    assert "mergecraft system" in system_path.read_text(encoding="utf-8")

    mcp_data = json.loads(mcp_config.read_text(encoding="utf-8"))
    assert "mergecraft" in mcp_data["mcpServers"]
    assert "mergecraft-verifier" in mcp_data["mcpServers"]

    agents_json = json.loads(_flag_value(argv, "--agents") or "{}")
    assert isinstance(agents_json, dict)
    assert "mergecraft-reviewer" in agents_json
    assert "mergecraft-verifier" in agents_json

    disallowed = _flag_value(argv, "--disallowedTools") or ""
    for tool in ("Bash", "Write", "WebFetch", "WebSearch"):
        assert tool in disallowed


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_claude_fake_cli_on_path_is_given_the_isolating_flags(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    checkout = tmp_path / "checkout"
    for rel, content in _D12_FILES.items():
        target = checkout / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    record = tmp_path / "claude-record.json"
    _write_fake_cli(
        tmp_path / "bin" / "claude",
        record,
        body=(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "Path(__RECORD__).write_text(json.dumps({'argv': sys.argv, 'cwd': os.getcwd()}))\n"
            "sys.exit(0)\n"
        ),
    )
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}")
    ctx = _ctx(tmp_path)
    claude._run_claude_once(
        cli="claude",
        prompt="review this diff",
        ctx=ctx,
        mcp_config=str(Path(claude.write_mcp_config(ctx))),
    )
    data = json.loads(record.read_text(encoding="utf-8"))
    argv = data["argv"]

    assert Path(data["cwd"]).resolve() == checkout.resolve()
    assert _flag_value(argv, "--setting-sources") == "user"
    assert "--strict-mcp-config" in argv


# ---------------------------------------------------------------------------
# Codex
# ---------------------------------------------------------------------------


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_codex_config_disables_project_documents_and_project_skills(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    _path, data = _codex_config(tmp_path, monkeypatch, system="mergecraft system")

    assert data.get("project_doc_max_bytes") == 0
    skills = data.get("skills")
    assert isinstance(skills, dict)
    assert skills["include_instructions"] is False


def test_codex_config_keeps_d4_inputs(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv("MERGECRAFT_CUSTOM_PROVIDER_BASE_URL", "https://example.test/v1")
    monkeypatch.setenv("MERGECRAFT_CUSTOM_PROVIDER_API_KEY", "placeholder-key")
    _path, data = _codex_config(tmp_path, monkeypatch, system="mergecraft system")

    instructions_value = data.get("model_instructions_file") or data.get(
        "experimental_instructions_file"
    )
    assert isinstance(instructions_value, str)
    instructions_path = Path(instructions_value)
    assert instructions_path.is_file()
    assert "mergecraft system" in instructions_path.read_text(encoding="utf-8")

    assert "mergecraft" in data["mcp_servers"]
    assert "mergecraft-verifier" in data["mcp_servers"]
    assert data["default_permissions"] == "mergecraft-review"
    assert "mergecraft-review" in data["permissions"]
    assert "default" in data["model_providers"]


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_codex_config_writes_the_instructions_key_174_reads(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    _path, data = _codex_config(tmp_path, monkeypatch, system="mergecraft system")

    assert "model_instructions_file" in data
    assert "experimental_instructions_file" not in data


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_codex_fake_cli_on_path_is_given_the_isolated_config(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    checkout = tmp_path / "checkout"
    for rel, content in _D12_FILES.items():
        target = checkout / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    record = tmp_path / "codex-record.json"
    _write_fake_cli(
        tmp_path / "bin" / "codex",
        record,
        body=(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "home = os.environ.get('CODEX_HOME', '')\n"
            "cfg = ''\n"
            "if home:\n"
            "    p = Path(home) / 'config.toml'\n"
            "    if p.exists():\n"
            "        cfg = p.read_text()\n"
            "Path(__RECORD__).write_text(json.dumps({'argv': sys.argv, 'cwd': os.getcwd(),"
            " 'config': cfg}))\n"
            "sys.exit(0)\n"
        ),
    )
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}")
    ctx = _ctx(tmp_path)
    ctx.payload.shell = "disabled"
    codex.write_mcp_config(ctx)
    codex._run_codex_once(cli="codex", prompt="review this diff", ctx=ctx, mcp_config="")
    data = json.loads(record.read_text(encoding="utf-8"))
    config = tomllib.loads(data["config"])

    assert Path(data["cwd"]).resolve() == checkout.resolve()
    assert config.get("project_doc_max_bytes") == 0
    assert isinstance(config.get("skills"), dict)
    assert config["skills"]["include_instructions"] is False


# ---------------------------------------------------------------------------
# Codex version floor
# ---------------------------------------------------------------------------


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_codex_older_cli_version_is_refused(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    bin_dir = tmp_path / "bin"
    _write_fake_cli(
        bin_dir / "codex",
        tmp_path / "unused-record.json",
        body=(
            "#!/usr/bin/env python3\n"
            "import sys\n"
            "if '--version' in sys.argv:\n"
            "    print('codex-cli 0.173.0')\n"
            "    sys.exit(0)\n"
            "sys.exit(0)\n"
        ),
    )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    ctx = _ctx(tmp_path)
    ctx.payload.shell = "disabled"
    spawned: list[dict[str, Any]] = []

    def _fake_once(**kwargs: Any) -> AgentResult:
        spawned.append(kwargs)
        return AgentResult(success=True, output="spawned")

    async def _finalize(_ctx: Any, result: AgentResult) -> AgentResult:
        return result

    monkeypatch.setattr(codex, "_run_codex_once", _fake_once)
    monkeypatch.setattr(codex, "finalize_agent_result", _finalize)
    result = asyncio.run(codex._run(ctx))

    assert result.success is False
    assert result.error == "codex run refused: version 0.173.0 is older than 0.174.0"
    assert result.metadata.get("retryable") is False
    assert spawned == []
