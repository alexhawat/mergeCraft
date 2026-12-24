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
    [
        ("a.py", "+", True),
        pytest.param(
            "a.png", "+", True, marks=pytest.mark.xfail(reason="green after W3", strict=True)
        ),
        pytest.param(
            "Gemfile", "+", True, marks=pytest.mark.xfail(reason="green after W3", strict=True)
        ),
        pytest.param(
            "tool", "+", True, marks=pytest.mark.xfail(reason="green after W3", strict=True)
        ),
        ("a.py", " ", False),
        ("tool", " ", False),
    ],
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


_NEW = "version https://git-lfs.github.com/spec/v1"
_OLD = "version https://hawser.github.com/spec/v1"
_REST = f"+oid sha256:{'a' * 64}\n+size 123\n"


def _limitations(tmp_path: Path, hunk: str) -> tuple[str, ...]:
    source = tmp_path / "input.diff"
    source.write_text(f"diff --git a/tool b/tool\n--- a/tool\n+++ b/tool\n{hunk}", encoding="utf-8")
    built = materialize_diff(cwd=tmp_path, out_dir=tmp_path, diff_file=source)
    return built.coverage_limitations


_NAMED = ("large-file pointer not reviewed: tool",)


@pytest.mark.parametrize(
    "hunk",
    [
        f"@@ -0,0 +1,3 @@\n+{_OLD}\n{_REST}",
        f"@@ -0,0 +1,3 @@\n+version http://git-media.io/v/2\n{_REST}",
        f"@@ -0,0 +1,3 @@\n+{_NEW}\r\n{_REST}",
        f"@@ -0,0 +1,4 @@\n+\n+{_NEW}\n{_REST}",
        f"@@ -0,0 +1,4 @@\n+{_NEW}\n+ext-0-{'z' * 1500} sha256:{'c' * 64}\n{_REST}",
        f"@@ -1,2 +1,3 @@\n-code = 1\n-more = 2\n+{_NEW}\n{_REST}",
        # The replaced file only quotes the signature.
        f"@@ -1,2 +1,3 @@\n-code = 1\n-{_NEW}\n+{_NEW}\n{_REST}",
    ],
    ids=["older", "oldest", "crlf", "blank-first", "long", "replaces-code", "replaces-quote"],
)
@pytest.mark.xfail(reason="green after W3", strict=True)
def test_a_head_pointer_is_named_whatever_its_form(tmp_path: Path, hunk: str) -> None:
    assert _limitations(tmp_path, hunk) == _NAMED


@pytest.mark.parametrize(
    "hunk",
    [
        f"@@ -1,3 +1,3 @@\n {_NEW}\n-oid sha256:{'b' * 64}\n-size 1\n{_REST}",
        f"@@ -1,3 +1,3 @@\n-{_OLD}\n-oid sha256:{'b' * 64}\n-size 1\n+{_NEW}\n{_REST}",
        f"@@ -7,2 +7,3 @@\n text\n+{_NEW}\n more\n",
        f"@@ -1,3 +1 @@\n-{_NEW}\n-oid sha256:{'b' * 64}\n-size 1\n+code = 1\n",
        f"@@ -0,0 +1,2 @@\n+see:\n+{_NEW}\n",
    ],
    ids=["new-object", "new-signature", "quoted-later", "pointer-removed", "quoted-second"],
)
def test_other_changes_that_hold_the_signature_stay_reviewable(tmp_path: Path, hunk: str) -> None:
    assert _limitations(tmp_path, hunk) == ()
