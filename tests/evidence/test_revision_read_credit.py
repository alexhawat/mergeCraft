"""A ``git show REV:path`` covers added lines only when ``REV`` is the reviewed head.

The reads run the real ``git`` tool through the RPC door against a real repository
whose base, parent commit and tag hold an older version of the changed file.
"""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING, Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from mergecraft.evidence.coverage import coverage_section_for_state, state_fresh_approval_gap
from mergecraft.evidence.diff_coverage import compute_diff_coverage
from mergecraft.evidence.trajectory import build_trajectory_record, record_tool_call
from mergecraft.mcp.rpc import dispatch_mcp_rpc
from mergecraft.mcp.tool_state import init_tool_state, primary_repo_state
from tests.support.tool_context import inner_mutation_guard_probe, make_tool_context

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.mcp.context import ToolContext

_PREVIEW = 120


def _git(repo: Path, *args: str) -> str:
    identity = ("-c", "user.name=T", "-c", "user.email=t@example.invalid")
    done = subprocess.run(
        ["git", *identity, *args], cwd=repo, check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def _body(lines: int) -> str:
    return "".join(f"line {number:04}\n" for number in range(1, lines + 1))


def _ctx(tmp_path: Path, *, lines: int = 100) -> ToolContext:
    """A checkout whose head rewrites ``big.py`` and whose base holds one old line."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "big.py").write_text("old\n", encoding="utf-8")
    (repo / "other.py").write_text("other\n" * lines, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "base")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "tag", "old-tag")
    (repo / "big.py").write_text(_body(lines), encoding="utf-8")
    _git(repo, "commit", "-qam", "head")
    _git(repo, "tag", "-a", "head-tag", "-m", "head")
    diff = (
        "diff --git a/big.py b/big.py\n--- a/big.py\n+++ b/big.py\n"
        f"@@ -1 +1,{lines} @@\n-old\n" + "".join(f"+{line}\n" for line in _body(lines).splitlines())
    )
    diff_path = tmp_path / "pr-1.diff"
    diff_path.write_text(diff, encoding="utf-8")
    state = init_tool_state(owner="acme", name="demo", dir=str(repo))
    primary = primary_repo_state(state)
    primary.diff_path = str(diff_path)
    primary.checkout_sha = _git(repo, "rev-parse", "HEAD")
    state.coverage.authoritative_diff = diff
    return make_tool_context(repo, trust_tier="trusted", tool_state=state)


def _repo(ctx: ToolContext) -> Path:
    from pathlib import Path

    return Path(primary_repo_state(ctx.tool_state).dir)


async def _call(ctx: ToolContext, name: str, arguments: dict[str, Any]) -> bool:
    """Run one tool through the RPC door and return whether it succeeded."""
    from mergecraft.mcp.git import git_tool
    from mergecraft.mcp.shell import shell_tool

    spec = shell_tool(ctx) if name == "shell" else git_tool(ctx)
    with inner_mutation_guard_probe():
        response = await dispatch_mcp_rpc(
            1,
            "tools/call",
            {"name": spec.name, "arguments": arguments},
            tools=[spec],
            by_name={spec.name: spec},
            tool_ctx=ctx,
            validators={},
        )
    return response["result"].get("isError") is not True


async def _show(ctx: ToolContext, *args: str, command: str = "show") -> bool:
    return await _call(ctx, "git", {"command": command, "args": list(args)})


def _unread(ctx: ToolContext) -> list[tuple[int, int]]:
    section = coverage_section_for_state(ctx.tool_state)
    assert section is not None
    return [(row.start_line, row.end_line) for row in section.uncovered]


@pytest.mark.parametrize("revision", ["origin/main", "HEAD^", "HEAD~1", "old-tag"])
@pytest.mark.parametrize("bound", [True, False], ids=["checkout", "no-recorded-head"])
async def test_a_read_of_another_revision_covers_no_added_line(
    tmp_path: Path, revision: str, bound: bool
) -> None:
    ctx = _ctx(tmp_path)
    if not bound:
        primary_repo_state(ctx.tool_state).checkout_sha = None

    assert await _show(ctx, f"{revision}:big.py")

    assert _unread(ctx) == [(1, 100)]
    assert state_fresh_approval_gap(ctx.tool_state) is not None
    # It stays a read of that file.
    assert build_trajectory_record(ctx.tool_state).files_read == ["big.py"]


@pytest.mark.parametrize("revision", ["nowhere", "HEAD^{tree}"])
def test_a_revision_that_names_no_commit_covers_nothing(tmp_path: Path, revision: str) -> None:
    ctx = _ctx(tmp_path)

    record_tool_call(
        ctx.tool_state,
        tool="git",
        arguments={"command": "show", "args": [f"{revision}:big.py"]},
        ok=True,
    )

    assert _unread(ctx) == [(1, 100)]


@pytest.mark.parametrize("revision", ["HEAD", "sha", "short", "head-tag", "HEAD~0"])
async def test_a_read_of_the_reviewed_head_covers_the_lines_it_returned(
    tmp_path: Path, revision: str
) -> None:
    ctx = _ctx(tmp_path, lines=300)
    sha = _git(_repo(ctx), "rev-parse", "HEAD")
    revision = {"sha": sha, "short": sha[:12]}.get(revision, revision)

    assert await _show(ctx, f"{revision}:big.py")

    assert _unread(ctx) == [(_PREVIEW + 1, 300)]


@pytest.mark.parametrize("revision", ["HEAD", "HEAD~0", "old-tag"])
async def test_no_commit_covers_an_uncommitted_change(tmp_path: Path, revision: str) -> None:
    """A local review of a dirty worktree records no commit, and ``HEAD`` is its base."""
    ctx = _ctx(tmp_path)
    primary_repo_state(ctx.tool_state).checkout_sha = None
    _git(_repo(ctx), "reset", "-q", "--soft", "old-tag")
    assert _git(_repo(ctx), "show", "HEAD:big.py") == "old"

    assert await _show(ctx, f"{revision}:big.py")

    assert _unread(ctx) == [(1, 100)]
    assert state_fresh_approval_gap(ctx.tool_state) is not None


async def test_a_clean_worktree_without_a_recorded_commit_earns_nothing(tmp_path: Path) -> None:
    """Without a recorded commit nothing says which version the diff shows."""
    ctx = _ctx(tmp_path)
    primary_repo_state(ctx.tool_state).checkout_sha = None

    assert await _show(ctx, "HEAD:big.py")

    assert _unread(ctx) == [(1, 100)]


async def test_a_whole_file_at_the_head_completes_the_coverage(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)

    assert await _show(ctx, "HEAD:big.py")

    assert state_fresh_approval_gap(ctx.tool_state) is None


async def test_head_is_judged_by_the_reviewed_commit(tmp_path: Path) -> None:
    """The checkout moved away from the reviewed commit, so ``HEAD`` is another file."""
    ctx = _ctx(tmp_path)
    _git(_repo(ctx), "checkout", "-q", "--detach", "old-tag")

    assert await _show(ctx, "HEAD:big.py")
    assert _unread(ctx) == [(1, 100)]

    assert await _show(ctx, "head-tag:big.py")
    assert _unread(ctx) == []


async def test_a_nested_repository_has_its_own_head(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    nested = _repo(ctx) / "nested"
    nested.mkdir()
    _git(nested, "init", "-q")
    (nested / "big.py").write_text("nested\n", encoding="utf-8")
    _git(nested, "add", ".")
    _git(nested, "commit", "-qm", "nested")

    record_tool_call(
        ctx.tool_state,
        tool="git",
        arguments={"command": "git -C nested show", "args": ["HEAD:big.py"]},
        ok=True,
    )

    assert _unread(ctx) == [(1, 100)]


@pytest.mark.parametrize(
    "objects",
    [("HEAD:big.py", "origin/main:big.py"), ("origin/main:big.py", "HEAD:big.py")],
)
async def test_a_read_that_mixes_revisions_covers_nothing(
    tmp_path: Path, objects: tuple[str, str]
) -> None:
    ctx = _ctx(tmp_path)

    assert await _show(ctx, *objects)

    assert _unread(ctx) == [(1, 100)]


async def test_a_cut_read_of_several_objects_covers_nothing(tmp_path: Path) -> None:
    """The first lines are the commit's own text, not lines of the file."""
    ctx = _ctx(tmp_path, lines=300)

    assert await _show(ctx, "HEAD", "HEAD:big.py")

    assert _unread(ctx) == [(1, 300)]


async def test_a_read_that_returned_an_error_covers_nothing(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)

    assert not await _show(ctx, "HEAD:big.py", "HEAD:missing.py")

    assert _unread(ctx) == [(1, 100)]


async def test_a_read_of_another_file_says_nothing_about_this_one(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)

    assert await _show(ctx, "HEAD:other.py")

    assert _unread(ctx) == [(1, 100)]


@settings(
    max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(
    hunks=st.lists(st.integers(min_value=1, max_value=40), min_size=1, max_size=6),
    reads=st.lists(
        st.sampled_from(["origin/main", "HEAD^", "old-tag", "nowhere", "HEAD~1^{commit}"]),
        min_size=1,
        max_size=5,
    ),
)
def test_no_sequence_of_base_reads_covers_a_change(
    tmp_path_factory: pytest.TempPathFactory, hunks: list[int], reads: list[str]
) -> None:
    ctx = _ctx(tmp_path_factory.mktemp("base-reads"))
    diff = "diff --git a/big.py b/big.py\n--- a/big.py\n+++ b/big.py\n"
    start = 1
    for count in hunks:
        diff += f"@@ -{start},0 +{start},{count} @@\n" + "+added\n" * count
        start += count + 50
    for revision in reads:
        record_tool_call(
            ctx.tool_state,
            tool="git",
            arguments={"command": "show", "args": [f"{revision}:big.py"]},
            ok=True,
        )

    breakdown = compute_diff_coverage(diff, ctx.tool_state.tool_calls)

    assert breakdown.total_lines == sum(hunks)
    assert breakdown.covered_lines == 0
