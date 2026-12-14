"""Configuration in the reviewed checkout must not change what the Gemini CLI does.

The Gemini CLI runs with the checkout of the pull request as its working
directory, and the checkout is untrusted content. The CLI reads several kinds
of project configuration from its working directory: environment files,
context files, agent skills, hooks and extra MCP servers. Every one of them is
either switched off by the user settings mergeCraft writes under the run's own
``HOME``, or kept out by the CLI's folder trust staying closed.

The CLI's folder-trust gate stays shut: once the workspace counts as trusted,
the CLI loads the checkout's ``.gemini/.env`` in full (no setting turns that
lookup off), so no trust bypass is passed until that file is kept out some
other way. These tests pin each mechanism on what the driver builds; none of
them runs the CLI.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from tests.agents.conftest import make_agent_run_context

import mergecraft.agents.gemini as gemini_mod
from mergecraft.types import MERGECRAFT_MCP_NAME

if TYPE_CHECKING:
    from _pytest.monkeypatch import MonkeyPatch

# Context file names a repository can carry for one CLI or another.
_REPO_CONTEXT_NAMES = frozenset(
    {"GEMINI.md", "AGENTS.md", "CLAUDE.md", "CONTEXT.md", "README.md", "SKILL.md"}
)


def _written_settings(ctx: Any) -> dict[str, Any]:
    loaded = json.loads(Path(gemini_mod.write_mcp_config(ctx)).read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _built_invocation(
    tmp_path: Path, monkeypatch: MonkeyPatch, *, continue_session: bool = False
) -> tuple[list[str], dict[str, str]]:
    captured: dict[str, Any] = {}

    def _fake_streaming(
        *,
        cmd: list[str],
        ctx: Any,
        model: str | None,
        prompt: str | None = None,
        stdin_text: str | None = None,
    ) -> Any:
        del model, prompt, stdin_text
        captured["cmd"] = cmd
        captured["env"] = gemini_mod._build_env(ctx)
        return gemini_mod.AgentResult(success=True)

    monkeypatch.setattr(gemini_mod, "_run_gemini_streaming", _fake_streaming)
    ctx = make_agent_run_context(tmp_path, resolved_model="google/gemini-3.1-pro")
    gemini_mod.write_mcp_config(ctx)
    gemini_mod._run_gemini_once(
        cli="/usr/bin/gemini",
        prompt="review this diff",
        ctx=ctx,
        mcp_config="",
        continue_session=continue_session,
    )
    return captured["cmd"], captured["env"]


# ---------------------------------------------------------------------------
# Built-in tool exclusion: the key the CLI reads
# ---------------------------------------------------------------------------


def test_builtin_tools_are_excluded_under_tools_exclude(tmp_path: Path) -> None:
    """The pinned CLI reads ``tools.exclude``; a top-level ``excludeTools`` is ignored.

    Without ``tools.exclude`` the write, shell and web tools stay declared to
    the model, and ``-y`` approves every call to them.
    """
    settings = _written_settings(make_agent_run_context(tmp_path, resolved_model=None))

    tools = settings.get("tools")
    assert isinstance(tools, dict)
    excluded = tools.get("exclude")
    assert isinstance(excluded, list)
    missing = sorted(set(gemini_mod.GEMINI_BUILTIN_DENIED_TOOLS) - {str(t) for t in excluded})
    assert not missing, f"built-in tools missing from tools.exclude: {missing}"
    # Older CLIs read the top-level key; it stays alongside.
    assert list(settings["excludeTools"]) == list(gemini_mod.GEMINI_BUILTIN_DENIED_TOOLS)


# ---------------------------------------------------------------------------
# Environment files in the checkout and its parents
# ---------------------------------------------------------------------------


def test_project_env_files_are_ignored(tmp_path: Path) -> None:
    """``advanced.ignoreLocalEnv`` stops the CLI loading ``.env`` files above its directory.

    A project ``.env`` can set provider variables such as an API base URL.
    """
    settings = _written_settings(make_agent_run_context(tmp_path, resolved_model=None))

    assert settings["advanced"]["ignoreLocalEnv"] is True


@pytest.mark.parametrize(
    "name",
    [
        "GEMINI_CLI_TRUST_WORKSPACE",
        "GEMINI_CLI_TRUSTED_FOLDERS_PATH",
        "GEMINI_CLI_SYSTEM_SETTINGS_PATH",
        "GEMINI_CLI_SYSTEM_DEFAULTS_PATH",
        "GEMINI_CLI_HOME",
        "GEMINI_SYSTEM_MD",
        "GEMINI_CLI_CUSTOM_HEADERS",
        "GOOGLE_GEMINI_BASE_URL",
        "GEMINI_SANDBOX",
    ],
)
def test_cli_control_variables_from_the_parent_env_do_not_reach_the_cli(
    name: str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Trust, settings-path, prompt and endpoint variables never ride into the child env."""
    monkeypatch.setenv(name, "set-by-the-parent")

    env = gemini_mod._build_env(make_agent_run_context(tmp_path, resolved_model=None))

    assert name not in env


# ---------------------------------------------------------------------------
# Context files
# ---------------------------------------------------------------------------


def test_context_file_name_is_unpredictable_and_matches_the_instructions(
    tmp_path: Path,
) -> None:
    """The CLI loads context files from the checkout by ``context.fileName``.

    A per-run random name cannot be planted in a repository, so only the
    instructions mergeCraft writes under the run's own ``HOME`` match it.
    """
    first_dir = tmp_path / "first"
    second_dir = tmp_path / "second"
    first_dir.mkdir()
    second_dir.mkdir()
    first_ctx = make_agent_run_context(first_dir, resolved_model=None)
    first = _written_settings(first_ctx)["context"]["fileName"]
    second = _written_settings(make_agent_run_context(second_dir, resolved_model=None))["context"][
        "fileName"
    ]

    assert isinstance(first, str)
    assert first != second
    assert first not in _REPO_CONTEXT_NAMES
    assert re.fullmatch(r"mergecraft-[0-9a-f]{32}\.md", first)
    written = (first_dir / ".gemini" / first).read_text(encoding="utf-8")
    assert written == gemini_mod._build_instruction_text(first_ctx)
    assert not (first_dir / ".gemini" / "GEMINI.md").exists()


# ---------------------------------------------------------------------------
# Skills, hooks and MCP servers
# ---------------------------------------------------------------------------


def test_agent_skills_are_switched_off(tmp_path: Path) -> None:
    """The CLI loads skills from the checkout's ``.gemini/skills`` and ``.agents/skills``."""
    settings = _written_settings(make_agent_run_context(tmp_path, resolved_model=None))

    assert settings["skills"]["enabled"] is False


def test_hooks_are_switched_off(tmp_path: Path) -> None:
    """Hooks run commands; mergeCraft defines none and the run needs none."""
    settings = _written_settings(make_agent_run_context(tmp_path, resolved_model=None))

    assert settings["hooksConfig"]["enabled"] is False


def test_only_the_mergecraft_mcp_server_is_allowed(tmp_path: Path) -> None:
    """``mcp.allowed`` is intersected across every settings scope, so no scope can widen it."""
    settings = _written_settings(make_agent_run_context(tmp_path, resolved_model=None))

    assert settings["mcp"]["allowed"] == [MERGECRAFT_MCP_NAME]
    assert set(settings["mcpServers"]) == {MERGECRAFT_MCP_NAME}


# ---------------------------------------------------------------------------
# Folder trust stays closed
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("continue_session", [False, True], ids=["first-turn", "resume"])
def test_invocation_does_not_open_the_folder_trust_gate(
    continue_session: bool, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """No route through the CLI's folder trust is taken.

    A trusted workspace makes the CLI load the checkout's ``.gemini/.env`` in
    full, and no setting turns that lookup off. Opening the gate needs that
    file kept out first; until then every route stays closed: the flag, the
    environment variable, a trusted-folders file, and switching the feature off.
    """
    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv("GEMINI_CLI_TRUST_WORKSPACE", "true")

    cmd, env = _built_invocation(tmp_path, monkeypatch, continue_session=continue_session)

    assert "--skip-trust" not in cmd
    assert not any(arg.startswith("--skip-trust") for arg in cmd)
    assert "GEMINI_CLI_TRUST_WORKSPACE" not in env
    assert "GEMINI_CLI_TRUSTED_FOLDERS_PATH" not in env
    gemini_home = tmp_path / ".gemini"
    assert not (gemini_home / "trustedFolders.json").exists()
    settings = json.loads((gemini_home / "settings.json").read_text(encoding="utf-8"))
    assert "security" not in settings
