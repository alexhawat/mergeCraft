"""The invocations the reviewer prompts and the tool's own docs rely on still run.

Characterisation, not new work: every call below reaches real git on a scratch
checkout with an ``origin`` and returns success. An option table that refuses one
of these is a behaviour regression, so these are unmarked and must pass before
and after the parse-once change.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from mergecraft.mcp.context import PayloadEvent, RepoIdentity, ResolvedPayload, ToolContext
from mergecraft.mcp.git import git_tool
from mergecraft.mcp.tool_state import init_tool_state
from mergecraft.modes import compute_modes
from mergecraft.utils.github import GitHubClient


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main", ".")
    _git(repo, "config", "user.email", "placeholder@example.com")
    _git(repo, "config", "user.name", "placeholder")
    (repo / "README.md").write_text("first line\nMC tracked line\n", encoding="utf-8")
    (repo / "patterns.txt").write_text("README\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "first")
    (repo / "README.md").write_text(
        "first line\nMC tracked line\nsecond commit\n", encoding="utf-8"
    )
    _git(repo, "commit", "-qam", "second")
    _git(repo, "tag", "v1")
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True, capture_output=True)
    _git(repo, "remote", "add", "origin", str(bare))
    _git(repo, "push", "-q", "-u", "origin", "main")
    return repo


def _ctx(root: Path) -> ToolContext:
    return ToolContext(
        agent_id="claude",
        repo=RepoIdentity(owner="acme", name="demo"),
        payload=ResolvedPayload(event=PayloadEvent(trigger="pull_request"), shell="restricted"),
        github=GitHubClient(token=""),
        github_installation_token="",
        git_token="",
        api_token="",
        modes=compute_modes("claude"),
        tool_state=init_tool_state(owner="acme", name="demo", dir=str(root)),
        mcp_server_url="",
        tmpdir=str(root),
        trust_tier="trusted",
    )


async def _run(repo: Path, command: str, args: list[str]) -> dict[str, Any]:
    result = await git_tool(_ctx(repo)).execute({"command": command, "args": args})
    text = result.content[0]["text"]
    assert result.is_error is False, (command, args, text)
    return {"text": text}


DOCUMENTED_INVOCATIONS: list[tuple[str, list[str], str]] = [
    ("diff", ["--merge-base", "origin/main"], "merge-base-option"),
    ("diff", ["origin/main...HEAD"], "three-dot"),
    ("diff", ["--stat", "HEAD~1..HEAD"], "stat"),
    ("diff", ["-m"], "merge-diff-short-form"),
    ("diff", ["--cached"], "staged"),
    ("diff", ["--staged"], "staged-alias"),
    ("diff", ["-R", "HEAD~1"], "reverse"),
    ("log", ["-R", "--oneline"], "log-reverse"),
    ("diff", ["--ignore-all-space"], "ignore-all-space"),
    ("diff", ["--break-rewrites=50%"], "break-rewrites-value"),
    ("rev-list", ["--objects", "--all"], "rev-list-objects"),
    ("rev-parse", ["-q", "--verify", "HEAD"], "rev-parse-quiet"),
    ("branch", ["--ignore-case", "--list"], "branch-ignore-case"),
    ("describe", ["--exact-match", "--tags"], "describe-exact-match"),
    ("for-each-ref", ["--ignore-case", "--sort=refname"], "for-each-ref-ignore-case"),
    ("log", ["--oneline", "-n", "5"], "oneline"),
    ("log", ["-1", "--format=%H"], "format"),
    ("log", ["-p", "-1", "--", "README.md"], "patch-path"),
    ("show", ["HEAD:README.md"], "show-path"),
    ("blame", ["-L", "1,1", "--", "README.md"], "blame-range"),
    ("grep", ["-n", "-e", "MC", "--", "README.md"], "grep-pattern"),
    ("grep", ["-n", "-A", "3", "MC"], "grep-context"),
    ("grep", ["--after=60", "MC"], "grep-dropped-context"),
    ("grep", ["-fpatterns.txt", "-n", "--", "README.md"], "grep-pattern-file"),
    ("diff", ["-Opatterns.txt", "HEAD~1"], "diff-order-file"),
    ("ls-files", ["-co", "--exclude-standard"], "ls-files"),
    ("ls-tree", ["-r", "HEAD"], "ls-tree"),
    ("merge-base", ["--is-ancestor", "HEAD~1", "HEAD"], "is-ancestor"),
    ("merge-base", ["HEAD~1", "HEAD"], "merge-base"),
    ("cat-file", ["-e", "HEAD:README.md"], "cat-file-exists"),
    ("rev-parse", ["--abbrev-ref", "HEAD"], "abbrev-ref"),
    ("status", ["-sb"], "status"),
    ("branch", ["-a"], "branch"),
    ("for-each-ref", ["--format=%(refname)", "refs/heads"], "for-each-ref"),
    ("ls-remote", ["--tags", "origin"], "ls-remote"),
    ("config", ["--get", "user.name"], "config-get"),
    ("describe", ["--tags", "--always"], "describe"),
    ("rev-list", ["--count", "HEAD"], "rev-list-count"),
]


@pytest.mark.parametrize(
    ("command", "args", "case_id"),
    [
        pytest.param(command, args, case_id, id=case_id)
        for command, args, case_id in DOCUMENTED_INVOCATIONS
    ],
)
async def test_documented_invocation_still_runs(
    checkout: Path, command: str, args: list[str], case_id: str
) -> None:
    await _run(checkout, command, args)


async def test_oversized_grep_context_still_reports_the_read_hint(checkout: Path) -> None:
    """``--after=60`` is an abbreviation; it resolves to the dropped-context path."""
    result = await _run(checkout, "grep", ["--after=60", "MC"])

    assert "file-read tool" in result["text"]
