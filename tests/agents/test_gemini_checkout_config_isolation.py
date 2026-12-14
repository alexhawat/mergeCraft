"""Configuration in the reviewed checkout must not change what the Gemini CLI does.

The Gemini CLI runs with the checkout of the pull request as its working
directory, and the checkout is untrusted content. The CLI reads several kinds
of project configuration from its working directory: settings, environment
files, context files, agent skills, hooks and extra MCP servers. Each one is
switched off by the user settings mergeCraft writes under the run's own
``HOME``, kept out by the way the folder-trust gate is passed, or refused
before the CLI starts. These tests pin each mechanism on what the driver
builds; none of them runs the CLI.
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


def test_context_file_name_is_unpredictable_and_no_context_file_is_written(
    tmp_path: Path,
) -> None:
    """mergeCraft writes no context file: the CLI expands ``@path`` imports in them.

    The configured name is random per run, so no repository file matches it
    either; only ``settings.json`` is written under the run's ``HOME``.
    """
    first_dir = tmp_path / "first"
    second_dir = tmp_path / "second"
    first_dir.mkdir()
    second_dir.mkdir()
    first = _written_settings(make_agent_run_context(first_dir, resolved_model=None))["context"][
        "fileName"
    ]
    second = _written_settings(make_agent_run_context(second_dir, resolved_model=None))["context"][
        "fileName"
    ]

    assert isinstance(first, str)
    assert first != second
    assert first not in _REPO_CONTEXT_NAMES
    assert re.fullmatch(r"mergecraft-[0-9a-f]{32}\.md", first)
    assert sorted(p.name for p in (first_dir / ".gemini").iterdir()) == ["settings.json"]


# Shapes the CLI's prompt parser reads as a reference: ``(?<!\\)@`` followed by a path.
_PROMPT_REFERENCE_SHAPES = (
    "@settings.json",
    "see @./notes.md now",
    "mail someone@example.com",
    '@"a quoted path.md"',
    "already \\@escaped and \\\\@double",
    "line\n@/abs/path\t@mergecraft-reviewer",
)


@pytest.mark.parametrize("shape", _PROMPT_REFERENCE_SHAPES)
def test_no_reference_in_the_prompt_is_left_for_the_cli_to_expand(
    shape: str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Every ``@`` in the stdin prompt has a backslash before it, the CLI's escape."""
    from dataclasses import replace

    from mergecraft.agents.shared import ResolvedInstructions

    captured: dict[str, str] = {}

    def _fake_streaming(*, stdin_text: str | None = None, **_rest: Any) -> Any:
        captured["stdin"] = stdin_text or ""
        return gemini_mod.AgentResult(success=True)

    monkeypatch.setattr(gemini_mod, "_run_gemini_streaming", _fake_streaming)
    ctx = replace(
        make_agent_run_context(tmp_path, resolved_model=None),
        instructions=ResolvedInstructions(system=f"evidence: {shape}", user=f"task {shape}"),
    )
    gemini_mod._run_gemini_once(
        cli="gemini", prompt="", ctx=ctx, mcp_config="", subagent_block=f"roster {shape}"
    )

    prompt = captured["stdin"]
    assert prompt.count("@") == 3 * shape.count("@")
    assert re.search(r"(?<!\\)@", prompt) is None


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
# Ignore files cannot hide checkout files
# ---------------------------------------------------------------------------


def test_ignore_files_in_the_checkout_do_not_hide_files(tmp_path: Path) -> None:
    """The built-in read tools refuse files an ignore file names; the checkout writes those."""
    settings = _written_settings(make_agent_run_context(tmp_path, resolved_model=None))

    assert settings["context"]["fileFiltering"] == {
        "respectGitIgnore": False,
        "respectGeminiIgnore": False,
    }


# ---------------------------------------------------------------------------
# Folder trust: the one mechanism, on the verified CLI version
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("continue_session", [False, True], ids=["first-turn", "resume"])
def test_folder_trust_is_passed_with_the_session_flag_only(
    continue_session: bool, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """``--skip-trust`` is the only route through the gate.

    The CLI reads its settings before it parses the flag, so the checkout's own
    settings file stays unloaded. The environment variable, a trusted-folders
    file and switching folder trust off would each load it.
    """
    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv("GEMINI_CLI_TRUST_WORKSPACE", "true")

    cmd, env = _built_invocation(tmp_path, monkeypatch, continue_session=continue_session)

    assert cmd.count(gemini_mod.GEMINI_TRUST_FLAG) == 1
    assert gemini_mod.GEMINI_TRUST_FLAG == "--skip-trust"
    assert "GEMINI_CLI_TRUST_WORKSPACE" not in env
    assert "GEMINI_CLI_TRUSTED_FOLDERS_PATH" not in env
    gemini_home = tmp_path / ".gemini"
    assert not (gemini_home / "trustedFolders.json").exists()
    settings = json.loads((gemini_home / "settings.json").read_text(encoding="utf-8"))
    assert "security" not in settings


def test_pinned_cli_is_the_version_the_isolation_was_verified_on() -> None:
    """The safety of the trust flag rests on the pinned CLI's load order."""
    package = Path(__file__).resolve().parents[2] / "docker" / "agent-clis" / "package.json"
    pinned = json.loads(package.read_text(encoding="utf-8"))["dependencies"]["@google/gemini-cli"]

    assert pinned == gemini_mod.GEMINI_CLI_VERIFIED_VERSION, (
        f"docker/agent-clis/package.json pins @google/gemini-cli {pinned}, but the driver's "
        f"checkout isolation was verified on {gemini_mod.GEMINI_CLI_VERIFIED_VERSION}. "
        "Re-run the Gemini trust probe and the live diagnosis against the new version "
        "(settings load order, project env files, context files, skills, tool exclusion) "
        "before changing GEMINI_CLI_VERIFIED_VERSION."
    )
