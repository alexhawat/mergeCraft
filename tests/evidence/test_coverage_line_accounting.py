"""Changed-line coverage counts the lines actually read.

A one-line read of a new file does not mark the whole hunk covered: a hunk is
covered only when every added line in it lies in an observed read range. A
partly read hunk is uncovered and its rows name the unread added-line spans.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from mergecraft.evidence.coverage import coverage_section_for_state
from mergecraft.evidence.trajectory import ToolCallRecord, record_tool_call
from mergecraft.mcp.tool_state import init_tool_state, primary_repo_state

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.evidence.packet import CoverageSection


def _big_new_file(lines: int = 2000) -> str:
    body = "".join(f"+line {number}\n" for number in range(1, lines + 1))
    return (
        "diff --git a/src/big.py b/src/big.py\n"
        "--- /dev/null\n"
        "+++ b/src/big.py\n"
        f"@@ -0,0 +1,{lines} @@\n"
        f"{body}"
    )


def _deletion_diff() -> str:
    return (
        "diff --git a/src/dead.py b/src/dead.py\n"
        "--- a/src/dead.py\n"
        "+++ b/src/dead.py\n"
        "@@ -1,2 +0,0 @@\n"
        "-gone one\n"
        "-gone two\n"
    )


def _section(
    tmp_path: Path,
    diff_text: str,
    *,
    commands: list[str],
) -> CoverageSection:
    diff_path = tmp_path / "pr-1.diff"
    diff_path.write_text(diff_text, encoding="utf-8")
    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    primary_repo_state(state).diff_path = str(diff_path)
    state.coverage.authoritative_diff = diff_text
    if commands:
        for command in commands:
            record_tool_call(state, tool="shell", arguments={"command": command}, ok=True)
    else:
        state.tool_calls = [
            ToolCallRecord(
                sequence=1,
                tool="shell",
                signature="s1",
                intent="read",
                ok=True,
            )
        ]
    section = coverage_section_for_state(state)
    assert section is not None
    return section


def test_one_line_read_of_a_new_2000_line_file_leaves_the_rest_uncovered(
    tmp_path: Path,
) -> None:
    section = _section(tmp_path, _big_new_file(), commands=["sed -n 1p src/big.py"])

    assert section.complete is False
    assert section.hunks_covered == 0
    assert section.hunks_total == 1
    rows = [row for row in section.uncovered if row.cause != "excluded_generated"]
    assert rows
    assert {(row.path, row.start_line, row.end_line) for row in rows} == {("src/big.py", 2, 2000)}


def test_every_added_line_read_in_two_halves_is_complete(tmp_path: Path) -> None:
    section = _section(
        tmp_path,
        _big_new_file(100),
        commands=["sed -n 1,50p src/big.py", "sed -n 51,100p src/big.py"],
    )

    assert section.complete is True
    assert section.hunks_covered == 1
    assert section.uncovered == []


def test_a_native_diff_read_elsewhere_does_not_credit_a_source_read_hunk(
    tmp_path: Path,
) -> None:
    diff_path = tmp_path / "pr-1.diff"
    diff = (
        "diff --git a/src/a.py b/src/a.py\n"
        "--- a/src/a.py\n"
        "+++ b/src/a.py\n"
        "@@ -0,0 +1,2 @@\n"
        "+one\n"
        "+two\n" + _big_new_file()
    )
    diff_path.write_text(diff, encoding="utf-8")
    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    primary_repo_state(state).diff_path = str(diff_path)
    state.coverage.authoritative_diff = diff
    record_tool_call(state, tool="shell", arguments={"command": "sed -n 1p src/big.py"}, ok=True)
    state.tool_calls.append(
        ToolCallRecord(
            sequence=2,
            tool="read_file",
            signature="native-diff",
            intent="read",
            ok=True,
            diff_read_path=str(diff_path),
            diff_read=(1, 6),
        )
    )

    section = coverage_section_for_state(state)

    assert section is not None
    assert section.complete is False
    assert (section.hunks_covered, section.hunks_total) == (1, 2)
    rows = [row for row in section.uncovered if row.cause != "excluded_generated"]
    assert {(row.path, row.start_line, row.end_line) for row in rows} == {("src/big.py", 2, 2000)}


def test_an_incremental_diff_native_read_uses_its_own_line_map(tmp_path: Path) -> None:
    full_diff = (
        "diff --git a/src/a.py b/src/a.py\n"
        "--- a/src/a.py\n"
        "+++ b/src/a.py\n"
        "@@ -0,0 +1,3 @@\n"
        "+one\n"
        "+two\n"
        "+three\n" + _big_new_file(2).replace("src/big.py", "src/b.py").replace("+line", "+b")
    )
    incremental_diff = (
        "diff --git a/src/b.py b/src/b.py\n"
        "--- /dev/null\n"
        "+++ b/src/b.py\n"
        "@@ -0,0 +1,2 @@\n"
        "+b1\n"
        "+b2\n"
    )
    diff_path = tmp_path / "pr-1.diff"
    incremental_path = tmp_path / "incremental.diff"
    diff_path.write_text(full_diff, encoding="utf-8")
    incremental_path.write_text(incremental_diff, encoding="utf-8")
    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    primary = primary_repo_state(state)
    primary.diff_path = str(diff_path)
    primary.incremental_diff_path = str(incremental_path)
    state.coverage.authoritative_diff = full_diff
    record_tool_call(state, tool="shell", arguments={"command": "sed -n 1p src/a.py"}, ok=True)
    state.tool_calls.append(
        ToolCallRecord(
            sequence=2,
            tool="read_file",
            signature="native-incremental",
            intent="read",
            ok=True,
            diff_read_path=str(incremental_path),
            diff_read=(5, 6),
        )
    )

    section = coverage_section_for_state(state)

    assert section is not None
    assert section.complete is False
    assert (section.hunks_covered, section.hunks_total) == (1, 2)
    rows = [row for row in section.uncovered if row.cause != "excluded_generated"]
    assert {(row.path, row.start_line, row.end_line) for row in rows} == {("src/a.py", 2, 3)}


def test_a_partial_native_diff_read_does_not_expand_a_source_read_hunk(tmp_path: Path) -> None:
    diff_path = tmp_path / "pr-1.diff"
    diff = _big_new_file()
    diff_path.write_text(diff, encoding="utf-8")
    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    primary_repo_state(state).diff_path = str(diff_path)
    state.coverage.authoritative_diff = diff
    record_tool_call(state, tool="shell", arguments={"command": "sed -n 1p src/big.py"}, ok=True)
    state.tool_calls.append(
        ToolCallRecord(
            sequence=2,
            tool="read_file",
            signature="native-partial",
            intent="read",
            ok=True,
            diff_read_path=str(diff_path),
            diff_read=(1, 5),
        )
    )

    section = coverage_section_for_state(state)

    assert section is not None
    assert section.complete is False
    assert (section.hunks_covered, section.hunks_total) == (0, 1)
    rows = [row for row in section.uncovered if row.cause != "excluded_generated"]
    assert {(row.path, row.start_line, row.end_line) for row in rows} == {("src/big.py", 2, 2000)}


def test_a_native_diff_read_showing_two_lines_of_a_large_hunk_leaves_the_rest_uncovered(
    tmp_path: Path,
) -> None:
    diff_path = tmp_path / "pr-1.diff"
    diff = (
        "diff --git a/src/a.py b/src/a.py\n"
        "--- a/src/a.py\n"
        "+++ b/src/a.py\n"
        "@@ -0,0 +1,2 @@\n"
        "+one\n"
        "+two\n" + _big_new_file()
    )
    diff_path.write_text(diff, encoding="utf-8")
    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    primary_repo_state(state).diff_path = str(diff_path)
    state.coverage.authoritative_diff = diff
    state.tool_calls.append(
        ToolCallRecord(
            sequence=1,
            tool="read_file",
            signature="native-diff-1-12",
            intent="read",
            ok=True,
            diff_read_path=str(diff_path),
            diff_read=(1, 12),
        )
    )

    section = coverage_section_for_state(state)

    assert section is not None
    assert section.complete is False
    assert (section.hunks_covered, section.hunks_total) == (1, 2)
    rows = [row for row in section.uncovered if row.cause != "excluded_generated"]
    assert {(row.path, row.start_line, row.end_line) for row in rows} == {("src/big.py", 3, 2000)}


def test_a_deletion_only_hunk_is_still_covered_by_its_diff_section(tmp_path: Path) -> None:
    diff_path = tmp_path / "pr-1.diff"
    diff = _deletion_diff()
    diff_path.write_text(diff, encoding="utf-8")
    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    primary_repo_state(state).diff_path = str(diff_path)
    state.coverage.authoritative_diff = diff
    record_tool_call(state, tool="shell", arguments={"command": f"cat {diff_path}"}, ok=True)

    section = coverage_section_for_state(state)

    assert section is not None
    assert section.complete is True
    assert section.uncovered == []
