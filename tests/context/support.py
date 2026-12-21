"""Shared helpers for context engine tests (DG3.1 RED)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from tests.analyzers.support import import_module

REPO_INSTRUCTIONS_HEADER = "************* REPO INSTRUCTIONS *************"
STANDING_INSTRUCTIONS_HEADER = "************* STANDING INSTRUCTIONS *************"
FENCE_OPEN = "<<<UNTRUSTED-MERGECRAFT-CONTENT"


def import_context_module(name: str) -> Any:
    """Lazy import for ``mergecraft.context.*`` symbols."""
    return import_module(f"mergecraft.context.{name}")


def git_run(*args: str, cwd: Path) -> str:
    """Run a git command and return stripped stdout."""
    return subprocess.check_output(["git", *args], cwd=cwd, text=True).strip()


def git_init_repo(root: Path) -> None:
    """Initialize a git repo with an initial commit."""
    root.mkdir(parents=True, exist_ok=True)
    git_run("init", cwd=root)
    git_run("-c", "user.email=test@example.com", "-c", "user.name=Test User", "add", "-A", cwd=root)


def git_commit_all(root: Path, message: str = "init") -> str:
    """Commit all tracked files and return the commit SHA."""
    git_run(
        "-c",
        "user.email=test@example.com",
        "-c",
        "user.name=Test User",
        "add",
        "-A",
        cwd=root,
    )
    git_run(
        "-c",
        "user.email=test@example.com",
        "-c",
        "user.name=Test User",
        "commit",
        "-m",
        message,
        cwd=root,
    )
    return git_run("rev-parse", "HEAD", cwd=root)


def section_text(prompt: str, header: str) -> str:
    """Return the body of a prompt section up to the next banner header."""
    if header not in prompt:
        return ""
    start = prompt.index(header) + len(header)
    rest = prompt[start:].lstrip("\n")
    next_banner = rest.find("************* ")
    if next_banner == -1:
        return rest
    return rest[:next_banner]


def fenced_blocks(prompt: str) -> list[str]:
    """Return every UNTRUSTED-MERGECRAFT-CONTENT fence block in ``prompt``."""
    blocks: list[str] = []
    cursor = 0
    while True:
        open_idx = prompt.find(FENCE_OPEN, cursor)
        if open_idx == -1:
            break
        close_marker = "<<<END-UNTRUSTED-MERGECRAFT-CONTENT"
        close_idx = prompt.find(close_marker, open_idx)
        if close_idx == -1:
            break
        end = prompt.find("\n", close_idx)
        blocks.append(prompt[open_idx : end if end != -1 else len(prompt)])
        cursor = close_idx + len(close_marker)
    return blocks
