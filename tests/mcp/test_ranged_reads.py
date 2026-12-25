"""A reviewer without a file-read tool can read every changed line and is credited exactly."""

from __future__ import annotations

import asyncio
import json
import subprocess
from typing import TYPE_CHECKING, Any

import pytest
from tests.mcp.test_git_tool import _ctx
from tests.support.policy_fixtures import commit_all, init_git_repo

from mergecraft.evidence.coverage import coverage_section_for_state
from mergecraft.mcp.git import git_tool
from mergecraft.mcp.read_diff import read_diff_tool
from mergecraft.mcp.server import build_reviewer_tools, build_verifier_tools
from mergecraft.mcp.tool_call import record_trajectory
from mergecraft.mcp.tool_state import primary_repo_state

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.mcp.context import ToolContext
    from mergecraft.mcp.shared import ToolResult, ToolSpec

_CHANGED = 289


def _review(tmp_path: Path, *, changed: tuple[int, ...] = (_CHANGED,)) -> ToolContext:
    """A checkout whose head changes lines of a 400-line file, with its diff on disk."""
    repo = init_git_repo(tmp_path / "repo")
    lines = [f"line {number}" for number in range(1, 401)]
    (repo / "action.yml").write_text("\n".join(lines) + "\n")
    (repo / "gone.py").write_text("first = 1\nsecond = 2\n")
    commit_all(repo, "base")
    for number in changed:
        lines[number - 1] = f"changed {number}"
    (repo / "action.yml").write_text("\n".join(lines) + "\n")
    commit_all(repo, "head")
    return _bind(tmp_path, repo)


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, capture_output=True, check=True)
    return done.stdout.decode("utf-8")


def _bind(tmp_path: Path, repo: Path) -> ToolContext:
    ctx = _ctx(repo)
    ctx.tmpdir = str(tmp_path)
    diff = _git(repo, "diff", "HEAD~1", "HEAD")
    path = tmp_path / "pr-1.diff"
    path.write_bytes(diff.encode("utf-8"))
    state = primary_repo_state(ctx.tool_state)
    state.diff_path = str(path)
    state.checkout_sha = _git(repo, "rev-parse", "HEAD").strip()
    ctx.tool_state.coverage.authoritative_diff = diff
    return ctx


async def _execute(spec: ToolSpec, arguments: dict[str, Any]) -> ToolResult:
    return await spec.execute(arguments)


def _call(ctx: ToolContext, name: str, arguments: dict[str, Any]) -> ToolResult:
    """Run a tool and record it as the server does."""
    spec = {"git": git_tool, "read_diff": read_diff_tool}[name](ctx)
    result = asyncio.run(_execute(spec, arguments))
    record_trajectory(ctx, name, arguments, ok=not result.is_error, result=result)
    return result


def _json(result: ToolResult) -> dict[str, Any]:
    assert not result.is_error, result.content
    return json.loads(result.content[0]["text"])


def _show(ctx: ToolContext, rev: str = "HEAD", **span: int) -> dict[str, Any]:
    return _json(_call(ctx, "git", {"command": "show", "args": [f"{rev}:action.yml"], **span}))


def _unread(ctx: ToolContext) -> list[tuple[str, int, int]]:
    section = coverage_section_for_state(ctx.tool_state)
    assert section is not None
    return [(row.path, row.start_line, row.end_line) for row in section.uncovered]


def test_a_changed_line_past_the_preview_can_be_read_with_git_show(tmp_path: Path) -> None:
    ctx = _review(tmp_path)
    first = _show(ctx)
    assert "offset=121" in first["output"], "the cut must say how to read on"
    assert _unread(ctx) == [("action.yml", _CHANGED, _CHANGED)]

    shown = _show(ctx, offset=280, limit=20)

    assert shown["output"].split("\n")[9] == f"changed {_CHANGED}"
    assert shown["shownLines"] == [280, 299]
    assert shown["totalLines"] == 400
    assert _unread(ctx) == []


def test_a_range_beside_the_change_earns_nothing(tmp_path: Path) -> None:
    ctx = _review(tmp_path)

    _show(ctx, offset=_CHANGED + 1, limit=50)
    _show(ctx, offset=_CHANGED - 50, limit=50)

    assert _unread(ctx) == [("action.yml", _CHANGED, _CHANGED)]


def test_a_range_of_an_older_version_earns_nothing(tmp_path: Path) -> None:
    ctx = _review(tmp_path)

    shown = _show(ctx, "HEAD~1", offset=280, limit=20)

    assert f"line {_CHANGED}" in shown["output"]
    assert _unread(ctx) == [("action.yml", _CHANGED, _CHANGED)]


def test_a_committed_range_earns_nothing_while_the_change_is_uncommitted(tmp_path: Path) -> None:
    """A local review records no commit, and its diff holds the working tree's edits."""
    ctx = _review(tmp_path)
    state = primary_repo_state(ctx.tool_state)
    state.checkout_sha = None
    _git(tmp_path / "repo", "reset", "--soft", "HEAD~1")

    shown = _show(ctx, offset=280, limit=20)

    assert f"line {_CHANGED}" in shown["output"], "the commit holds the old line"
    assert _unread(ctx) == [("action.yml", _CHANGED, _CHANGED)]
    _call(ctx, "read_diff", {})
    assert _unread(ctx) == []


def test_a_range_is_cut_at_a_whole_line_and_says_where_to_go_on(tmp_path: Path) -> None:
    repo = init_git_repo(tmp_path / "repo")
    (repo / "action.yml").write_text("start\n")
    commit_all(repo, "base")
    # A form feed and a carriage return are content: only "\n" ends a line.
    wide = [f"{number}\f\r{'x' * 990}" for number in range(1, 101)]
    (repo / "action.yml").write_bytes(("\n".join(wide) + "\n").encode())
    commit_all(repo, "head")
    ctx = _bind(tmp_path, repo)

    shown = _show(ctx, offset=1, limit=100)

    last = shown["shownLines"][1]
    assert 1 < last < 100
    assert shown["output"].split("\n") == wide[:last]
    assert shown["nextOffset"] == last + 1
    assert _unread(ctx) == [("action.yml", last + 1, 100)]


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"command": "log", "args": ["-1"], "offset": 1}, "only with `show <rev>:<path>`"),
        ({"command": "show", "args": ["HEAD"], "limit": 5}, "only with `show <rev>:<path>`"),
        ({"command": "show", "args": ["HEAD:action.yml"], "offset": 0}, "at least 1"),
        ({"command": "show", "args": ["HEAD:action.yml"], "offset": 401}, "has 400 lines"),
    ],
)
def test_a_range_that_names_no_lines_is_refused(
    tmp_path: Path, arguments: dict[str, Any], message: str
) -> None:
    ctx = _review(tmp_path)

    result = _call(ctx, "git", arguments)

    assert result.is_error
    assert message in result.content[0]["text"]


def test_the_diff_can_be_read_without_a_file_read_tool(tmp_path: Path) -> None:
    ctx = _review(tmp_path)

    shown = _json(_call(ctx, "read_diff", {}))

    assert f"+changed {_CHANGED}" in shown["output"].split("\n")
    assert _unread(ctx) == []


def test_part_of_the_diff_credits_only_that_part(tmp_path: Path) -> None:
    ctx = _review(tmp_path, changed=(20, _CHANGED))
    diff = ctx.tool_state.coverage.authoritative_diff
    assert diff is not None
    at = diff.split("\n").index(f"+changed {_CHANGED}") + 1

    _call(ctx, "read_diff", {"offset": at, "limit": 1})

    assert _unread(ctx) == [("action.yml", 20, 20)]


def test_a_deleted_file_is_read_through_the_diff(tmp_path: Path) -> None:
    _review(tmp_path)
    repo = tmp_path / "repo"
    (repo / "gone.py").unlink()
    commit_all(repo, "drop it")
    ctx = _bind(tmp_path, repo)
    assert [path for path, _, _ in _unread(ctx)] == ["gone.py"]

    _call(ctx, "read_diff", {})

    assert _unread(ctx) == []


def test_the_diff_since_the_last_review_is_read_on_request(tmp_path: Path) -> None:
    ctx = _review(tmp_path)
    refused = _call(ctx, "read_diff", {"incremental": True})
    assert refused.is_error
    assert "no incremental diff" in refused.content[0]["text"]
    path = tmp_path / "pr-1-incremental.diff"
    path.write_text("diff --git a/x.py b/x.py\n")
    primary_repo_state(ctx.tool_state).incremental_diff_path = str(path)

    shown = _json(_call(ctx, "read_diff", {"incremental": True}))

    assert shown["output"] == "diff --git a/x.py b/x.py"
    assert _unread(ctx) == [("action.yml", _CHANGED, _CHANGED)]


def test_reading_the_diff_before_the_checkout_says_what_to_call(tmp_path: Path) -> None:
    result = asyncio.run(_execute(read_diff_tool(_ctx(tmp_path)), {}))

    assert result.is_error
    assert "checkout_pr" in result.content[0]["text"]


def test_an_unrecorded_span_of_the_diff_never_counts_as_all_of_it(tmp_path: Path) -> None:
    ctx = _review(tmp_path)

    record_trajectory(ctx, "read_diff", {}, ok=True, result=None)

    assert _unread(ctx) == [("action.yml", _CHANGED, _CHANGED)]


def test_the_reviewer_and_the_verifier_are_offered_the_diff_reader(tmp_path: Path) -> None:
    ctx = _review(tmp_path)

    for tools in (build_reviewer_tools(ctx), build_verifier_tools(ctx)):
        assert "read_diff" in {spec.name for spec in tools}
