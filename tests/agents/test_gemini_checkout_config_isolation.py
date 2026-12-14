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


# ---------------------------------------------------------------------------
# Refusals: what no setting reaches
# ---------------------------------------------------------------------------


def _split_ctx(
    tmp_path: Path,
    untrusted: frozenset[str] | str | None = frozenset(),
    *,
    tier: str | None = "trusted",
    subdir: str = "",
    git: bool = True,
) -> Any:
    """A run whose checkout sits apart from its own HOME, as in production.

    The checkout is a plain repository root (``.git`` directory) unless ``git``
    is false; ``subdir`` makes the working directory a directory below it.
    """
    from dataclasses import replace

    checkout = tmp_path / "work" / "checkout"
    run_tmp = tmp_path / "run"
    workdir = checkout / subdir if subdir else checkout
    workdir.mkdir(parents=True)
    if git:
        (checkout / ".git").mkdir()
    run_tmp.mkdir()
    ctx = replace(
        make_agent_run_context(workdir, resolved_model=None),
        tmpdir=str(run_tmp),
    )
    ctx.tool_state.pr_untrusted_instruction_paths = untrusted
    ctx.tool_state.trust_tier = tier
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
    [frozenset({".gemini/commands/x.toml"}), frozenset({".gemini"}), "*"],
    ids=["file", "directory", "unprovable"],
)
def test_a_change_to_the_cli_project_configuration_is_refused(
    listed: frozenset[str] | str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Defence in depth for the settings load order the trust flag relies on."""
    ctx = _split_ctx(tmp_path, listed)
    _write(tmp_path / "work" / "checkout" / ".gemini" / "commands" / "x.toml", "x = 1\n")

    result, spawned = _attempt(ctx, monkeypatch)

    _assert_refused(result, spawned, ".gemini/")


@pytest.mark.parametrize("listed", [frozenset(), frozenset({"src/a.py"})], ids=["no-pr", "pr"])
def test_a_project_settings_file_is_refused_even_unchanged(
    listed: frozenset[str], tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """A slow start reloads it as trusted, over mergeCraft's settings for the run."""
    ctx = _split_ctx(tmp_path, listed)
    _write(tmp_path / "work" / "checkout" / ".gemini" / "settings.json", "{}\n")

    result, spawned = _attempt(ctx, monkeypatch)

    _assert_refused(result, spawned, ".gemini/settings.json")


# ---------------------------------------------------------------------------
# Imports inside a context file
# ---------------------------------------------------------------------------


def _import_case(
    tmp_path: Path, monkeypatch: MonkeyPatch, files: dict[str, str], listed: frozenset[str]
) -> tuple[Any, list[list[str]]]:
    ctx = _split_ctx(tmp_path, listed)
    checkout = tmp_path / "work" / "checkout"
    for rel, text in files.items():
        _write(checkout / rel, text)
    return _attempt(ctx, monkeypatch)


@pytest.mark.parametrize(
    ("files", "listed"),
    [
        ({"GEMINI.md": "Read @AGENTS.md first.\n", "AGENTS.md": "x\n"}, {"AGENTS.md"}),
        ({"GEMINI.md": "@./docs/style.md\n", "docs/style.md": "x\n"}, {"docs/style.md"}),
        (
            {"GEMINI.md": "@a.md\n", "a.md": "@b/c.md\n", "b/c.md": "@../d.md\n", "d.md": "x\n"},
            {"d.md"},
        ),
        ({"sub/GEMINI.md": "@../AGENTS.md\n", "AGENTS.md": "x\n"}, {"AGENTS.md"}),
        ({"GEMINI.md": "@docs/x.md\n", "docs/x.md": "x\n"}, {"docs"}),
    ],
    ids=["direct", "dot-slash", "nested", "from-subdirectory", "changed-directory-entry"],
)
def test_a_context_file_importing_a_changed_file_is_refused(
    files: dict[str, str], listed: set[str], tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """The CLI inlines imported files into the context the unchanged file sets up."""
    result, spawned = _import_case(tmp_path, monkeypatch, files, frozenset(listed))

    _assert_refused(result, spawned, "imports")


def test_an_import_through_a_changed_link_is_refused(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    ctx = _split_ctx(tmp_path, frozenset({"notes/real.md"}))
    checkout = tmp_path / "work" / "checkout"
    _write(checkout / "GEMINI.md", "@guide.md\n")
    _write(checkout / "notes" / "real.md")
    (checkout / "guide.md").symlink_to("notes/real.md")

    result, spawned = _attempt(ctx, monkeypatch)

    _assert_refused(result, spawned, "imports")


@pytest.mark.parametrize(
    "text",
    [
        "@AGENTS.md\r\nrest",
        "intro\t@AGENTS.md\tmore",
        "see `@AGENTS.md` in code",
        "prose (@AGENTS.md).",
        "@docs/../AGENTS.md",
        "@CHECKOUT/AGENTS.md",
    ],
    ids=["crlf-start", "tabs", "code-span", "punctuation", "traversal", "absolute"],
)
def test_import_shapes_are_read_on_the_refusing_side(
    text: str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Line endings, tabs, code spans, punctuation, ``..`` and absolute paths all count."""
    checkout = tmp_path / "work" / "checkout"
    text = text.replace("CHECKOUT", str(checkout))
    result, spawned = _import_case(
        tmp_path, monkeypatch, {"GEMINI.md": text, "AGENTS.md": "x\n"}, frozenset({"AGENTS.md"})
    )

    _assert_refused(result, spawned, "imports")


@pytest.mark.parametrize(
    "files",
    [
        {"GEMINI.md": "@AGENTS.md and someone@example.com\n", "AGENTS.md": "@docs/a.md\n"},
        {"GEMINI.md": "@a.md\n", "a.md": "@GEMINI.md\n"},
    ],
    ids=["unchanged-chain", "cycle"],
)
def test_an_unchanged_import_chain_runs(
    files: dict[str, str], tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    result, spawned = _import_case(tmp_path, monkeypatch, files, frozenset({"src/app.py"}))

    assert result.success is True
    assert spawned


# ---------------------------------------------------------------------------
# CLI version
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("reported", ["0.71.0", None], ids=["other-version", "unreadable"])
def test_a_cli_other_than_the_verified_version_is_refused(
    reported: str | None, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    import asyncio

    ctx = _split_ctx(tmp_path)

    async def _fake_install(_token: str | None = None) -> str:
        return "/usr/bin/gemini"

    def _no_cli(**_kwargs: Any) -> Any:
        raise AssertionError("the CLI must not start")

    monkeypatch.setattr(gemini_mod, "_install", _fake_install)
    monkeypatch.setattr(gemini_mod, "_cli_version", lambda _cli: reported)
    monkeypatch.setattr(gemini_mod, "_run_gemini_once", _no_cli)

    result = asyncio.run(gemini_mod._run(ctx))

    assert result.success is False
    assert result.error.startswith("gemini run refused:")
    assert gemini_mod.GEMINI_CLI_VERIFIED_VERSION in result.error


def test_the_version_is_read_once_per_cli(tmp_path: Path) -> None:
    """``--version`` runs once per CLI path; a fake CLI shows what it printed."""
    import stat

    fake = tmp_path / "gemini"
    count = tmp_path / "count"
    fake.write_text(f"#!/bin/sh\necho x >> {count}\necho 0.70.0\n", encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    gemini_mod._cli_version.cache_clear()
    try:
        assert gemini_mod._cli_version(str(fake)) == "0.70.0"
        assert gemini_mod._cli_version(str(fake)) == "0.70.0"
        assert gemini_mod._version_refusal(str(fake)) is None
    finally:
        gemini_mod._cli_version.cache_clear()
    assert count.read_text(encoding="utf-8").count("x") == 1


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
    monkeypatch.setattr(gemini_mod, "_cli_version", lambda _cli: "0.70.0")
    monkeypatch.setattr(gemini_mod, "_run_gemini_once", _no_cli)

    result = asyncio.run(gemini_mod._run(ctx))

    assert result.success is False
    assert result.error.startswith("gemini run refused:")
    assert not (tmp_path / "run" / ".gemini").exists()


# ---------------------------------------------------------------------------
# Working directory below the repository root (the Action's ``cwd`` input)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("planted", "listed"),
    [
        ("GEMINI.md", "GEMINI.md"),
        ("packages/app/GEMINI.md", "packages/app/GEMINI.md"),
        ("packages/other/GEMINI.md", "packages/other/GEMINI.md"),
    ],
    ids=["above", "in-working-directory", "beside"],
)
def test_a_subdirectory_run_matches_repository_relative_paths(
    planted: str, listed: str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """The whole repository is scanned, with the listing's repository-relative paths."""
    ctx = _split_ctx(tmp_path, frozenset({listed}), subdir="packages/app")
    _write(tmp_path / "work" / "checkout" / planted)

    result, spawned = _attempt(ctx, monkeypatch)

    _assert_refused(result, spawned, planted)


def test_a_subdirectory_run_with_unchanged_context_files_runs(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    ctx = _split_ctx(tmp_path, frozenset({"packages/app/src.py"}), subdir="packages/app")
    checkout = tmp_path / "work" / "checkout"
    _write(checkout / "GEMINI.md")
    _write(checkout / "packages" / "app" / "GEMINI.md", "@../../docs/a.md\n")
    _write(checkout / "docs" / "a.md")

    result, spawned = _attempt(ctx, monkeypatch)

    assert result.success is True
    assert spawned


def test_a_subdirectory_run_imports_are_resolved_from_the_repository(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    ctx = _split_ctx(tmp_path, frozenset({"docs/a.md"}), subdir="packages/app")
    checkout = tmp_path / "work" / "checkout"
    _write(checkout / "packages" / "app" / "GEMINI.md", "@../../docs/a.md\n")
    _write(checkout / "docs" / "a.md")

    result, spawned = _attempt(ctx, monkeypatch)

    _assert_refused(result, spawned, "packages/app/GEMINI.md")


def _subdir_gemini_dirs(tmp_path: Path, listed: str) -> Any:
    ctx = _split_ctx(tmp_path, frozenset({listed}), subdir="packages/app")
    checkout = tmp_path / "work" / "checkout"
    _write(checkout / "packages" / "app" / ".gemini" / "commands" / "x.toml", "x = 1\n")
    _write(checkout / ".gemini" / "commands" / "x.toml", "x = 1\n")
    return ctx


@pytest.mark.parametrize(
    "listed",
    ["packages/app/.gemini/commands/x.toml", "packages"],
    ids=["its-own-gemini-dir", "holding-directory"],
)
def test_a_subdirectory_run_refuses_a_change_to_the_gemini_directory_it_reads(
    listed: str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    result, spawned = _attempt(_subdir_gemini_dirs(tmp_path, listed), monkeypatch)

    _assert_refused(result, spawned, ".gemini/")


def test_a_subdirectory_run_ignores_a_gemini_directory_it_does_not_read(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """The CLI reads project configuration from its own working directory only."""
    result, spawned = _attempt(
        _subdir_gemini_dirs(tmp_path, ".gemini/commands/x.toml"), monkeypatch
    )

    assert result.success is True
    assert spawned


@pytest.mark.parametrize("git", ["missing", "file"], ids=["no-repository-root", "dot-git-file"])
def test_an_unmappable_listing_is_unprovable(
    git: str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Without a plain repository root the listing cannot be mapped: every GEMINI.md counts."""
    ctx = _split_ctx(tmp_path, frozenset({"src/a.py"}), git=False)
    checkout = tmp_path / "work" / "checkout"
    if git == "file":
        (checkout / ".git").write_text("gitdir: /elsewhere\n", encoding="utf-8")
    _write(checkout / "GEMINI.md")

    result, spawned = _attempt(ctx, monkeypatch)

    _assert_refused(result, spawned, "GEMINI.md")


# ---------------------------------------------------------------------------
# Trust tier and a listing that was never computed
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tier", "listed"),
    [("untrusted", frozenset()), (None, frozenset()), ("trusted", None)],
    ids=["untrusted-tier", "unknown-tier", "never-computed"],
)
def test_a_run_that_is_not_a_trusted_computed_listing_is_unprovable(
    tier: str | None, listed: frozenset[str] | None, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    ctx = _split_ctx(tmp_path, listed, tier=tier)
    _write(tmp_path / "work" / "checkout" / "GEMINI.md")

    result, spawned = _attempt(ctx, monkeypatch)

    _assert_refused(result, spawned, "GEMINI.md")


def test_the_operators_trusted_workspace_loads_unchanged_files(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    ctx = _split_ctx(tmp_path, frozenset(), tier="trusted")
    _write(tmp_path / "work" / "checkout" / "GEMINI.md", "@AGENTS.md\n")
    _write(tmp_path / "work" / "checkout" / "AGENTS.md")

    result, spawned = _attempt(ctx, monkeypatch)

    assert result.success is True
    assert spawned


# ---------------------------------------------------------------------------
# Inputs the scan cannot read with certainty
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "@AGENTS.md\x00tail\n",
        "@" * 80_000,
        "a@" * 70 + "\n",
        "@" + "x" * 5000 + "\n",
    ],
    ids=["nul", "long-run-of-at", "many-triggers-in-one-run", "overlong-path"],
)
def test_unreadable_import_text_refuses_quickly_without_raising(
    text: str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """A file outside the change list can still not crash or stall the scan."""
    import time

    ctx = _split_ctx(tmp_path, frozenset({"src/app.py"}))
    checkout = tmp_path / "work" / "checkout"
    _write(checkout / "GEMINI.md", "@notes.md\n")
    _write(checkout / "notes.md", text)

    started = time.monotonic()
    result, spawned = _attempt(ctx, monkeypatch)

    assert time.monotonic() - started < 5
    _assert_refused(result, spawned, "GEMINI.md")


def test_an_oversized_imported_file_refuses(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    from mergecraft.context import instruction_discovery

    ctx = _split_ctx(tmp_path, frozenset({"src/app.py"}))
    checkout = tmp_path / "work" / "checkout"
    _write(checkout / "GEMINI.md", "@big.md\n")
    _write(checkout / "big.md", "x " * (instruction_discovery._MAX_CONTEXT_FILE_BYTES // 2 + 8))

    result, spawned = _attempt(ctx, monkeypatch)

    _assert_refused(result, spawned, "GEMINI.md")


def test_an_import_chain_past_the_file_limit_refuses(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Every file in the chain is unchanged; the scan still refuses past its limit."""
    from mergecraft.context import instruction_discovery

    count = instruction_discovery._MAX_IMPORT_FILES + 5
    ctx = _split_ctx(tmp_path, frozenset({"src/app.py"}))
    checkout = tmp_path / "work" / "checkout"
    _write(checkout / "GEMINI.md", "@c0.md\n")
    for index in range(count):
        _write(checkout / f"c{index}.md", f"@c{index + 1}.md\n")

    result, spawned = _attempt(ctx, monkeypatch)

    _assert_refused(result, spawned, "GEMINI.md")


@pytest.mark.parametrize(
    "spelling",
    ["@//CHECKOUT/AGENTS.md", "@/proc/self/cwd/AGENTS.md", "@CHECKOUT/AGENTS.md", "@../../x.md"],
    ids=["double-slash", "proc-self-cwd", "absolute", "leaves-repository"],
)
def test_absolute_or_escaping_imports_refuse(
    spelling: str, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Imports the CLI may accept by real path count as unprovable, changed or not."""
    ctx = _split_ctx(tmp_path, frozenset({"src/app.py"}))
    checkout = tmp_path / "work" / "checkout"
    _write(checkout / "GEMINI.md", spelling.replace("CHECKOUT", str(checkout)) + "\n")
    _write(checkout / "AGENTS.md")

    result, spawned = _attempt(ctx, monkeypatch)

    _assert_refused(result, spawned, "GEMINI.md")


@pytest.mark.parametrize("reported", ["0.70.0-preview.1", "0.70.01", " 0.70.0x"])
def test_the_version_must_match_exactly(reported: str, monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setattr(gemini_mod, "_cli_version", lambda _cli: reported)

    refusal = gemini_mod._version_refusal("/usr/bin/gemini")

    assert refusal is not None
    assert gemini_mod.GEMINI_CLI_VERIFIED_VERSION in refusal
