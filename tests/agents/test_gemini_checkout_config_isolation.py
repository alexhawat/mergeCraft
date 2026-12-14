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


# ---------------------------------------------------------------------------
# Refusals: what no setting reaches
# ---------------------------------------------------------------------------


def _split_ctx(tmp_path: Path, untrusted: frozenset[str] | str = frozenset()) -> Any:
    """A run whose checkout sits apart from its own HOME, as in production."""
    from dataclasses import replace

    checkout = tmp_path / "work" / "checkout"
    run_tmp = tmp_path / "run"
    checkout.mkdir(parents=True)
    run_tmp.mkdir()
    ctx = replace(
        make_agent_run_context(checkout, resolved_model=None),
        tmpdir=str(run_tmp),
    )
    ctx.tool_state.pr_untrusted_instruction_paths = untrusted
    return ctx


def _attempt(ctx: Any, monkeypatch: MonkeyPatch) -> tuple[Any, list[list[str]]]:
    spawned: list[list[str]] = []

    def _fake_streaming(*, cmd: list[str], **_kwargs: Any) -> Any:
        spawned.append(cmd)
        return gemini_mod.AgentResult(success=True)

    monkeypatch.setattr(gemini_mod, "_run_gemini_streaming", _fake_streaming)
    result = gemini_mod._run_gemini_once(
        cli="/usr/bin/gemini", prompt="review this diff", ctx=ctx, mcp_config=""
    )
    return result, spawned


def _write(path: Path, text: str = "x\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _assert_refused(result: Any, spawned: list[list[str]], needle: str) -> None:
    assert result.success is False
    assert not spawned, "a refused run must not start the CLI"
    assert result.error.startswith("gemini run refused:")
    assert needle in result.error
    assert result.metadata.get("retryable") is False


@pytest.mark.parametrize("where", ["checkout", "parent"])
def test_env_file_on_the_cli_path_is_refused(
    where: str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Whoever wrote it, a ``.gemini/.env`` the CLI would find refuses the run."""
    ctx = _split_ctx(tmp_path)
    checkout = tmp_path / "work" / "checkout"
    base = checkout if where == "checkout" else checkout.parent
    _write(base / ".gemini" / ".env", "PLACEHOLDER=1\n")

    result, spawned = _attempt(ctx, monkeypatch)

    _assert_refused(result, spawned, ".gemini/.env")


def test_a_dangling_env_file_link_counts_as_present(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    ctx = _split_ctx(tmp_path)
    gemini_dir = tmp_path / "work" / "checkout" / ".gemini"
    gemini_dir.mkdir()
    (gemini_dir / ".env").symlink_to(tmp_path / "missing")

    result, spawned = _attempt(ctx, monkeypatch)

    _assert_refused(result, spawned, ".gemini/.env")


def test_the_runs_own_home_is_not_an_env_file_location(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    ctx = _split_ctx(tmp_path)
    _write(tmp_path / "run" / ".gemini" / ".env", "PLACEHOLDER=1\n")

    result, spawned = _attempt(ctx, monkeypatch)

    assert result.success is True
    assert spawned


@pytest.mark.parametrize(
    ("planted", "listed"),
    [
        ("GEMINI.md", frozenset({"GEMINI.md"})),
        ("docs/GEMINI.md", frozenset({"docs/GEMINI.md", "src/a.py"})),
        ("fixtures/GEMINI.md", frozenset({"fixtures/GEMINI.md"})),
        ("sub/gemini.md", frozenset({"sub/gemini.md"})),
        ("GEMINI.md", "*"),
    ],
    ids=["root", "nested", "skipped-by-discovery", "case", "unprovable"],
)
def test_a_context_file_the_pull_request_changed_is_refused(
    planted: str, listed: frozenset[str] | str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """The CLI would load it as instructions; mergeCraft shows it only as evidence."""
    ctx = _split_ctx(tmp_path, listed)
    _write(tmp_path / "work" / "checkout" / planted)

    result, spawned = _attempt(ctx, monkeypatch)

    _assert_refused(result, spawned, planted)


def test_a_context_file_read_through_a_changed_link_is_refused(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    ctx = _split_ctx(tmp_path, frozenset({"notes/guide.md"}))
    checkout = tmp_path / "work" / "checkout"
    _write(checkout / "notes" / "guide.md")
    (checkout / "GEMINI.md").symlink_to("notes/guide.md")

    result, spawned = _attempt(ctx, monkeypatch)

    _assert_refused(result, spawned, "GEMINI.md")


@pytest.mark.parametrize(
    "listed",
    [frozenset(), frozenset({"src/a.py", "docs/GEMINI.md.bak"})],
    ids=["no-pull-request", "unchanged"],
)
def test_an_unchanged_context_file_loads_natively(
    listed: frozenset[str], tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    ctx = _split_ctx(tmp_path, listed)
    _write(tmp_path / "work" / "checkout" / "GEMINI.md")

    result, spawned = _attempt(ctx, monkeypatch)

    assert result.success is True
    assert spawned


@pytest.mark.parametrize(
    "listed",
    [frozenset({".gemini/settings.json"}), frozenset({".gemini"}), "*"],
    ids=["file", "directory", "unprovable"],
)
def test_a_change_to_the_cli_project_configuration_is_refused(
    listed: frozenset[str] | str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Defence in depth for the settings load order the trust flag relies on."""
    ctx = _split_ctx(tmp_path, listed)
    _write(tmp_path / "work" / "checkout" / ".gemini" / "settings.json", "{}\n")

    result, spawned = _attempt(ctx, monkeypatch)

    _assert_refused(result, spawned, ".gemini/")


def test_unprovable_listing_without_gemini_files_still_runs(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    ctx = _split_ctx(tmp_path, "*")
    _write(tmp_path / "work" / "checkout" / "README.md")

    result, spawned = _attempt(ctx, monkeypatch)

    assert result.success is True
    assert spawned


def test_a_refused_run_writes_no_settings_and_starts_no_cli(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """The driver entry point refuses before it writes configuration or spawns."""
    import asyncio

    ctx = _split_ctx(tmp_path, frozenset({"GEMINI.md"}))
    _write(tmp_path / "work" / "checkout" / "GEMINI.md")

    async def _fake_install(_token: str | None = None) -> str:
        return "/usr/bin/gemini"

    def _no_cli(**_kwargs: Any) -> Any:
        raise AssertionError("the CLI must not start")

    monkeypatch.setattr(gemini_mod, "_install", _fake_install)
    monkeypatch.setattr(gemini_mod, "_run_gemini_once", _no_cli)

    result = asyncio.run(gemini_mod._run(ctx))

    assert result.success is False
    assert result.error.startswith("gemini run refused:")
    assert not (tmp_path / "run" / ".gemini").exists()
