"""Check the remaining Markdown regression fixture and lint product code."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from tests.ci.workflow_support import REPO_ROOT

_MARKDOWN_FILES = ("docs/agents-sdk.md",)

# What ruff says about a marker directive written as ordinary prose. The message
# wraps the directive in backticks; the needle is split so this source line is
# not itself read as a directive.
_INVALID_NOQA = "Invalid `# " + "noqa`"


def _ruff(args: list[str]) -> subprocess.CompletedProcess[str]:
    """Run ``sys.executable -m ruff <args>`` from the repository root."""
    return subprocess.run(
        [sys.executable, "-m", "ruff", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )


def test_markdown_code_blocks_are_formatted() -> None:
    """``ruff format --check`` accepts every Markdown code block the issue lists."""
    root = Path(REPO_ROOT)
    missing = [name for name in _MARKDOWN_FILES if not (root / name).is_file()]
    assert not missing, f"the issue's Markdown files are gone: {missing}"
    result = _ruff(["format", "--check", *_MARKDOWN_FILES])
    assert result.returncode == 0, (
        f"ruff format --check rejects a Markdown code block:\n{result.stdout}{result.stderr}"
    )


def test_ruff_check_src_emits_no_warning() -> None:
    """``ruff check src`` exits 0 and prints no invalid-noqa warning."""
    # ``--no-cache``: ruff 0.17.6 caches "already parsed" state and suppresses
    # the invalid-noqa diagnostic on a warm cache, which would hide the drift.
    result = _ruff(["check", "src", "--no-cache"])
    assert result.returncode == 0, f"ruff check src failed:\n{result.stdout}{result.stderr}"
    assert _INVALID_NOQA not in result.stderr, (
        f"ruff check src warns about an invalid noqa directive:\n{result.stderr}"
    )
