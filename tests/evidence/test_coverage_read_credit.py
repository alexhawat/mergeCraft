"""The changed-line gate credits only lines an observed read returned.

Delivery is not comprehension: the reviewer is handed the diff, but the gate must
know which changed lines a read actually printed. Reading an unrelated file, or
a command whose printed lines cannot be told (``tail``, ``grep``, pipelines),
must cover nothing; a whole-file read and an explicit span still do.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from mergecraft.evidence.coverage import coverage_section_for_state
from mergecraft.evidence.packet import CoverageSection
from mergecraft.evidence.trajectory import ToolCallRecord
from mergecraft.mcp.tool_state import ToolState, init_tool_state, primary_repo_state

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

_POST_IMAGE = "context one\nnew two\nnew three\ncontext four\n"
_ADDED_START = 2
_ADDED_END = 3

# One deletion-only hunk (no added line) and one added hunk. A deletion's removed
# lines are visible only in the diff, so only a diff read can cover it.
DELETION_DIFF = (
    "diff --git a/src/dead.py b/src/dead.py\n"
    "--- a/src/dead.py\n"
    "+++ b/src/dead.py\n"
    "@@ -1,2 +0,0 @@\n"
    "-gone one\n"
    "-gone two\n"
    "diff --git a/src/live.py b/src/live.py\n"
    "--- a/src/live.py\n"
    "+++ b/src/live.py\n"
    "@@ -1 +1,2 @@\n"
    " keep\n"
    "+added\n"
)


def _call(
    sequence: int,
    *,
    command: str | None = None,
    paths: list[str] | None = None,
    tool: str | None = None,
    diff_read_path: str | None = None,
    diff_read: tuple[int, int] | None = None,
) -> ToolCallRecord:
    return ToolCallRecord(
        sequence=sequence,
        tool=tool or ("shell" if command is not None else "read_file"),
        signature=f"s{sequence}",
        intent="read",
        ok=True,
        command=command,
        paths=list(paths or []),
        diff_read_path=diff_read_path,
        diff_read=diff_read,
    )


def _diff_file(tmp_path: Path, diff_text: str) -> Path:
    diff_path = tmp_path / "pr-1.diff"
    diff_path.write_text(diff_text, encoding="utf-8")
    return diff_path


def _record_reviewed_commit(state: ToolState, repo: Path) -> None:
    """Commit *repo* and record its head as the reviewed commit, as a checkout does."""
    identity = ("-c", "user.name=T", "-c", "user.email=t@example.invalid")
    (repo / "src").mkdir()
    (repo / "src/auth.py").write_text(_POST_IMAGE)
    for args in (("init", "-q"), ("add", "src/auth.py"), ("commit", "-q", "-m", "head")):
        subprocess.run(["git", *identity, *args], cwd=repo, check=True, capture_output=True)
    done = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    )
    primary_repo_state(state).checkout_sha = done.stdout.strip()


def _section(
    tmp_path: Path, calls: list[ToolCallRecord], *, diff_text: str = DIFF
) -> CoverageSection:
    diff_path = _diff_file(tmp_path, diff_text)
    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    primary = primary_repo_state(state)
    primary.diff_path = str(diff_path)
    state.coverage.authoritative_diff = diff_text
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


def test_a_numbered_whole_file_read_is_recorded_and_covers(tmp_path: Path) -> None:
    """``nl`` is a whole-file reader end to end: intent, path and span all agree."""
    from mergecraft.evidence.trajectory import record_tool_call

    diff_path = tmp_path / "pr-1.diff"
    diff_path.write_text(DIFF, encoding="utf-8")
    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    primary_repo_state(state).diff_path = str(diff_path)
    state.coverage.authoritative_diff = DIFF
    record_tool_call(state, tool="shell", arguments={"command": "nl -ba src/auth.py"}, ok=True)

    [call] = state.tool_calls
    assert call.intent == "read"
    assert call.paths == ["src/auth.py"]
    section = coverage_section_for_state(state)
    assert section is not None
    assert section.complete is True


def test_a_git_show_of_the_file_covers_it(tmp_path: Path) -> None:
    """``git show HEAD:<path>`` prints the whole file, the reviewer's real read tool."""
    from mergecraft.evidence.trajectory import record_tool_call

    diff_path = tmp_path / "pr-1.diff"
    diff_path.write_text(DIFF, encoding="utf-8")
    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    primary_repo_state(state).diff_path = str(diff_path)
    _record_reviewed_commit(state, tmp_path)
    state.coverage.authoritative_diff = DIFF
    record_tool_call(
        state,
        tool="git",
        arguments={"command": "show", "args": ["HEAD:src/auth.py"]},
        ok=True,
        output=_POST_IMAGE,
    )

    section = coverage_section_for_state(state)
    assert section is not None
    assert section.complete is True


@pytest.mark.parametrize(
    "arguments",
    [
        {"command": "cat-file", "args": ["-e", "HEAD:src/auth.py"]},
        {"command": "cat-file", "args": ["-t", "HEAD:src/auth.py"]},
    ],
    ids=["cat-file-exists", "cat-file-type"],
)
def test_a_git_cat_file_probe_does_not_cover_the_file(
    tmp_path: Path, arguments: dict[str, str]
) -> None:
    """``cat-file -e``/``-t`` report a type or existence, never the file's lines."""
    from mergecraft.evidence.trajectory import record_tool_call

    diff_path = tmp_path / "pr-1.diff"
    diff_path.write_text(DIFF, encoding="utf-8")
    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    primary_repo_state(state).diff_path = str(diff_path)
    _record_reviewed_commit(state, tmp_path)
    state.coverage.authoritative_diff = DIFF
    record_tool_call(state, tool="git", arguments=arguments, ok=True)

    section = coverage_section_for_state(state)
    assert section is not None
    assert section.complete is False


@pytest.mark.parametrize(
    "command", ["git show", "git -C . show"], ids=["git-prefix", "git-prefix-with-C"]
)
def test_a_git_show_spelling_tolerated_by_the_tool_covers(tmp_path: Path, command: str) -> None:
    from mergecraft.evidence.trajectory import record_tool_call

    diff_path = tmp_path / "pr-1.diff"
    diff_path.write_text(DIFF, encoding="utf-8")
    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    primary_repo_state(state).diff_path = str(diff_path)
    _record_reviewed_commit(state, tmp_path)
    state.coverage.authoritative_diff = DIFF
    record_tool_call(
        state,
        tool="git",
        arguments={"command": command, "args": ["HEAD:src/auth.py"]},
        ok=True,
        output=_POST_IMAGE,
    )

    section = coverage_section_for_state(state)
    assert section is not None
    assert section.complete is True


def test_a_git_diff_of_the_file_does_not_cover_it(tmp_path: Path) -> None:
    """``git diff`` prints a subset, so it never credits the whole file."""
    from mergecraft.evidence.trajectory import record_tool_call

    diff_path = tmp_path / "pr-1.diff"
    diff_path.write_text(DIFF, encoding="utf-8")
    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    primary_repo_state(state).diff_path = str(diff_path)
    state.coverage.authoritative_diff = DIFF
    record_tool_call(
        state,
        tool="git",
        arguments={"command": "diff", "args": ["HEAD~1", "--", "src/auth.py"]},
        ok=True,
    )

    section = coverage_section_for_state(state)
    assert section is not None
    assert section.complete is False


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
        [_call(1, diff_read_path=str(diff_path), diff_read=(1, 8))],
    )

    assert section.complete is True
    assert section.uncovered == []


def test_no_reads_at_all_is_incomplete(tmp_path: Path) -> None:
    section = _section(tmp_path, [])

    assert section.complete is False
    _only_uncovered_auth_hunk(section)


def test_a_deletion_hunk_is_covered_when_the_diffs_section_is_read(tmp_path: Path) -> None:
    """Removed lines are visible only in the diff, so reading the diff is the evidence."""
    diff_path = _diff_file(tmp_path, DELETION_DIFF)
    section = _section(
        tmp_path,
        [_call(1, command=f"cat {diff_path}", paths=[str(diff_path)])],
        diff_text=DELETION_DIFF,
    )

    assert section.complete is True
    assert section.uncovered == []


def test_a_deletion_hunk_is_not_covered_by_reading_its_source_file(tmp_path: Path) -> None:
    """The current file shows no removed line, so a source read is not evidence."""
    section = _section(
        tmp_path,
        [_call(1, command="cat src/dead.py", paths=["src/dead.py"])],
        diff_text=DELETION_DIFF,
    )

    assert section.complete is False
    assert ("src/dead.py", "not_observed") in [(row.path, row.cause) for row in section.uncovered]


def test_a_deletion_hunk_is_not_covered_by_reading_something_else(tmp_path: Path) -> None:
    """A deletion has no added line, but delivery plus an unrelated read is not evidence."""
    section = _section(
        tmp_path,
        [_call(1, command="cat src/live.py", paths=["src/live.py"])],
        diff_text=DELETION_DIFF,
    )

    assert section.complete is False
    assert [(row.path, row.cause) for row in section.uncovered] == [("src/dead.py", "not_observed")]


def test_an_uncovered_deletion_hunk_is_nudged(tmp_path: Path) -> None:
    """The nudge and the gate must agree, or a refused run cannot be cleared."""
    from mergecraft.evidence.diff_coverage import compute_diff_coverage, coverage_nudge

    diff_path = _diff_file(tmp_path, DELETION_DIFF)
    breakdown = compute_diff_coverage(
        DELETION_DIFF,
        [_call(1, tool="shell", command="cat src/dead.py", paths=["src/dead.py"])],
        diff_path=str(diff_path),
    )

    assert breakdown.observed is True
    nudge = coverage_nudge(breakdown, diff_path=str(diff_path))
    assert nudge is not None
    assert "src/dead.py" in nudge
