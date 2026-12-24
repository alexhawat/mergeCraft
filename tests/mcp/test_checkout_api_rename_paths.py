"""Files-API rename metadata must describe the same paths as a Git diff."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from mergecraft.analyzers.scope import parse_diff_scope
from mergecraft.mcp.checkout import _diff_from_pull_files, pull_request_path_expectations
from mergecraft.utils.diff_paths import changed_paths_from_diff


@pytest.mark.parametrize("patch", [None, "@@ -1 +1 @@\n-old\n+new"])
@pytest.mark.parametrize(
    ("previous", "filename"),
    [
        ("docs/plan b/x.md", "docs/plan b/y.md"),
        ('docs/old"name.md', 'docs/new"name.md'),
        ("docs/old\tname.md", "docs/new\tname.md"),
        ("docs/old\nname.md", "docs/new\nname.md"),
        ("docs/old\\name.md", "docs/new\\name.md"),
        ("docs/café.md", "docs/après.md"),
        (" old.md ", " new.md "),
    ],
)
async def test_files_api_rename_roundtrips_scope(
    previous: str, filename: str, patch: str | None
) -> None:
    ctx: Any = SimpleNamespace(
        repo=SimpleNamespace(owner="acme", name="demo"),
        scm=SimpleNamespace(
            get=AsyncMock(
                return_value=[
                    {
                        "filename": filename,
                        "previous_filename": previous,
                        "status": "renamed",
                        "sha": "same",
                        "patch": patch,
                        "additions": int(patch is not None),
                        "deletions": int(patch is not None),
                    }
                ]
            )
        ),
    )
    required, allowed = await pull_request_path_expectations(ctx, pull_number=42)
    assert required == {filename}
    assert allowed == {previous, filename}
    ctx.scm.get.side_effect = [
        ctx.scm.get.return_value,
        {"merge_base_commit": {"sha": "common"}},
        {"sha": "same"},
    ]
    diff = await _diff_from_pull_files(ctx, pull_number=42, base_sha="base", head_sha="head")
    assert set(changed_paths_from_diff(diff)) == {previous, filename}
    assert "rename from " in diff
    assert "rename to " in diff
    assert parse_diff_scope(diff).hunk_ranges == ({filename: [(1, 1)]} if patch else {})
    assert not diff.unreviewable_paths
    assert not diff.truncated


@pytest.mark.parametrize(("old", "missing"), [("same", False), ("edited", True), (None, True)])
async def test_compare_patchless_rename(old: str | None, missing: bool) -> None:
    files = [
        {"filename": "new.py", "previous_filename": "old.py", "status": "renamed", "sha": "same"}
    ]
    get = AsyncMock(side_effect=[files, {"merge_base_commit": {"sha": "common"}}, {"sha": old}])
    ctx: Any = SimpleNamespace(
        repo=SimpleNamespace(owner="owner", name="repo"), scm=SimpleNamespace(get=get)
    )
    diff = await _diff_from_pull_files(ctx, pull_number=1, base_sha="base", head_sha="head")
    assert diff.unreviewable_paths == (["new.py"] if missing else [])
    get.assert_called_with("/repos/owner/repo/contents/old.py", params={"ref": "common"})
    assert diff.comparison_failed is (old is None)


async def test_bound_rename_requests() -> None:
    files = [
        {
            "filename": f"new{i}.py",
            "previous_filename": f"old{i}.py",
            "status": "renamed",
            "sha": "same",
        }
        for i in range(52)
    ]
    get = AsyncMock(
        side_effect=[files, {"merge_base_commit": {"sha": "common"}}, *[{"sha": "same"}] * 50]
    )
    ctx: Any = SimpleNamespace(
        repo=SimpleNamespace(owner="owner", name="repo"), scm=SimpleNamespace(get=get)
    )
    diff = await _diff_from_pull_files(ctx, pull_number=1, base_sha="base", head_sha="head")
    assert diff.unreviewable_paths == ["new50.py", "new51.py"]
    assert get.await_count == 52


@pytest.mark.parametrize(
    ("name", "missing"),
    [
        pytest.param(
            "Gemfile", True, marks=pytest.mark.xfail(reason="green after W3", strict=True)
        ),
        pytest.param("tool", True, marks=pytest.mark.xfail(reason="green after W3", strict=True)),
        ("logo.png", False),
    ],
)
async def test_a_patchless_rename_of_any_reviewable_type_is_compared(
    name: str, missing: bool
) -> None:
    files = [
        {"filename": f"b/{name}", "previous_filename": f"a/{name}", "status": "renamed", "sha": "x"}
    ]
    get = AsyncMock(side_effect=[files, {"merge_base_commit": {"sha": "common"}}, {"sha": "y"}])
    ctx: Any = SimpleNamespace(
        repo=SimpleNamespace(owner="owner", name="repo"), scm=SimpleNamespace(get=get)
    )

    diff = await _diff_from_pull_files(ctx, pull_number=1, base_sha="base", head_sha="head")

    assert diff.unreviewable_paths == ([f"b/{name}"] if missing else [])
