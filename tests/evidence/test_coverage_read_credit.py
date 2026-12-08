"""The changed-line gate credits only lines an observed read returned.

Delivery is not comprehension: the reviewer is handed the diff, but the gate must
know which changed lines a read actually printed. Reading an unrelated file, or
a command whose printed lines cannot be told (``tail``, ``grep``, pipelines),
must cover nothing; a whole-file read and an explicit span still do.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mergecraft.evidence.coverage import coverage_section_for_state
from mergecraft.evidence.packet import CoverageSection
from mergecraft.evidence.trajectory import ToolCallRecord
from mergecraft.mcp.tool_state import init_tool_state, primary_repo_state

READ_CREDIT_REASON = "green after W3"

# One file, one hunk; the added lines are new-side 2 and 3.
DIFF = (
    "diff --git a/src/auth.py b/src/auth.py\n"
    "--- a/src/auth.py\n"
    "+++ b/src/auth.py\n"
    "@@ -1,3 +1,4 @@\n"
    " context one\n"
    "-old two\n"
    "+new two\n"
    "+new three\n"
    " context four\n"
)

_ADDED_START = 2
_ADDED_END = 3


def _call(
    sequence: int,
    *,
    command: str | None = None,
    paths: list[str] | None = None,
    diff_read_path: str | None = None,
    diff_read: tuple[int, int] | None = None,
) -> ToolCallRecord:
    return ToolCallRecord(
        sequence=sequence,
        tool="shell" if command is not None else "read_file",
        signature=f"s{sequence}",
        intent="read",
        ok=True,
        command=command,
        paths=list(paths or []),
        diff_read_path=diff_read_path,
        diff_read=diff_read,
    )


def _section(tmp_path: Path, calls: list[ToolCallRecord]) -> CoverageSection:
    diff_path = tmp_path / "pr-1.diff"
    diff_path.write_text(DIFF, encoding="utf-8")
    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    primary = primary_repo_state(state)
    primary.diff_path = str(diff_path)
    state.coverage.authoritative_diff = DIFF
    state.tool_calls = list(calls)
    section = coverage_section_for_state(state)
    assert section is not None
    return section


def _only_uncovered_auth_hunk(section: CoverageSection) -> None:
    uncovered = section.uncovered
    assert [(row.path, row.cause) for row in uncovered] == [("src/auth.py", "not_observed")], (
        uncovered
    )
    row = uncovered[0]
    assert row.start_line <= _ADDED_START
    assert row.end_line >= _ADDED_END


@pytest.mark.xfail(reason=READ_CREDIT_REASON, strict=True)
@pytest.mark.parametrize(
    ("command", "paths"),
    [
        ("cat README.md", ["README.md"]),
        ("sed -n 4p src/auth.py", ["src/auth.py"]),
        ("tail -n 1 src/auth.py", ["src/auth.py"]),
        ("grep -n x src/auth.py", ["src/auth.py"]),
        ("rg x src/auth.py", ["src/auth.py"]),
        ("awk 'NR==2' src/auth.py", ["src/auth.py"]),
        ("nl -ba src/auth.py | tail -n 1", ["src/auth.py"]),
    ],
    ids=[
        "unrelated-file",
        "sed-line-outside-the-hunk",
        "tail",
        "grep",
        "rg",
        "awk",
        "pipeline",
    ],
)
def test_unrelated_or_partial_read_does_not_cover(
    tmp_path: Path, command: str, paths: list[str]
) -> None:
    section = _section(tmp_path, [_call(1, command=command, paths=paths)])

    assert section.complete is False
    _only_uncovered_auth_hunk(section)


@pytest.mark.xfail(reason=READ_CREDIT_REASON, strict=True)
@pytest.mark.parametrize("command", ["tail -n 3", "grep +"], ids=["tail", "grep"])
def test_diff_file_partial_read_does_not_cover(tmp_path: Path, command: str) -> None:
    diff_path = tmp_path / "pr-1.diff"
    diff_path.write_text(DIFF, encoding="utf-8")

    section = _section(
        tmp_path,
        [_call(1, command=f"{command} {diff_path}", paths=[str(diff_path)])],
    )

    assert section.complete is False
    _only_uncovered_auth_hunk(section)


@pytest.mark.parametrize(
    ("command", "paths"),
    [
        ("cat src/auth.py", ["src/auth.py"]),
        ("sed -n 1,4p src/auth.py", ["src/auth.py"]),
        ("head -n 3 src/auth.py", ["src/auth.py"]),
    ],
    ids=["whole-source-file", "span-over-the-hunk", "head-over-the-hunk"],
)
def test_a_read_of_the_hunk_still_covers(tmp_path: Path, command: str, paths: list[str]) -> None:
    section = _section(tmp_path, [_call(1, command=command, paths=paths)])

    assert section.complete is True
    assert section.uncovered == []


def test_a_whole_diff_read_still_covers(tmp_path: Path) -> None:
    diff_path = tmp_path / "pr-1.diff"
    diff_path.write_text(DIFF, encoding="utf-8")

    section = _section(tmp_path, [_call(1, command=f"cat {diff_path}", paths=[str(diff_path)])])

    assert section.complete is True
    assert section.uncovered == []


def test_a_native_diff_read_span_still_covers(tmp_path: Path) -> None:
    diff_path = tmp_path / "pr-1.diff"
    diff_path.write_text(DIFF, encoding="utf-8")

    section = _section(
        tmp_path,
        [_call(1, diff_read_path=str(diff_path), diff_read=(1, 7))],
    )

    assert section.complete is True
    assert section.uncovered == []


def test_no_reads_at_all_is_incomplete(tmp_path: Path) -> None:
    section = _section(tmp_path, [])

    assert section.complete is False
    _only_uncovered_auth_hunk(section)
