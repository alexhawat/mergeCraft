"""The browser modules run under ``node --test`` (K-UI 3)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_token_module_under_node() -> None:
    node = shutil.which("node")
    assert node is not None, "node 20 or newer is required to test the browser modules"
    result = subprocess.run(
        [node, "--test", "tests/friend/js"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
