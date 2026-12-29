"""Which spellings of a read command cover the lines of the file they name."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from mergecraft.evidence.coverage import coverage_section_for_state
from mergecraft.evidence.trajectory import record_tool_call
from mergecraft.mcp.tool_state import init_tool_state, primary_repo_state

if TYPE_CHECKING:
    from pathlib import Path

_LINES = 100
# The diff has five lines before the first added one.
_HEADER = 5


def _covered(tmp_path: Path, command: str) -> int:
    """Return how many added lines of ``big.py`` one successful *command* covers."""
    diff_path = tmp_path / "pr-1.diff"
    diff = (
        "diff --git a/big.py b/big.py\nnew file mode 100644\n--- /dev/null\n+++ b/big.py\n"
        f"@@ -0,0 +1,{_LINES} @@\n" + "".join(f"+line {n}\n" for n in range(1, _LINES + 1))
    )
    diff_path.write_text(diff, encoding="utf-8")
    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    primary_repo_state(state).diff_path = str(diff_path)
    state.coverage.authoritative_diff = diff
    record_tool_call(
        state,
        tool="shell",
        arguments={"command": command.replace("DIFF", str(diff_path))},
        ok=True,
        outcome_ok=True,
    )
    section = coverage_section_for_state(state)
    assert section is not None
    return section.added_lines_read or 0


@pytest.mark.parametrize("target", ["DIFF", "big.py"])
@pytest.mark.parametrize(
    "command",
    [
        "head -n 200 {} -n 5",
        "head -n 200 {} -n5",
        "head -n 200 --lines=5 {}",
        "head -n 200 -c 9 {}",
        "sed -n -e 1q -e 1,200p {}",
        "sed -n -e 1,200p -e 3q {}",
        "sed -n 1,200p -f script {}",
        "sed -n 1,200p other.py {}",
    ],
)
def test_a_command_that_prints_fewer_lines_covers_nothing(
    tmp_path: Path, command: str, target: str
) -> None:
    assert _covered(tmp_path, command.format(target)) == 0


@pytest.mark.parametrize(
    "command",
    [
        "head -n 200 --line=5 DIFF",
        "head -200 -n 5 DIFF",
        "head -n 200 --help DIFF",
        "cat --version DIFF",
        "cat --help DIFF",
        "cat --versio DIFF",
        "nl --help DIFF",
        "less --version DIFF",
        "less -V DIFF",
        "more --help DIFF",
        "bat --version DIFF",
        "bat --list-themes DIFF",
        "bat --line-range 1:5 DIFF",
        "bat -r 1:5 DIFF",
        "bat --diff DIFF",
        "sed -n 1,200p --version DIFF",
        "sed -n 1,200p --help DIFF",
    ],
)
def test_an_option_that_prints_something_else_covers_nothing(tmp_path: Path, command: str) -> None:
    assert _covered(tmp_path, command) == 0


@pytest.mark.parametrize(
    "command",
    [
        "cat other.py # DIFF",
        "head -n 30 other.py # DIFF",
        "cat DIFF.bak",
        "cat other.py\necho DIFF",
        "bat --style DIFF other.py",
        "cat 'about DIFF'",
    ],
)
def test_a_command_that_only_mentions_the_diff_covers_nothing(tmp_path: Path, command: str) -> None:
    assert _covered(tmp_path, command) == 0


@pytest.mark.parametrize(
    ("command", "covered"),
    [
        ("cat DIFF", _LINES),
        ("cat -n DIFF", _LINES),
        ("cat -An DIFF", _LINES),
        ("cat -s DIFF", _LINES),
        ("cat -- DIFF", _LINES),
        ("cat DIFF # the change", _LINES),
        ("cat big.py DIFF", _LINES),
        ("/bin/cat DIFF", _LINES),
        ("cat \\\n DIFF", _LINES),
        ("nl DIFF", _LINES),
        ("nl -ba -w4 DIFF", _LINES),
        ("less DIFF", _LINES),
        ("less -N DIFF", _LINES),
        ("less -FRX DIFF", _LINES),
        ("more DIFF", _LINES),
        ("bat DIFF", _LINES),
        ("bat -pp DIFF", _LINES),
        ("bat --style=plain --paging=never DIFF", _LINES),
        ("bat --color never -l diff DIFF", _LINES),
        ("head -n 200 DIFF", _LINES),
        ("head -n 200 -q DIFF", _LINES),
        ("head DIFF -n 25", 25 - _HEADER),
        ("head -n25 DIFF", 25 - _HEADER),
        ("head -25 DIFF", 25 - _HEADER),
        ("head --lines 25 DIFF", 25 - _HEADER),
        ("sed -n 1,200p DIFF", _LINES),
        ("sed -n '6,15p' DIFF", 10),
        ("sed -n 6p DIFF", 1),
        ("sed -E -n 1,200p DIFF", _LINES),
        ("sed -n -e 1,200p DIFF", _LINES),
        ("sed --quiet -e 1,200p DIFF", _LINES),
        ("sed -n 1,100p DIFF -s", _LINES - _HEADER),
        ("sed -n -e 1,15p -e 1,200p DIFF", 10),
        ("cat big.py", _LINES),
        ("cat big.py big.py", _LINES),
        ("cat -s big.py", _LINES),
        ("cat -A big.py", _LINES),
        ("cat big.py #x", _LINES),
        ("nl -ba big.py", _LINES),
        ("bat -n big.py", _LINES),
        ("less -R big.py", _LINES),
        ("head -n5 big.py", 5),
        ("head -n 200 -q big.py", _LINES),
        ("sed -n 1,5p big.py", 5),
        ("sed -n -e 1,3p -e 1,200p big.py", 3),
    ],
)
def test_a_plain_read_covers_the_lines_it_printed(
    tmp_path: Path, command: str, covered: int
) -> None:
    assert _covered(tmp_path, command) == covered


@pytest.mark.parametrize(
    "command",
    [
        "head DIFF",
        "head -n -5 DIFF",
        "head -c 50 DIFF",
        "tail DIFF",
        "tail -n +1 DIFF",
        "grep -n . DIFF",
        "awk 1 DIFF",
        "wc -l DIFF",
        "diff /dev/null DIFF",
        "cat DIFF | head -5",
        "cat DIFF > /dev/null",
        "sed -n '1,$p' DIFF",
        "sed -n '1,5p;6q' DIFF",
        "sed 1,200p DIFF",
        "echo DIFF",
        "cat --version big.py",
        "head -n 200 --help big.py",
        "bat -r 1:5 big.py",
        "less --version big.py",
        "nl --help big.py",
    ],
)
def test_a_command_whose_lines_cannot_be_named_covers_nothing(tmp_path: Path, command: str) -> None:
    assert _covered(tmp_path, command) == 0


@pytest.mark.parametrize("reader", ["cat", "nl", "less", "head -n 50", "more", "bat"])
@pytest.mark.parametrize("prefix", ["# ", "# description ", "#note "])
def test_comments_are_never_file_operands(tmp_path: Path, reader: str, prefix: str) -> None:
    for target in ("big.py", "DIFF"):
        assert _covered(tmp_path, f"{reader} other.py {prefix}{target}") == 0


@pytest.mark.parametrize(
    ("reader", "expected"),
    [
        ("cat", 100),
        ("cat -n", 100),
        ("nl", 100),
        ("less", 100),
        ("more", 100),
        ("bat", 100),
        ("head -n 200", 100),
        ("sed -n 1,200p", 100),
        ("grep text", 0),
        ("awk 1", 0),
        ("tail", 0),
        ("cat --help", 0),
    ],
)
@pytest.mark.parametrize("suffix", ["", " #note", " # note", " #other.py", " # other.py"])
def test_source_and_diff_agree_on_operands(
    tmp_path: Path, reader: str, expected: int, suffix: str
) -> None:
    assert _covered(tmp_path, f"{reader} big.py{suffix}") == expected
    assert _covered(tmp_path, f"{reader} DIFF{suffix}") == expected


@pytest.mark.parametrize("operand", ["'#a.py'", '"#a.py"', r"\#a.py", "''#a.py"])
def test_hash_part_of_a_quoted_or_escaped_word_is_literal(operand: str) -> None:
    from mergecraft.evidence.diff_coverage import parse_file_read

    read = parse_file_read(f"cat {operand} a#b.py # tail.py")
    assert read is not None
    assert read.operands == ("#a.py", "a#b.py")


@pytest.mark.parametrize(
    "target",
    ["big.py", "DIFF"],
)
def test_a_continued_word_is_one_operand(tmp_path: Path, target: str) -> None:
    assert _covered(tmp_path, "cat other" + "\\\n" + target) == 0


def test_one_parser_decides_which_files_earn_credit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.evidence import diff_coverage
    from mergecraft.evidence.diff_coverage import FileRead

    def parse(command: str) -> FileRead:
        return FileRead("cat", (), ("other.py",), None)

    monkeypatch.setattr(diff_coverage, "parse_file_read", parse)
    assert _covered(tmp_path, "cat big.py") == 0
    assert _covered(tmp_path, "cat DIFF") == 0


@pytest.mark.parametrize(
    "reader",
    ["cat -An", "nl -ba -w4", "less -FRX", "bat -pp", "head -200", "sed -n -e 1,200p"],
)
def test_reader_options_use_the_same_parser_for_both_paths(tmp_path: Path, reader: str) -> None:
    assert _covered(tmp_path, f"{reader} big.py") == _LINES
    assert _covered(tmp_path, f"{reader} DIFF") == _LINES


@pytest.mark.parametrize(
    "command",
    ["cat '{}.bak'", "cat ./other#{}", "cat other.py #{}", "cat other.py # {}", "./cat {}"],
)
def test_other_operands_never_cover_either_path(tmp_path: Path, command: str) -> None:
    assert _covered(tmp_path, command.format("big.py")) == 0
    assert _covered(tmp_path, command.format("DIFF")) == 0


@pytest.mark.parametrize(
    "reader", ["head", "head -c 50", "head --bytes=50", "sed 1,200p", "sed -n 1q"]
)
def test_a_partial_reader_still_audits_the_file_without_line_credit(
    tmp_path: Path, reader: str
) -> None:
    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    command = f"{reader} big.py # ignored.py"
    call = record_tool_call(state, tool="shell", arguments={"command": command}, ok=True)
    assert call.paths == ["big.py"]
    assert _covered(tmp_path, command) == 0
