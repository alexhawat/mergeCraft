"""Both review paths must report changes delivered as large-file pointers."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from mergecraft.mcp.checkout import _diff_from_pull_files, _git_review_diff
from mergecraft.utils.offline_diff import materialize_diff


@pytest.mark.parametrize(
    ("name", "prefix", "expected"),
    [("a.py", "+", True), ("a.png", "+", False), ("a.py", " ", False)],
)
async def test_source_pointer(
    name: str, prefix: str, expected: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    patch = f"@@ -1 +1,3 @@\n{prefix}version https://git-lfs.github.com/spec/v1\n+oid sha256:{'a' * 64}\n+size 123\n"
    text = f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n{patch}"
    source = tmp_path / "input.diff"
    source.write_text(text)
    result = materialize_diff(cwd=tmp_path, out_dir=tmp_path, diff_file=source)
    assert bool(result.coverage_limitations) is expected
    monkeypatch.setattr("mergecraft.mcp.checkout._run_git", lambda *a, **kw: text)
    assert _git_review_diff([], cwd=str(tmp_path))[1] == ([name] if expected else [])
    get = AsyncMock(return_value=[{"filename": name, "patch": patch}])
    ctx: Any = SimpleNamespace(
        repo=SimpleNamespace(owner="a", name="b"), scm=SimpleNamespace(get=get)
    )
    api = await _diff_from_pull_files(ctx, pull_number=1)
    assert api.unreviewable_paths == ([name] if expected else [])
