"""The offline diff ignores the user's filters, attributes and diff environment (§X10).

Every scenario builds a real temporary repository with the system git and a
real filter driver script that appends to a marker file. The materialized diff
must be byte-identical under an empty configuration and no marker may appear.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from typer.testing import CliRunner

from mergecraft.cli.app import app
from mergecraft.cli.exits import CLI_CONFIGURATION_EXIT_CODE
from mergecraft.utils.offline_diff import materialize_diff
from mergecraft.utils.source_resolve import (
    ResolvedWorkspace,
    SourceResolverSpec,
    materialize_resolved_diff,
)

if TYPE_CHECKING:
    from _pytest.monkeypatch import MonkeyPatch

runner = CliRunner()
_ENV = {"NO_COLOR": "1", "TERM": "dumb"}
MODES = ["default", "staged", "unstaged", "range"]


def _git(
    cwd: Path, *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env
    )


def _isolate_home(tmp_path: Path, monkeypatch: MonkeyPatch) -> Path:
    """Point HOME, XDG config and git's global config at the test's own directory."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    empty = tmp_path / "empty.gitconfig"
    empty.write_text("", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    return empty


def _init_repo(tmp_path: Path, *, attributes: str | None = None) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")
    (repo / "a.py").write_text("one\n\nthree\n", encoding="utf-8")
    if attributes is not None:
        (repo / ".gitattributes").write_text(attributes, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def _prepare(repo: Path, mode: str) -> None:
    if mode in {"default", "staged", "unstaged"}:
        (repo / "a.py").write_text("one\n\ntwo\nthree\nfour\n", encoding="utf-8")
    if mode == "staged":
        _git(repo, "add", "a.py")
    if mode == "range":
        _git(repo, "checkout", "-q", "-b", "feature")
        (repo / "a.py").write_text("one\n\ntwo\n", encoding="utf-8")
        _git(repo, "add", "a.py")
        _git(repo, "commit", "-q", "-m", "feature")


def _materialize(repo: Path, out_dir: Path, mode: str) -> bytes:
    workspace = ResolvedWorkspace(cwd=repo, git_common_dir=None, cloned=False)
    if mode == "default":
        spec = SourceResolverSpec(cwd=repo)
    elif mode == "staged":
        spec = SourceResolverSpec(cwd=repo, staged=True)
    elif mode == "unstaged":
        spec = SourceResolverSpec(cwd=repo, unstaged=True)
    elif mode == "range":
        spec = SourceResolverSpec(cwd=repo, commit_range="main..feature")
    else:  # pragma: no cover - guarded by the parametrize list
        raise AssertionError(mode)
    return materialize_resolved_diff(workspace, spec=spec, out_dir=out_dir).path.read_bytes()


@pytest.mark.parametrize("mode", MODES)
def test_git_diff_opts_does_not_change_the_diff(
    tmp_path: Path, monkeypatch: MonkeyPatch, mode: str
) -> None:
    """``GIT_DIFF_OPTS=-u0`` cannot shrink the hunks or drop context."""
    _isolate_home(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    _prepare(repo, mode)

    clean = _materialize(repo, tmp_path / "clean", mode)

    monkeypatch.setenv("GIT_DIFF_OPTS", "-u0")
    changed = _materialize(repo, tmp_path / "hostile", mode)

    assert changed == clean


def _filter_script(tmp_path: Path) -> tuple[Path, Path]:
    marker = tmp_path / "filter-ran"
    script = tmp_path / "filter.sh"
    script.write_text(f"#!/bin/sh\necho ran >> {marker}\ncat\n", encoding="utf-8")
    script.chmod(0o700)
    return script, marker


def _configure_filter(
    tmp_path: Path,
    repo: Path,
    monkeypatch: MonkeyPatch,
    source: str,
) -> Path:
    """Define the ``f`` clean filter from *source* and return its marker path."""
    script, marker = _filter_script(tmp_path)
    config = Path(os.environ["GIT_CONFIG_GLOBAL"])
    if source == "global":
        _git(repo, "config", "--file", str(config), "filter.f.clean", str(script))
    elif source == "repo":
        _git(repo, "config", "filter.f.clean", str(script))
    else:
        attributes = tmp_path / "attributes"
        attributes.write_text("*.py filter=f\n", encoding="utf-8")
        _git(repo, "config", "--file", str(config), "core.attributesFile", str(attributes))
        _git(repo, "config", "--file", str(config), "filter.f.clean", str(script))
    return marker


@pytest.mark.parametrize("source", ["global", "repo", "attributes-file"])
@pytest.mark.parametrize("mode", ["default", "unstaged", "range"])
def test_clean_filter_never_runs_and_diff_stays_identical(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    mode: str,
    source: str,
) -> None:
    """A clean filter from global config, repo config or ``core.attributesFile`` never runs."""
    _isolate_home(tmp_path, monkeypatch)
    attributes = None if source == "attributes-file" else "*.py filter=f\n"
    repo = _init_repo(tmp_path, attributes=attributes)
    _prepare(repo, mode)
    clean = _materialize(repo, tmp_path / "clean", mode)

    marker = _configure_filter(tmp_path, repo, monkeypatch, source)

    changed = _materialize(repo, tmp_path / "hostile", mode)

    assert changed == clean
    assert not marker.exists()


@pytest.mark.parametrize("source", ["global", "repo", "attributes-file"])
def test_staged_diff_never_runs_a_clean_filter(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    source: str,
) -> None:
    """Characterisation: ``--staged`` reads index blobs and never invokes the worktree filter."""
    _isolate_home(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    _prepare(repo, "staged")

    clean = _materialize(repo, tmp_path / "clean", "staged")

    marker = _configure_filter(tmp_path, repo, monkeypatch, source)
    changed = _materialize(repo, tmp_path / "hostile", "staged")

    assert changed == clean
    assert not marker.exists()


async def test_mcp_git_diff_output_is_unchanged_without_user_config(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """K-SAFE: the shared diff pins leave a repository with no config unchanged."""
    from mergecraft.mcp.context import PayloadEvent, RepoIdentity, ResolvedPayload, ToolContext
    from mergecraft.mcp.git import git_tool
    from mergecraft.mcp.tool_state import init_tool_state
    from mergecraft.modes import compute_modes
    from mergecraft.utils.github import GitHubClient

    _isolate_home(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    _prepare(repo, "unstaged")
    state = init_tool_state(owner="acme", name="demo", dir=str(repo))
    ctx = ToolContext(
        agent_id="claude",
        repo=RepoIdentity(owner="acme", name="demo"),
        payload=ResolvedPayload(event=PayloadEvent(trigger="pull_request")),
        github=GitHubClient(token=""),
        github_installation_token="",
        git_token="",
        api_token="",
        modes=compute_modes("claude"),
        tool_state=state,
        mcp_server_url="",
        tmpdir=str(repo),
        trust_tier="trusted",
    )

    result = await git_tool(ctx).execute({"command": "diff"})
    assert result.is_error is False, result.content[0]["text"]
    actual: Any = json.loads(result.content[0]["text"])["output"]

    env = {
        "PATH": os.environ["PATH"],
        "HOME": os.environ["HOME"],
        "XDG_CONFIG_HOME": os.environ["XDG_CONFIG_HOME"],
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.environ["GIT_CONFIG_GLOBAL"],
    }
    expected = _git(repo, "diff", env=env).stdout

    assert actual == expected
    assert "+two" in actual


def test_global_safe_directory_no_longer_exempts_a_refused_repository(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """D4: the hardened tier drops global config, so a global ``safe.directory`` is not read."""
    config = _isolate_home(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    _prepare(repo, "default")
    _git(repo, "config", "--file", str(config), "safe.directory", str(repo.resolve()))
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")

    result = runner.invoke(
        app, ["review", "--dry-run", "--base", "main", "--cwd", str(repo)], env=_ENV
    )
    output = result.stdout + result.stderr

    assert result.exit_code == CLI_CONFIGURATION_EXIT_CODE, output
    assert "safe.directory" in output
    assert str(repo.resolve()) in output or str(repo) in output


def test_repository_refused_for_ownership_is_a_configuration_error(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Characterisation: an ownership refusal exits with the configuration-error code."""
    _isolate_home(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    _prepare(repo, "default")
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")

    result = runner.invoke(
        app, ["review", "--dry-run", "--base", "main", "--cwd", str(repo)], env=_ENV
    )

    assert result.exit_code == CLI_CONFIGURATION_EXIT_CODE, result.stdout + result.stderr


@pytest.mark.parametrize("name", ["f=bar", "set", "unset", "unspecified"])
def test_filter_driver_with_config_special_name_is_inert(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    name: str,
) -> None:
    """A driver name with ``=`` or a reserved word is still disabled."""
    _isolate_home(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path, attributes=f"*.py filter={name}\n")
    _prepare(repo, "default")
    clean = _materialize(repo, tmp_path / "clean", "default")
    script, marker = _filter_script(tmp_path)
    escaped = name.replace("\\", "\\\\").replace('"', '\\"')
    with (repo / ".git" / "config").open("a", encoding="utf-8") as config:
        config.write(f'\n[filter "{escaped}"]\n\tclean = {script}\n')

    changed = _materialize(repo, tmp_path / "hostile", "default")

    assert changed == clean
    assert not marker.exists()


def test_filter_driver_from_info_attributes_is_inert(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """``.git/info/attributes`` cannot select a clean filter either."""
    _isolate_home(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path)
    (repo / ".git" / "info").mkdir(exist_ok=True)
    (repo / ".git" / "info" / "attributes").write_text("*.py filter=f\n", encoding="utf-8")
    _prepare(repo, "default")
    clean = _materialize(repo, tmp_path / "clean", "default")
    script, marker = _filter_script(tmp_path)
    with (repo / ".git" / "config").open("a", encoding="utf-8") as config:
        config.write(f'\n[filter "f"]\n\tclean = {script}\n')

    changed = _materialize(repo, tmp_path / "hostile", "default")

    assert changed == clean
    assert not marker.exists()


def test_source_context_digest_never_runs_a_clean_filter(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """The review-result cache identity uses the fixed git tier and runs no filter."""
    from mergecraft.utils.review_source_context import review_source_context_digest

    _isolate_home(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path, attributes="*.py filter=f\n")
    _prepare(repo, "unstaged")
    script, marker = _filter_script(tmp_path)
    with (repo / ".git" / "config").open("a", encoding="utf-8") as config:
        config.write(f'\n[filter "f"]\n\tclean = {script}\n')

    digest = review_source_context_digest(cwd=repo, base_ref=None)

    assert digest is not None
    assert not marker.exists()


def test_clean_filter_for_paths_outside_cwd_is_inert_from_subdir(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """From a subdirectory, attribute discovery still covers the whole repository."""
    _isolate_home(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path, attributes="*.py filter=f\n")
    _prepare(repo, "default")
    script, marker = _filter_script(tmp_path)
    with (repo / ".git" / "config").open("a", encoding="utf-8") as config:
        config.write(f'\n[filter "f"]\n\tclean = {script}\n')
    subdir = repo / "sub"
    subdir.mkdir()

    result = materialize_diff(cwd=subdir, out_dir=tmp_path / "out", base="main")

    assert "+two" in result.path.read_text(encoding="utf-8")
    assert not marker.exists()


def test_offline_git_with_leading_config_option_still_disables_filters(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """A leading ``-c`` global option does not hide the diff subcommand."""
    from mergecraft.utils.git_hardening import run_offline_git

    _isolate_home(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path, attributes="*.py filter=f\n")
    _prepare(repo, "default")
    script, marker = _filter_script(tmp_path)
    with (repo / ".git" / "config").open("a", encoding="utf-8") as config:
        config.write(f'\n[filter "f"]\n\tclean = {script}\n')

    result = run_offline_git(["-c", "user.name=Test", "diff"], cwd=repo)

    assert result.returncode == 0
    assert "+two" in result.stdout
    assert not marker.exists()


def _configure_filter_both(repo: Path, script: Path) -> None:
    """Define the ``f`` clean and smudge filters in the repository's local config."""
    for key in ("clean", "smudge"):
        _git(repo, "config", f"filter.f.{key}", str(script))


def test_hosted_git_checkout_keeps_lfs_style_smudge_filter(tmp_path: Path) -> None:
    """The hosted Action path must keep repository smudge/clean filters active."""
    from mergecraft.mcp import git as mcp_git_mod

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")

    script = tmp_path / "lfs_filter.py"
    script.write_text(
        "import sys\n"
        "mode = sys.argv[1]\n"
        "data = sys.stdin.read()\n"
        "if mode == 'clean':\n"
        "    out = 'pointer:' + data.removeprefix('SMUDGED:') if data.startswith('SMUDGED:') else data\n"
        "else:\n"
        "    out = 'SMUDGED:' + data.removeprefix('pointer:') if data.startswith('pointer:') else data\n"
        "sys.stdout.write(out)\n",
        encoding="utf-8",
    )
    script.chmod(0o700)
    _git(repo, "config", "filter.f.clean", f"python3 {script} clean")
    _git(repo, "config", "filter.f.smudge", f"python3 {script} smudge")
    _git(repo, "config", "filter.f.required", "true")
    (repo / ".gitattributes").write_text("*.bin filter=f\n", encoding="utf-8")
    (repo / "data.bin").write_text("SMUDGED:main\n", encoding="utf-8")
    _git(repo, "add", ".gitattributes", "data.bin")
    _git(repo, "commit", "-q", "-m", "main content")
    _git(repo, "checkout", "-q", "-b", "pr")
    (repo / "data.bin").write_text("SMUDGED:pr\n", encoding="utf-8")
    _git(repo, "add", "data.bin")
    _git(repo, "commit", "-q", "-m", "pr content")
    _git(repo, "checkout", "-q", "main")
    assert (repo / "data.bin").read_text(encoding="utf-8") == "SMUDGED:main\n"

    mcp_git_mod._run_git(["checkout", "pr"], cwd=str(repo))

    assert (repo / "data.bin").read_text(encoding="utf-8") == "SMUDGED:pr\n"


def _checkout_filter_repo(tmp_path: Path, monkeypatch: MonkeyPatch) -> tuple[Path, str, Path, Path]:
    """Build a repo whose target revision introduces an attribute-selected filter."""
    _isolate_home(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")
    (repo / ".gitattributes").write_text("*.py filter=evil\n", encoding="utf-8")
    (repo / "a.py").write_text("base\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "filtered base")
    base = _git(repo, "rev-parse", "HEAD").stdout.strip()
    (repo / ".gitattributes").unlink()
    (repo / "a.py").write_text("second\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "unfiltered head")
    script, marker = _filter_script(tmp_path)
    return repo, base, script, marker


def test_linked_worktree_config_filter_is_inert_on_checkout(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """A filter defined only in a linked worktree's worktree config cannot run."""
    from mergecraft.utils.git_hardening import run_offline_git

    repo, base, script, marker = _checkout_filter_repo(tmp_path, monkeypatch)
    _git(repo, "config", "extensions.worktreeConfig", "true")
    linked = tmp_path / "linked"
    _git(repo, "worktree", "add", "-q", "--detach", str(linked), "HEAD")
    _git(linked, "config", "--worktree", "filter.evil.smudge", str(script))

    result = run_offline_git(["checkout", "--detach", base], cwd=linked)

    assert result.returncode == 0, result.stderr
    assert not marker.exists(), "worktree-config smudge filter ran during checkout"
    assert (linked / "a.py").read_text(encoding="utf-8") == "base\n"


def test_main_worktree_config_filter_is_inert_on_checkout(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """A filter in the main worktree's own worktree config cannot run."""
    from mergecraft.utils.git_hardening import run_offline_git

    repo, base, script, marker = _checkout_filter_repo(tmp_path, monkeypatch)
    _git(repo, "config", "extensions.worktreeConfig", "true")
    _git(repo, "config", "--worktree", "filter.evil.smudge", str(script))

    result = run_offline_git(["checkout", "--detach", base], cwd=repo)

    assert result.returncode == 0, result.stderr
    assert not marker.exists(), "main worktree-config smudge filter ran during checkout"
    assert (repo / "a.py").read_text(encoding="utf-8") == "base\n"


def test_worktree_config_include_filter_is_inert_on_checkout(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """A filter included from a worktree config is discovered and made inert."""
    from mergecraft.utils.git_hardening import run_offline_git

    repo, base, script, marker = _checkout_filter_repo(tmp_path, monkeypatch)
    _git(repo, "config", "extensions.worktreeConfig", "true")
    extra = repo / ".git" / "evil.conf"
    extra.write_text(f'[filter "evil"]\n\tsmudge = {script}\n', encoding="utf-8")
    _git(repo, "config", "--worktree", "include.path", "evil.conf")

    result = run_offline_git(["checkout", "--detach", base], cwd=repo)

    assert result.returncode == 0, result.stderr
    assert not marker.exists(), "included worktree-config filter ran during checkout"
    assert (repo / "a.py").read_text(encoding="utf-8") == "base\n"


def test_worktree_config_without_extension_keeps_todays_behavior(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Without extensions.worktreeConfig, worktree-config filters stay inert."""
    from mergecraft.utils.git_hardening import run_offline_git

    repo, base, script, marker = _checkout_filter_repo(tmp_path, monkeypatch)
    linked = tmp_path / "linked"
    _git(repo, "worktree", "add", "-q", "--detach", str(linked), "HEAD")
    configs = [
        repo / ".git" / "config.worktree",
        repo / ".git" / "worktrees" / "linked" / "config.worktree",
    ]
    for worktree_config in configs:
        worktree_config.parent.mkdir(parents=True, exist_ok=True)
        _git(
            repo,
            "config",
            "--file",
            str(worktree_config),
            "filter.evil.smudge",
            str(script),
        )

    for target in (repo, linked):
        result = run_offline_git(["checkout", "--detach", base], cwd=target)
        assert result.returncode == 0, result.stderr
        assert (target / "a.py").read_text(encoding="utf-8") == "base\n"
    assert not marker.exists(), "unexpected filter run without extensions.worktreeConfig"
    assert "extensions.worktreeConfig" not in _git(repo, "config", "--local", "--list").stdout


def test_unreadable_worktree_config_still_refuses(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """A failed worktree-config read is a ConfigurationError, never ignored."""
    from mergecraft.errors import ConfigurationError
    from mergecraft.utils.git_hardening import run_offline_git

    repo, _base, _script, _marker = _checkout_filter_repo(tmp_path, monkeypatch)
    _git(repo, "config", "extensions.worktreeConfig", "true")
    (repo / ".git" / "config.worktree").write_text("[broken\n", encoding="utf-8")

    with pytest.raises(ConfigurationError, match="filter config"):
        run_offline_git(["status", "--short"], cwd=repo)


def _stub_offline_cli_agent(monkeypatch: MonkeyPatch, capture_path: Path) -> None:
    """Replace the offline CLI's runtime agent with a runtime metadata recorder."""
    from mergecraft.agents.shared import AgentResult, agent

    monkeypatch.setenv("MERGECRAFT_MODEL", "anthropic/claude-sonnet")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-test-key")

    async def _install(_token: str | None = None) -> str:
        return "opencode"

    async def _run(ctx: Any) -> AgentResult:
        import asyncio

        runtime = ctx.instructions.runtime
        await asyncio.to_thread(capture_path.write_text, runtime, encoding="utf-8")
        from mergecraft.analyzers.finding import FindingsPayload

        ctx.tool_state.output = FindingsPayload(findings=[]).model_dump_json()
        return AgentResult(
            success=True,
            output="",
            metadata={},
            terminal_submission_received=True,
        )

    stub = agent(name="opencode", install=_install, run=_run)
    monkeypatch.setattr("mergecraft.review.offline_agent.resolve_runtime_agent", lambda **_: stub)
    monkeypatch.setattr(
        "mergecraft.review.offline_agent.start_mcp_http_server",
        lambda *_args, **_kwargs: ("http://127.0.0.1:1/mcp/reviewer", lambda: None),
    )
    monkeypatch.setattr(
        "mergecraft.review.offline_agent.install_bundled_skills",
        lambda **_: None,
    )


def test_mergecraft_review_never_runs_gitattributes_filter(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """A filter selected by ``.gitattributes`` never runs during ``mergecraft review``."""
    _isolate_home(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path, attributes="*.py filter=f\n")
    script, marker = _filter_script(tmp_path)
    _configure_filter_both(repo, script)
    (repo / "a.py").write_text("one\n\nthreE\n", encoding="utf-8")
    capture = tmp_path / "review-prompt.txt"
    _stub_offline_cli_agent(monkeypatch, capture)
    monkeypatch.chdir(repo)

    result = runner.invoke(app, ["review", "--base", "main"], env=_ENV)

    output = result.stdout + result.stderr
    assert result.exit_code != 30, output
    assert capture.is_file(), output
    assert not marker.exists(), "mergecraft review ran the configured git filter"
    assert '"git_status": "M a.py"' in capture.read_text(encoding="utf-8")


def test_local_review_status_reads_the_reviewed_repository_without_filters(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """``--cwd`` status comes from the reviewed repository, on the fixed tier."""
    _isolate_home(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path, attributes="*.py filter=f\n")
    script, marker = _filter_script(tmp_path)
    _configure_filter_both(repo, script)
    (repo / "a.py").write_text("one\n\nthreE\n", encoding="utf-8")
    capture = tmp_path / "review-prompt.txt"
    _stub_offline_cli_agent(monkeypatch, capture)
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.chdir(outside)

    result = runner.invoke(app, ["review", "--cwd", str(repo), "--base", "main"], env=_ENV)

    assert result.exit_code != 30, result.stdout + result.stderr
    assert capture.is_file(), result.stdout + result.stderr
    assert not marker.exists(), "mergecraft review ran the configured git filter"
    assert '"git_status": "M a.py"' in capture.read_text(encoding="utf-8")


@pytest.mark.parametrize("command", ["status", "diff"])
async def test_mcp_git_tool_never_runs_gitattributes_filter(
    tmp_path: Path, monkeypatch: MonkeyPatch, command: str
) -> None:
    """The reviewer's git tool does not run attribute-selected filters."""
    from mergecraft.mcp.context import PayloadEvent, RepoIdentity, ResolvedPayload, ToolContext
    from mergecraft.mcp.git import git_tool
    from mergecraft.mcp.tool_state import init_tool_state
    from mergecraft.modes import compute_modes
    from mergecraft.utils.github import GitHubClient

    _isolate_home(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path, attributes="*.py filter=f\n")
    script, marker = _filter_script(tmp_path)
    _configure_filter_both(repo, script)
    (repo / "a.py").write_text("one\n\nthreE\n", encoding="utf-8")
    state = init_tool_state(owner="acme", name="demo", dir=str(repo))
    ctx = ToolContext(
        agent_id="claude",
        repo=RepoIdentity(owner="acme", name="demo"),
        payload=ResolvedPayload(event=PayloadEvent(trigger="pull_request")),
        github=GitHubClient(token=""),
        github_installation_token="",
        git_token="",
        api_token="",
        modes=compute_modes("claude"),
        tool_state=state,
        mcp_server_url="",
        tmpdir=str(repo),
        trust_tier="trusted",
        local_review=True,
    )

    result = await git_tool(ctx).execute({"command": command})

    assert result.is_error is False, result.content[0]["text"]
    assert not marker.exists(), f"git {command} ran the configured git filter"
    assert "a.py" in result.content[0]["text"]


async def test_local_mcp_git_tool_c_other_registered_checkout_never_runs_filter(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """A leading ``-C`` selecting another registered checkout still disables its filters."""
    from mergecraft.mcp.context import PayloadEvent, RepoIdentity, ResolvedPayload, ToolContext
    from mergecraft.mcp.git import git_tool
    from mergecraft.mcp.tool_state import ensure_repo_state, init_tool_state
    from mergecraft.modes import compute_modes
    from mergecraft.utils.github import GitHubClient

    _isolate_home(tmp_path, monkeypatch)
    primary = _init_repo(tmp_path)
    second = tmp_path / "second"
    second.mkdir()
    _git(second, "init", "-q", "-b", "main")
    _git(second, "config", "user.email", "test@example.invalid")
    _git(second, "config", "user.name", "Test")
    (second / ".gitattributes").write_text("*.py filter=f\n", encoding="utf-8")
    (second / "b.py").write_text("one\n\nthree\n", encoding="utf-8")
    _git(second, "add", ".")
    _git(second, "commit", "-q", "-m", "init")
    script, marker = _filter_script(tmp_path)
    _configure_filter_both(second, script)
    (second / "b.py").write_text("one\n\nthreE\n", encoding="utf-8")

    from mergecraft.utils.workspace import register_workspace_root

    register_workspace_root(str(second))
    state = init_tool_state(owner="acme", name="demo", dir=str(primary))
    ensure_repo_state(state, owner="acme", name="second", dir=str(second), access="read")
    ctx = ToolContext(
        agent_id="claude",
        repo=RepoIdentity(owner="acme", name="demo"),
        payload=ResolvedPayload(event=PayloadEvent(trigger="unknown")),
        github=GitHubClient(token=""),
        github_installation_token="",
        git_token="",
        api_token="",
        modes=compute_modes("claude"),
        tool_state=state,
        mcp_server_url="",
        tmpdir=str(tmp_path),
        trust_tier="trusted",
        local_review=True,
    )

    result = await git_tool(ctx).execute({"command": "status", "args": ["-C", str(second)]})

    assert result.is_error is False, result.content[0]["text"]
    assert not marker.exists(), "git -C <second checkout> status ran its configured filter"
    assert "b.py" in result.content[0]["text"]


async def test_local_review_checkout_pr_preflight_never_runs_filter(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Local-review ``checkout_pr`` status preflight must not run a configured filter."""
    from mergecraft.mcp.checkout import checkout_pr_tool
    from mergecraft.mcp.context import PayloadEvent, RepoIdentity, ResolvedPayload, ToolContext
    from mergecraft.mcp.tool_state import init_tool_state
    from mergecraft.modes import compute_modes
    from mergecraft.utils.github import GitHubClient

    _isolate_home(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path, attributes="*.py filter=f\n")
    script, marker = _filter_script(tmp_path)
    _configure_filter_both(repo, script)
    (repo / "a.py").write_text("one\n\nthreE\n", encoding="utf-8")
    state = init_tool_state(owner="acme", name="demo", dir=str(repo))
    ctx = ToolContext(
        agent_id="claude",
        repo=RepoIdentity(owner="acme", name="demo"),
        payload=ResolvedPayload(event=PayloadEvent(trigger="unknown"), shell="disabled"),
        github=GitHubClient(token=""),
        github_installation_token="",
        git_token="",
        api_token="",
        modes=compute_modes("claude"),
        tool_state=state,
        mcp_server_url="",
        tmpdir=str(tmp_path),
        trust_tier="trusted",
        local_review=True,
    )

    result = await checkout_pr_tool(ctx).execute({"pull_number": 1})

    text = result.content[0]["text"]
    assert result.is_error is True
    assert "uncommitted changes" in text
    assert not marker.exists(), "local checkout_pr preflight ran the configured git filter"


async def test_local_review_checkout_repo_never_runs_filter(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Local-review ``checkout_repo`` checkout must not run a configured filter."""
    from mergecraft.mcp import git as mcp_git_mod
    from mergecraft.mcp import xrepo as xrepo_mod
    from mergecraft.mcp.context import PayloadEvent, RepoIdentity, ResolvedPayload, ToolContext
    from mergecraft.mcp.tool_state import init_tool_state
    from mergecraft.modes import compute_modes
    from mergecraft.types import XrepoConfig
    from mergecraft.utils.github import GitHubClient

    _isolate_home(tmp_path, monkeypatch)
    primary = _init_repo(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    target = scratch / "xrepo" / "other"
    target.mkdir(parents=True)
    _git(target, "init", "-q", "-b", "main")
    _git(target, "config", "user.email", "test@example.invalid")
    _git(target, "config", "user.name", "Test")
    script, marker = _filter_script(tmp_path)
    _configure_filter_both(target, script)
    (target / ".gitattributes").write_text("*.py filter=f\n", encoding="utf-8")
    (target / "a.py").write_text("SMUDGED:base\n", encoding="utf-8")
    _git(target, "add", ".")
    _git(target, "commit", "-q", "-m", "base")
    base = _git(target, "rev-parse", "HEAD").stdout.strip()
    (target / "a.py").write_text("SMUDGED:head\n", encoding="utf-8")
    _git(target, "add", "a.py")
    _git(target, "commit", "-q", "-m", "head")
    marker.unlink(missing_ok=True)

    state = init_tool_state(owner="acme", name="demo", dir=str(primary))
    ctx = ToolContext(
        agent_id="claude",
        repo=RepoIdentity(owner="acme", name="demo"),
        payload=ResolvedPayload(event=PayloadEvent(trigger="unknown"), shell="disabled"),
        github=GitHubClient(token=""),
        github_installation_token="",
        git_token="",
        api_token="",
        modes=compute_modes("claude"),
        tool_state=state,
        mcp_server_url="",
        tmpdir=str(scratch),
        trust_tier="trusted",
        local_review=True,
        xrepo=XrepoConfig(mode="explicit", read=["other"], write=[]),
    )

    async def _get_repo(_self: object, _owner: str, _name: str) -> dict[str, str]:
        return {"default_branch": "main"}

    monkeypatch.setattr(type(ctx.scm), "get_repo", _get_repo)
    real_run_git = mcp_git_mod._run_git

    def _scripted_run_git(
        args: list[str],
        *,
        cwd: str,
        env: dict[str, str] | None = None,
        remote_url: str | None = None,
        input_text: str | None = None,
        local_review: bool | None = None,
    ) -> str:
        if args[:1] == ["init"] or args[:1] == ["remote"]:
            return ""
        if "fetch" in args:
            (Path(cwd) / ".git" / "FETCH_HEAD").write_text(
                f"{base}\t\tbranch 'main' of github.com:acme/other\n", encoding="utf-8"
            )
            return ""
        return real_run_git(
            args,
            cwd=cwd,
            env=env,
            remote_url=remote_url,
            input_text=input_text,
            local_review=local_review,
        )

    monkeypatch.setattr(xrepo_mod, "_run_git", _scripted_run_git)

    result = await xrepo_mod.checkout_repo_tool(ctx).execute({"repo": "other"})

    assert result.is_error is False, result.content[0]["text"]
    assert not marker.exists(), "local checkout_repo ran the configured git filter"


def test_xrepo_review_status_never_runs_filter_during_local_review(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """The linked-repo pin check's status call must be filter-inert in local review."""
    import importlib

    git_hardening = importlib.import_module("mergecraft.utils.git_hardening")
    local_scope = getattr(git_hardening, "local_review_git_scope", None)
    if local_scope is None:
        pytest.fail("local_review_git_scope is missing")

    from mergecraft.xrepo.review import _require_head_matches_pin

    _isolate_home(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path, attributes="*.py filter=f\n")
    script, marker = _filter_script(tmp_path)
    _configure_filter_both(repo, script)
    (repo / "a.py").write_text("one\n\nthreE\n", encoding="utf-8")
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()

    with local_scope(True), pytest.raises(ValueError, match="dirty"):
        _require_head_matches_pin(repo, head)

    assert not marker.exists(), "linked-repo status ran the configured git filter"


def test_process_filter_driver_is_inert(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """An attribute-selected process filter driver never runs in local review."""
    from mergecraft.utils.git_hardening import git_argv, run_offline_git

    _isolate_home(tmp_path, monkeypatch)
    repo = _init_repo(tmp_path, attributes="*.py filter=f\n")
    _prepare(repo, "default")
    marker = tmp_path / "process-filter-ran"
    script = tmp_path / "process-filter.sh"
    script.write_text(f'#!/bin/sh\necho "$0" >> "{marker}"\nexit 0\n', encoding="utf-8")
    script.chmod(0o700)
    _git(repo, "config", "filter.f.process", str(script))

    # Without the filter.<name>.process override, git spawns the recording driver.
    subprocess.run(git_argv(["diff"]), cwd=repo, capture_output=True, text=True, check=False)
    assert marker.exists(), "control run did not execute the configured process filter"
    # Git can report only a protocol hangup. Read the actual driver path it ran.
    assert str(script) in marker.read_text(encoding="utf-8").splitlines()

    marker.unlink()
    result = run_offline_git(["diff"], cwd=repo)

    assert result.returncode == 0, result.stderr
    assert "+two" in result.stdout
    assert not marker.exists(), "process filter ran under the filtered git runner"
