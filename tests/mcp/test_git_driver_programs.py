"""Programs a repository's own config names do not run on MCP git spawns.

Every ``_run_git`` spawn overrides the diff and merge driver programs named in
the repository's config; local review also overrides its filter drivers, while
the hosted Action keeps repository filters. Remote subcommands are refused when
the repository names its own transfer program. Each test uses real git in
``tmp_path`` and a driver that only creates a marker file.
"""

from __future__ import annotations

import asyncio
import subprocess
from typing import TYPE_CHECKING, Any

import pytest
from tests.mcp.test_git_tool import _ctx
from tests.support.policy_fixtures import init_git_repo

from mergecraft.mcp import git as git_module
from mergecraft.mcp.git import git_fetch_tool, git_tool

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.mcp.context import ToolContext


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def _marking(markers: Path, name: str, then: str = "") -> str:
    """A driver command line that creates ``markers/<name>`` and runs *then*."""
    return f"sh -c 'touch {markers / name}; {then}' --"


def _checkout_with_drivers(tmp_path: Path) -> tuple[Path, Path]:
    """A checkout whose own config names a program for each driver kind.

    ``left`` and ``main`` both changed ``notes.txt`` after ``base``, and the
    work tree holds a further edit, so diff, blame and merge all have work.
    """
    markers = tmp_path / "markers"
    markers.mkdir()
    root = (tmp_path / "checkout").resolve()
    init_git_repo(root)
    (root / ".gitattributes").write_text(
        "*.txt diff=conv filter=flt merge=mrg\n*.dat diff=cmd\n", encoding="utf-8"
    )
    (root / "notes.txt").write_text("1\n2\n3\n", encoding="utf-8")
    (root / "blob.dat").write_text("1\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base")
    _git(root, "branch", "-M", "main")
    _git(root, "checkout", "-qb", "left")
    (root / "notes.txt").write_text("1 left\n2\n3\n", encoding="utf-8")
    _git(root, "commit", "-qam", "left")
    _git(root, "checkout", "-q", "main")
    (root / "notes.txt").write_text("1\n2\n3 main\n", encoding="utf-8")
    (root / "blob.dat").write_text("2\n", encoding="utf-8")
    _git(root, "commit", "-qam", "main")
    (root / "notes.txt").write_text("1\n2\n3 work tree\n", encoding="utf-8")
    (root / "blob.dat").write_text("3\n", encoding="utf-8")
    _git(root, "config", "diff.conv.textconv", _marking(markers, "textconv", 'cat "$1"'))
    _git(root, "config", "diff.conv.cachetextconv", "true")
    _git(root, "config", "diff.cmd.command", _marking(markers, "diff-command"))
    _git(root, "config", "diff.external", _marking(markers, "diff-external"))
    _git(root, "config", "merge.mrg.driver", _marking(markers, "merge-driver"))
    _git(root, "config", "filter.flt.clean", _marking(markers, "filter-clean", "cat"))
    _git(root, "config", "filter.flt.smudge", _marking(markers, "filter-smudge", "cat"))
    return root, markers


def _created(markers: Path) -> list[str]:
    return sorted(entry.name for entry in markers.iterdir())


def _run_allowing_exit(args: list[str], *, cwd: Path, local_review: bool) -> None:
    """Run through ``_run_git``; a non-zero git exit is not what these tests assert."""
    try:
        git_module._run_git(args, cwd=str(cwd), local_review=local_review)
    except git_module._GitCommandError:
        return


_DIFF_FORMS = [
    pytest.param(["status", "-vv"], id="status-verbose"),
    pytest.param(["log", "-1", "--binary"], id="log-binary"),
    pytest.param(["log", "-1", "--dd"], id="log-diff-merges"),
    pytest.param(["log", "-1", "-p"], id="log-patch"),
    pytest.param(["show", "HEAD"], id="show"),
    pytest.param(["diff", "HEAD~1", "HEAD"], id="diff-commits"),
    pytest.param(["merge-tree", "--write-tree", "main", "left"], id="merge-tree"),
]


@pytest.mark.parametrize("args", _DIFF_FORMS)
def test_diff_and_merge_drivers_named_in_checkout_config_do_not_run(
    tmp_path: Path, args: list[str]
) -> None:
    root, markers = _checkout_with_drivers(tmp_path)
    _run_allowing_exit(args, cwd=root, local_review=False)
    assert [name for name in _created(markers) if not name.startswith("filter-")] == []


def test_a_driver_name_with_an_equals_sign_is_overridden(tmp_path: Path) -> None:
    root, markers = _checkout_with_drivers(tmp_path)
    (root / ".gitattributes").write_text("*.txt diff=a=b.c\n", encoding="utf-8")
    _git(root, "config", "diff.a=b.c.textconv", _marking(markers, "textconv-named", 'cat "$1"'))
    _run_allowing_exit(["status", "-vv"], cwd=root, local_review=False)
    assert _created(markers) == []


def test_the_hosted_action_keeps_repository_filter_drivers(tmp_path: Path) -> None:
    root, markers = _checkout_with_drivers(tmp_path)
    _run_allowing_exit(["diff"], cwd=root, local_review=False)
    assert _created(markers) == ["filter-clean"]


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(["blame", "notes.txt"], id="blame"),
        pytest.param(["status", "-vv"], id="status-verbose"),
        pytest.param(["diff"], id="diff"),
        pytest.param(["log", "-1", "--binary"], id="log-binary"),
    ],
)
def test_local_review_also_makes_filter_drivers_inert(tmp_path: Path, args: list[str]) -> None:
    root, markers = _checkout_with_drivers(tmp_path)
    _run_allowing_exit(args, cwd=root, local_review=True)
    assert _created(markers) == []


async def test_the_git_tool_overrides_drivers_named_in_checkout_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_WORKSPACE", str(tmp_path))
    root, markers = await asyncio.to_thread(_checkout_with_drivers, tmp_path)
    result = await git_tool(_ctx(root)).execute({"command": "status", "args": ["-vv"]})
    assert result.is_error is False, result.content[0]["text"]
    assert "3 work tree" in result.content[0]["text"]
    assert [name for name in _created(markers) if not name.startswith("filter-")] == []


class _SpawnSpy:
    """Wrap ``subprocess.Popen`` and keep the argv of each git child."""

    def __init__(self) -> None:
        self.real = subprocess.Popen
        self.calls: list[list[str]] = []

    def __call__(self, argv: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(argv, list) and argv and argv[0] == "git":
            self.calls.append(list(argv))
        return self.real(argv, *args, **kwargs)


def test_a_spawn_without_a_subcommand_runs_without_a_driver_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spy = _SpawnSpy()
    monkeypatch.setattr(subprocess, "Popen", spy)
    assert git_module._run_git(["--version"], cwd=str(tmp_path)).startswith("git version ")
    assert [argv[-1] for argv in spy.calls] == ["--version"]


def test_a_spawn_outside_a_repository_still_runs(tmp_path: Path) -> None:
    git_module._run_git(["init", "-q"], cwd=str(tmp_path))
    assert (tmp_path / ".git").is_dir()


def test_a_failed_driver_listing_stops_the_spawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _markers = _checkout_with_drivers(tmp_path)
    (root / ".git" / "config").write_text('[diff "unterminated\n', encoding="utf-8")
    spy = _SpawnSpy()
    monkeypatch.setattr(subprocess, "Popen", spy)
    with pytest.raises(RuntimeError, match="driver settings"):
        git_module._run_git(["status"], cwd=str(root))
    assert [argv for argv in spy.calls if "status" in argv] == []


def _checkout_with_remote_program(tmp_path: Path) -> tuple[ToolContext, Path]:
    """A checkout whose ``origin`` is a local repository reached through a named program."""
    marker = tmp_path / "transfer-program-ran"
    root = (tmp_path / "checkout").resolve()
    init_git_repo(root)
    (root / "README.md").write_text("hello\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "initial")
    remote = (tmp_path / "remote.git").resolve()
    _git(tmp_path, "clone", "-q", "--bare", str(root), str(remote))
    _git(root, "remote", "add", "origin", str(remote))
    _git(
        root,
        "config",
        "remote.origin.uploadpack",
        f"sh -c 'touch {marker}; exec git-upload-pack \"$@\"' --",
    )
    return _ctx(root), marker


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(
            lambda ctx: git_tool(ctx).execute({"command": "ls-remote", "args": ["origin"]}),
            id="ls-remote",
        ),
        pytest.param(lambda ctx: git_fetch_tool(ctx).execute({}), id="git-fetch"),
    ],
)
async def test_remote_subcommands_refuse_a_configured_remote_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, call: Any
) -> None:
    monkeypatch.setenv("GITHUB_WORKSPACE", str(tmp_path))
    ctx, marker = await asyncio.to_thread(_checkout_with_remote_program, tmp_path)
    result = await call(ctx)
    assert result.is_error is True
    assert "transfer program" in result.content[0]["text"]
    assert not marker.exists()


async def test_other_subcommands_still_run_beside_a_configured_remote_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_WORKSPACE", str(tmp_path))
    ctx, marker = await asyncio.to_thread(_checkout_with_remote_program, tmp_path)
    result = await git_tool(ctx).execute({"command": "log", "args": ["-1", "--format=%s"]})
    assert result.is_error is False, result.content[0]["text"]
    assert not marker.exists()
