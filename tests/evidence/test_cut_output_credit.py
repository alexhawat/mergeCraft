"""A read whose output was cut is credited with the lines it returned, not the file.

The MCP cases run the real ``shell`` and ``git`` tools through the RPC door; the
driver cases feed each harness's own event shape to its recorder.
"""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING, Any

import pytest

from mergecraft.evidence.coverage import coverage_section_for_state, state_fresh_approval_gap
from mergecraft.evidence.trajectory import record_driver_exec
from mergecraft.mcp.rpc import dispatch_mcp_rpc
from mergecraft.mcp.tool_state import init_tool_state, primary_repo_state
from tests.support.tool_context import inner_mutation_guard_probe, make_tool_context

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.mcp.context import ToolContext

_LINES = 2000
# "line NNNN" is 9 characters, and the shell tool returns the last 5,000.
_SHOWN = 500


def _head(repo: Path) -> str:
    done = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def _ctx(tmp_path: Path) -> ToolContext:
    body = "".join(f"line {number:04}\n" for number in range(1, _LINES + 1))
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "big.py").write_text(body, encoding="utf-8")
    for args in (
        ["init", "-q"],
        ["add", "."],
        ["-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-qm", "x"],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    diff = (
        "diff --git a/big.py b/big.py\nnew file mode 100644\n--- /dev/null\n+++ b/big.py\n"
        f"@@ -0,0 +1,{_LINES} @@\n" + "".join(f"+{line}\n" for line in body.splitlines())
    )
    diff_path = tmp_path / "pr-1.diff"
    diff_path.write_text(diff, encoding="utf-8")
    state = init_tool_state(owner="acme", name="demo", dir=str(repo))
    primary_repo_state(state).diff_path = str(diff_path)
    primary_repo_state(state).checkout_sha = _head(repo)
    state.coverage.authoritative_diff = diff
    return make_tool_context(repo, trust_tier="trusted", tool_state=state)


def _commit_body(repo: Path, body: bytes) -> None:
    (repo / "big.py").write_bytes(body)
    subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-qam", "y"],
        cwd=repo,
        check=True,
        capture_output=True,
    )


async def _call(ctx: ToolContext, name: str, arguments: dict[str, Any]) -> str:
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
    assert response["result"].get("isError") is not True, response
    return str(response["result"]["content"][0]["text"])


async def _shell(ctx: ToolContext, command: str, **extra: Any) -> str:
    return await _call(ctx, "shell", {"command": command, "description": "read", **extra})


def _unread(ctx: ToolContext) -> list[tuple[int, int]]:
    section = coverage_section_for_state(ctx.tool_state)
    assert section is not None
    return [(row.start_line, row.end_line) for row in section.uncovered]


@pytest.mark.parametrize("target", ["diff", "source"])
async def test_a_cut_whole_file_read_covers_only_its_tail(tmp_path: Path, target: str) -> None:
    ctx = _ctx(tmp_path)
    path = primary_repo_state(ctx.tool_state).diff_path if target == "diff" else "big.py"

    output = await _shell(ctx, f"cat {path}")

    first_whole = int(output.split("line ", maxsplit=1)[1][:4])
    assert 1 < first_whole < _LINES
    assert _unread(ctx) == [(1, first_whole - 1)]
    assert state_fresh_approval_gap(ctx.tool_state) is not None


async def test_reading_the_rest_in_ranges_that_fit_completes_the_coverage(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)

    await _shell(ctx, "cat big.py")
    for start in range(1, _LINES - _SHOWN, 400):
        await _shell(ctx, f"sed -n '{start},{start + 399}p' big.py")

    assert _unread(ctx) == []
    assert state_fresh_approval_gap(ctx.tool_state) is None


async def test_a_cut_range_covers_the_end_of_that_range(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)

    await _shell(ctx, "sed -n '101,1100p' big.py")

    assert _unread(ctx) == [(1, 600), (1101, _LINES)]


@pytest.mark.parametrize("command", ["cat big.py big.py", "cat -s big.py"])
async def test_cut_output_that_does_not_map_to_one_file_earns_nothing(
    tmp_path: Path, command: str
) -> None:
    ctx = _ctx(tmp_path)

    await _shell(ctx, command)

    assert _unread(ctx) == [(1, _LINES)]


async def test_a_background_read_returns_nothing_and_earns_nothing(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)

    await _shell(ctx, "cat big.py", background=True)

    assert _unread(ctx) == [(1, _LINES)]


@pytest.mark.parametrize("command", ["cat big.py missing.py", "sed -n 1,2000p missing/big.py"])
async def test_a_failed_read_earns_nothing(tmp_path: Path, command: str) -> None:
    ctx = _ctx(tmp_path)

    await _shell(ctx, command)

    assert _unread(ctx) == [(1, _LINES)]


async def test_a_git_show_preview_covers_the_lines_it_shows(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)

    output = await _call(ctx, "git", {"command": "show", "args": ["HEAD:big.py"]})

    assert "line 0120" in output
    assert "line 0121" not in output
    assert _unread(ctx) == [(121, _LINES)]


@pytest.mark.parametrize(
    ("ending", "last_pair"), [("\r", 120), ("\r\n", 60)], ids=["lone-cr", "crlf"]
)
async def test_a_git_show_preview_counts_lines_as_git_does(
    tmp_path: Path, ending: str, last_pair: int
) -> None:
    """A lone CR stays inside one Git line. CRLF starts the tail on its own line."""
    ctx = _ctx(tmp_path)
    body = "".join(f"line {n:04}{ending}tail {n:04}\n" for n in range(1, _LINES + 1))
    _commit_body(tmp_path / "repo", body.encode())
    primary_repo_state(ctx.tool_state).checkout_sha = _head(tmp_path / "repo")

    output = await _call(ctx, "git", {"command": "show", "args": ["HEAD:big.py"]})

    assert "tail 0060" in output
    assert f"tail {last_pair:04}" in output
    assert f"line {last_pair + 1:04}" not in output
    preview = json.loads(output)
    assert preview["totalLines"] == body.count("\n")
    assert preview["shownLines"] == [1, 120]
    assert "offset=121" in output
    assert _unread(ctx) == [(121, _LINES)]


def _codex(state: Any, output: str) -> None:
    from mergecraft.agents.codex_stream import _record_command_execution

    item = {"command": "cat big.py", "exit_code": 0, "status": "completed"}
    _record_command_execution(state, item, output)


def _claude(state: Any, output: str) -> None:
    from mergecraft.agents.claude import _record_claude_exec_result

    _record_claude_exec_result(state, {"t1": "cat big.py"}, "t1", output, False)


def _opencode(state: Any, output: str, **metadata: Any) -> None:
    from mergecraft.agents.opencode_tool_parts import record_opencode_part

    part = {
        "tool": "bash",
        "state": {
            "status": "completed",
            "input": {"command": "cat big.py"},
            "output": output,
            "metadata": {"exit": 0, **metadata},
        },
    }
    record_opencode_part(state, part)


@pytest.mark.parametrize("harness", ["codex", "claude", "claude-middle", "opencode"])
def test_a_harness_that_cut_its_output_earns_nothing(tmp_path: Path, harness: str) -> None:
    ctx = _ctx(tmp_path)
    state = ctx.tool_state

    if harness == "codex":
        _codex(state, "x" * 40_001)
    elif harness == "claude":
        _claude(state, "<persisted-output>\nOutput too large (37.5KB). Full output saved to: /x\n")
    elif harness == "claude-middle":
        _claude(state, "line 0001\n\n... [1500 lines truncated] ...\n\nline 2000")
    else:
        _opencode(state, "line 0001", truncated=True)

    assert len(state.tool_calls) == 1
    assert _unread(ctx) == [(1, _LINES)]


def test_a_failed_harness_read_earns_nothing(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)

    record_driver_exec(
        ctx.tool_state, command="cat big.py", exit_code=1, output="cat: big.py: No such file"
    )

    assert _unread(ctx) == [(1, _LINES)]


def test_a_file_that_mentions_the_cut_marker_keeps_its_credit(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)

    repo = tmp_path / "repo"
    text = 'text = "... [1500 lines truncated] ..."\n'
    body = (repo / "big.py").read_text().replace("line 0001\n", text)
    _commit_body(repo, body.encode())
    primary_repo_state(ctx.tool_state).checkout_sha = _head(repo)
    diff = ctx.tool_state.coverage.authoritative_diff
    assert diff is not None
    ctx.tool_state.coverage.authoritative_diff = diff.replace("line 0001\n", text)
    _claude(ctx.tool_state, body)

    assert _unread(ctx) == []


@pytest.mark.parametrize(
    "record", [_codex, _claude, _opencode], ids=["codex", "claude", "opencode"]
)
def test_a_harness_that_returned_the_whole_file_keeps_its_credit(
    tmp_path: Path, record: Any
) -> None:
    ctx = _ctx(tmp_path)

    body = (tmp_path / "repo/big.py").read_text()
    assert len(body) == 20_000
    record(ctx.tool_state, body)

    assert _unread(ctx) == []


async def test_shell_read_preserves_indentation_and_trailing_spaces(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    repo = tmp_path / "repo"
    body = "first\n    second\n\tthird  \n" + "more\n" * (_LINES - 3)
    _commit_body(repo, body.encode())
    primary_repo_state(ctx.tool_state).checkout_sha = _head(repo)
    output = await _shell(ctx, "sed -n '2,3p' big.py")
    assert json.loads(output)["output"] == "    second\n\tthird  \n"
    assert _unread(ctx) == [(1, 1), (4, _LINES)]
