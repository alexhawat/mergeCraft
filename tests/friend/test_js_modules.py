"""The browser modules run under ``node --test`` (K-UI 3)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
JS_TESTS = REPO / "tests" / "friend" / "js"


def test_token_module_under_node() -> None:
    node = shutil.which("node")
    assert node is not None, "node 20 or newer is required to test the browser modules"
    files = sorted(str(path) for path in JS_TESTS.glob("*.test.js"))
    assert files, "no JavaScript test files found"
    result = subprocess.run(
        [node, "--test", *files],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
