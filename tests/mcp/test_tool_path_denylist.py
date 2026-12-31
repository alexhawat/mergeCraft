"""``upload_file``, ``git ls-remote`` and the shell share one resolved path denylist.

Each tool resolves a caller-named path before matching, refuses git credential
material and the askpass tree, and refuses operands outside the workspace.
Repositories are real git in ``tmp_path``.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
from typing import TYPE_CHECKING, Any

import pytest
from tests.mcp.test_git_tool import _ctx
from tests.support.policy_fixtures import commit_all, init_git_repo

from mergecraft.mcp import git as git_module
from mergecraft.mcp.git import git_tool
from mergecraft.mcp.git_guards import shell_command_denies_credential_paths
from mergecraft.mcp.upload import upload_file_tool
from mergecraft.utils.path_confinement import is_denied_credential_path

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.mcp.context import ToolContext


def _checkout(tmp_path: Path) -> Path:
    root = (tmp_path / "checkout").resolve()
    init_git_repo(root)
    (root / "README.md").write_text("hello\n", encoding="utf-8")
    commit_all(root, "initial")
    return root


def _upload_ctx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[ToolContext, Path]:
    monkeypatch.delenv("MERGECRAFT_API_URL", raising=False)
    monkeypatch.delenv("MERGECRAFT_TEMP_DIR", raising=False)
    monkeypatch.setenv("GITHUB_WORKSPACE", str(tmp_path / "checkout"))
    root = _checkout(tmp_path)
    ctx = _ctx(root)
    scratch = (tmp_path / "scratch").resolve()
    (scratch / "credentials").mkdir(parents=True)
    (scratch / "credentials" / "helper").write_text("x\n", encoding="utf-8")
    (scratch / "artifact.txt").write_text("evidence\n", encoding="utf-8")
    nested = root / ".git" / "modules" / "sub"
    nested.mkdir(parents=True)
    (nested / "config").write_text("[core]\n", encoding="utf-8")
    (root / ".git" / "config.worktree").write_text("[core]\n", encoding="utf-8")
    ctx.tmpdir = str(scratch)
    return ctx, root


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda r, _s: r / ".git" / "config", id="git-config"),
        pytest.param(lambda r, _s: r / ".git" / "objects" / ".." / "config", id="dotdot"),
        pytest.param(lambda _r, s: s / "credentials" / "helper", id="askpass-tree"),
        pytest.param(lambda r, _s: r / ".git" / "modules" / "sub" / "config", id="nested-git-dir"),
        pytest.param(lambda r, _s: r / ".git" / "config.worktree", id="worktree-config"),
    ],
)
async def test_upload_refuses_credential_material(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, build: Any
) -> None:
    ctx, root = await asyncio.to_thread(_upload_ctx, tmp_path, monkeypatch)
    target = build(root, tmp_path / "scratch")
    result = await upload_file_tool(ctx).execute({"path": str(target)})
    assert result.is_error is True
    assert "credential material" in result.content[0]["text"]


async def test_upload_reads_the_file_it_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A relative path is resolved against the checkout once, wherever the process runs."""
    ctx, root = await asyncio.to_thread(_upload_ctx, tmp_path, monkeypatch)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "README.md").write_text("from the process directory\n", encoding="utf-8")
    monkeypatch.chdir(elsewhere)
    result = await upload_file_tool(ctx).execute({"path": "README.md"})
    assert result.is_error is False, result.content[0]["text"]
    stored = tmp_path / "scratch" / "uploads" / "README.md"
    assert stored.read_bytes() == (root / "README.md").read_bytes()


async def test_upload_refuses_a_relative_symlink_from_any_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, root = await asyncio.to_thread(_upload_ctx, tmp_path, monkeypatch)
    (root / "link.txt").symlink_to(root / "README.md")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "link.txt").write_text("plain file\n", encoding="utf-8")
    monkeypatch.chdir(elsewhere)
    result = await upload_file_tool(ctx).execute({"path": "link.txt"})
    assert result.is_error is True
    assert "symlink" in result.content[0]["text"]
    assert not (tmp_path / "scratch" / "uploads").exists()


async def test_upload_refuses_a_path_that_is_not_a_regular_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, root = await asyncio.to_thread(_upload_ctx, tmp_path, monkeypatch)
    await asyncio.to_thread(os.mkfifo, root / "pipe")
    refused = [
        await upload_file_tool(ctx).execute({"path": str(target)})
        for target in (root / "pipe", root / ".git" / "objects", root / "missing.txt")
    ]
    assert [result.is_error for result in refused] == [True, True, True]
    assert "file not found" in refused[2].content[0]["text"]


async def test_upload_refuses_out_of_workspace_and_accepts_allowed_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, root = await asyncio.to_thread(_upload_ctx, tmp_path, monkeypatch)
    outside = tmp_path / "outside.txt"
    outside.write_text("x\n", encoding="utf-8")
    refused = await upload_file_tool(ctx).execute({"path": str(outside)})
    assert refused.is_error is True
    for allowed in (root / "README.md", tmp_path / "scratch" / "artifact.txt"):
        result = await upload_file_tool(ctx).execute({"path": str(allowed)})
        assert result.is_error is False, result.content[0]["text"]


def _ls_remote_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[ToolContext, Path]:
    monkeypatch.setenv("GITHUB_WORKSPACE", str(tmp_path))
    root = _checkout(tmp_path)
    remote = (tmp_path / "remote.git").resolve()
    subprocess.run(
        ["git", "clone", "-q", "--bare", str(root), str(remote)], check=True, capture_output=True
    )
    subprocess.run(
        ["git", "remote", "add", "origin", str(remote)], cwd=root, check=True, capture_output=True
    )
    stray = (tmp_path / "stray").resolve()
    init_git_repo(stray)
    return _ctx(root), stray


@pytest.mark.parametrize(
    "operand",
    [
        pytest.param(lambda s: [str(s)], id="absolute"),
        pytest.param(lambda _s: ["../stray"], id="relative"),
        pytest.param(lambda s: [f"file://{s}"], id="file-url"),
        pytest.param(lambda s: ["--heads", "--", str(s)], id="after-dashdash"),
        pytest.param(lambda _s: ["https://example.invalid/acme/demo.git"], id="network"),
        pytest.param(lambda _s: [".git/config"], id="credential"),
    ],
)
async def test_ls_remote_refuses_other_repositories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operand: Any
) -> None:
    ctx, stray = await asyncio.to_thread(_ls_remote_setup, tmp_path, monkeypatch)
    result = await git_tool(ctx).execute({"command": "ls-remote", "args": operand(stray)})
    assert result.is_error is True
    assert "Blocked" in result.content[0]["text"]


@pytest.mark.parametrize(
    "args",
    [
        pytest.param([], id="no-operand"),
        pytest.param(["origin"], id="origin"),
        pytest.param(["--heads", "origin"], id="origin-with-flag"),
        pytest.param(["."], id="own-checkout"),
    ],
)
async def test_ls_remote_allows_origin_and_own_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    ctx, _stray = await asyncio.to_thread(_ls_remote_setup, tmp_path, monkeypatch)
    result = await git_tool(ctx).execute({"command": "ls-remote", "args": args})
    assert result.is_error is False, result.content[0]["text"]


class _ArgsRecorder:
    """Record the args of every ``_run_git`` call, then run it."""

    def __init__(self) -> None:
        self.real = git_module._run_git
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str], **kwargs: Any) -> str:
        self.calls.append(list(args))
        return self.real(args, **kwargs)

    def ls_remote_calls(self) -> list[list[str]]:
        return [args for args in self.calls if "ls-remote" in args]


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        pytest.param([], ["ls-remote", "origin"], id="no-operand"),
        pytest.param(["--heads"], ["ls-remote", "--heads", "origin"], id="flag-only"),
        pytest.param(["--heads", "--"], ["ls-remote", "--heads", "--", "origin"], id="dashdash"),
        pytest.param(["origin"], ["ls-remote", "origin"], id="origin"),
        pytest.param(
            ["--heads", "origin", "main"], ["ls-remote", "--heads", "origin", "main"], id="pattern"
        ),
    ],
)
async def test_ls_remote_names_its_repository_explicitly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str], expected: list[str]
) -> None:
    ctx, _stray = await asyncio.to_thread(_ls_remote_setup, tmp_path, monkeypatch)
    recorder = _ArgsRecorder()
    monkeypatch.setattr(git_module, "_run_git", recorder)
    result = await git_tool(ctx).execute({"command": "ls-remote", "args": args})
    assert result.is_error is False, result.content[0]["text"]
    assert recorder.ls_remote_calls() == [expected]


@pytest.mark.parametrize(
    "args",
    [
        pytest.param([], id="no-operand"),
        pytest.param(["origin"], id="origin"),
        pytest.param(["-C", "src", "--heads"], id="from-a-subdirectory"),
    ],
)
async def test_ls_remote_origin_needs_a_configured_remote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    """Without an ``origin`` remote, a directory entry of that name is not queried."""
    monkeypatch.setenv("GITHUB_WORKSPACE", str(tmp_path))
    root = await asyncio.to_thread(_checkout, tmp_path)
    (root / "src").mkdir()
    await asyncio.to_thread(
        subprocess.run,
        ["git", "init", "-q", "--bare", str(root / "origin")],
        check=True,
        capture_output=True,
    )
    recorder = _ArgsRecorder()
    monkeypatch.setattr(git_module, "_run_git", recorder)
    result = await git_tool(_ctx(root)).execute({"command": "ls-remote", "args": args})
    assert result.is_error is True
    assert "Blocked" in result.content[0]["text"]
    assert recorder.ls_remote_calls() == []


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(["-C", "src", "."], id="dash-C"),
        pytest.param(["-C", "src", "--", ".."], id="dash-C-after-dashdash"),
        pytest.param(["--git-dir=.git", "."], id="git-dir"),
        pytest.param(["--work-tree", ".", ".git"], id="work-tree"),
    ],
)
async def test_ls_remote_refuses_a_relative_repository_beside_a_global_option(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    ctx, _stray = await asyncio.to_thread(_ls_remote_setup, tmp_path, monkeypatch)
    root = tmp_path / "checkout"
    (root / "src").mkdir()
    recorder = _ArgsRecorder()
    monkeypatch.setattr(git_module, "_run_git", recorder)
    result = await git_tool(ctx).execute({"command": "ls-remote", "args": args})
    assert result.is_error is True
    assert "absolute path" in result.content[0]["text"]
    assert recorder.ls_remote_calls() == []


async def test_ls_remote_accepts_an_absolute_checkout_beside_a_global_option(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, _stray = await asyncio.to_thread(_ls_remote_setup, tmp_path, monkeypatch)
    root = (tmp_path / "checkout").resolve()
    (root / "src").mkdir()
    recorder = _ArgsRecorder()
    monkeypatch.setattr(git_module, "_run_git", recorder)
    result = await git_tool(ctx).execute({"command": "ls-remote", "args": ["-C", "src", str(root)]})
    assert result.is_error is False, result.content[0]["text"]
    assert recorder.ls_remote_calls() == [["-C", str(root / "src"), "ls-remote", str(root)]]


def _credential_tree(tmp_path: Path) -> Path:
    root = tmp_path / "checkout"
    (root / ".git").mkdir(parents=True)
    (root / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (root / "README.md").write_text("hi\n", encoding="utf-8")
    return root


@pytest.mark.parametrize(
    "command",
    [
        "cd .git && cat config",
        "cd .git; cat ./config",
        "pushd .git >/dev/null; head -5 config",
        "cat .git/conf*",
        "cat .git/c?nfig",
        "cat .GIT/config",
        "cat .git/./config",
    ],
)
def test_shell_check_resolves_before_matching(tmp_path: Path, command: str) -> None:
    root = _credential_tree(tmp_path)
    assert (
        shell_command_denies_credential_paths(command, tmpdir=str(tmp_path), cwd=str(root))
        is not None
    )


@pytest.mark.parametrize("command", ["cat README.md", "cd src && ls", "grep -rn config ."])
def test_shell_check_allows_ordinary_commands(tmp_path: Path, command: str) -> None:
    root = _credential_tree(tmp_path)
    (root / "src").mkdir()
    assert (
        shell_command_denies_credential_paths(command, tmpdir=str(tmp_path), cwd=str(root)) is None
    )


def _git_directory_tree(tmp_path: Path) -> Path:
    root = _credential_tree(tmp_path)
    nested = root / ".git" / "modules" / "sub"
    nested.mkdir(parents=True)
    (nested / "config").write_text("[core]\n", encoding="utf-8")
    (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    return root


def _shell_refusal(command: str, root: Path, tmp_path: Path) -> str | None:
    return shell_command_denies_credential_paths(command, tmpdir=str(tmp_path), cwd=str(root))


@pytest.mark.parametrize(
    "command",
    [
        "cat .git/{config,HEAD}",
        "cat .git/{HEAD,conf{ig,x}}",
        "x=.git; cat $x/config",
        "d=.git; cat ${d}/config",
        "export G=.git && head -1 $G/config",
        "cat $PWD/.git/conf*",
        "cat $MC_SHELL_CHECK_DIR/config",
        "cat<.git/conf*",
        "cat 0<.git/c?nfig",
        "cat .git/modules/sub/config",
        "cd .git/modules && cat sub/config",
        "echo\\ #; cat .git/modules/sub/config",
        "cat .gi\\\nt/config",
        "cat .git/mod\\\nules/sub/config",
        'cat ".gi\\\nt/config"',
        "# note \\\ncat .git/modules/sub/config",
        "echo a \\\n# note\ncat .git/modules/sub/config",
    ],
)
def test_shell_check_expands_what_it_can_evaluate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    root = _git_directory_tree(tmp_path)
    monkeypatch.setenv("MC_SHELL_CHECK_DIR", str(root / ".git"))
    assert _shell_refusal(command, root, tmp_path) is not None


@pytest.mark.parametrize(
    "command",
    [
        "grep -r token .git",
        "grep -rn token .git/",
        "grep -r token ./src/../.git",
        "grep -r token .git/modules",
        "find .git -name 'conf*'",
        "tar cf - .git",
        "cp -r .git /tmp/copy",
        "zip -r out.zip .git",
        "cd .git && grep -r token .",
        "d=.git; tar cf - $d",
        "sudo ls .git",
        "rsync -r -g .git /tmp/copy",
        "grep -r token -name .git",
        "echo start\ngrep -r token .git",
        "ls # list first\ngrep -r token .git",
        "ls # it's quoted oddly\ngrep -r token .git",
        "ls src \\\n  && grep -r token .git",
    ],
)
def test_shell_check_refuses_reading_a_git_directory(tmp_path: Path, command: str) -> None:
    root = _git_directory_tree(tmp_path)
    assert _shell_refusal(command, root, tmp_path) is not None


@pytest.mark.parametrize(
    "command",
    [
        "ls .git",
        "ls -la .git/modules",
        "test -d .git",
        "[ -d .git ] && echo yes",
        "if [ -d .git ]; then echo repo; fi",
        "[[ -d .git ]]",
        "stat .git",
        "du -sh .git",
        "file .git",
        "echo .git",
        "cd .git && ls",
        "cat .git/HEAD",
        "find . -path ./.git -prune -o -type f -print",
        "find . -name .git -prune -o -print",
        "grep -rn foo --exclude-dir=.git .",
        "grep -rn foo --exclude-dir .git src",
        "rg foo -g .git",
        "tree -a -I .git",
        "tar cf out.tar --exclude=.git .",
        "grep -rn foo *",
        "grep -rn config .",
        "cat src/{app.py,missing.py}",
        "d=src; cat $d/app.py",
        "cat<README.md",
        "ls\ncat README.md",
        "ls src # not the .git directory",
        "echo 'a # b' && ls .git",
        "ls src \\\n  README.md",
        "cat README.md \\\n# not the .git directory",
        "echo '.gi\\\nt/config'",
    ],
)
def test_shell_check_keeps_ordinary_git_directory_uses(tmp_path: Path, command: str) -> None:
    root = _git_directory_tree(tmp_path)
    assert _shell_refusal(command, root, tmp_path) is None


def test_shell_check_refuses_more_brace_alternatives_than_it_evaluates(tmp_path: Path) -> None:
    root = _git_directory_tree(tmp_path)
    command = "echo " + "{a,b,c,d}" * 6
    assert _shell_refusal(command, root, tmp_path) is not None
    assert _shell_refusal("echo {a,b}{c,d}", root, tmp_path) is None


def test_denylist_matches_by_file_identity(tmp_path: Path) -> None:
    root = _credential_tree(tmp_path)
    link = tmp_path / "alias"
    link.symlink_to(root / ".git" / "config")
    assert is_denied_credential_path(str(link), cwd=str(tmp_path), checkout_roots=[str(root)])
    assert not is_denied_credential_path("README.md", cwd=str(root))
