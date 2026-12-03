"""The browser modules run under ``node --test`` (K-UI 3)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
JS_TESTS = REPO / "tests" / "friend" / "js"


def _run(*names: str) -> None:
    node = shutil.which("node")
    assert node is not None, "node 20 or newer is required to test the browser modules"
    files = [str(JS_TESTS / name) for name in names]
    result = subprocess.run(
        [node, "--test", *files],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_friend_modules_under_node() -> None:
    _run("app.test.js", "pipeline.test.js", "token.test.js")


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_store_module_under_node() -> None:
    _run("store.test.js")


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_graph_module_under_node() -> None:
    _run("graph.test.js")


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_diff_module_under_node() -> None:
    _run("diff.test.js")
