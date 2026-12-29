"""Diff line-range coverage — which changed lines a run actually read.

The trajectory auditor used to answer a file-level question: *was this changed
file read at all?* That is too coarse for a large PR — a run that read one line
of a 900-line file satisfied it — and it cannot say *what* is left. This module
is the line-range layer the auditor and the pre-submit nudge share.

The unit of scope is the diff, not the working tree. Added lines (the RIGHT
side of a hunk) are what a review must account for; deletions are context for
them. Coverage is therefore reported in post-image coordinates, so a nudge
reads `path:start-end` the same way a review comment does.

Two inputs are deliberately separate:

* :func:`parse_diff_toc` — a pure parse of a unified diff into per-file added
  line ranges. Each added line keeps its diff-file line number, so a read of
  the diff path itself can be mapped back exactly.
* :func:`compute_diff_coverage` — the ranges a run's observed reads covered.
  Reads may name the diff file itself (a `cat`/`sed`/`head` call) or a source
  path in the checkout (a native/read-tool record). A read with no line range
  covers that file's added lines; that is the honest reading of "the file was
  read" and matches the old file-level semantics at their best case.

Absent evidence stays absent: with no observed reads, coverage is *unknown*,
not zero. :attr:`DiffCoverageBreakdown.observed` carries that distinction,
mirroring ``TrajectoryRecord.read_coverage``. Only when the driver reports its
reads can reading now change that, so only then does :func:`coverage_nudge`
speak up on an unobserved run.

Module: mergecraft.evidence.diff_coverage
Depends: mergecraft.evidence.trajectory (ToolCallRecord)

Exports:
    DiffTocEntry — One changed file and its added-line ranges.
    LineRange — Inclusive 1-based line range.
    FileDiffCoverage — Covered/unread ranges for one file.
    DiffCoverageBreakdown — Whole-diff coverage with unread ranges.
    parse_diff_toc — Parse a unified diff into TOC entries.
    parse_file_read — The files and lines a simple read command printed.
    compute_diff_coverage — Map observed reads onto the TOC.
    coverage_nudge — One-time actionable nudge text naming unread ranges.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final

from mergecraft.analyzers.scope import (
    DIFF_HEADER_FILE,
    DIFF_HEADER_RENAME,
    classify_diff_header_line,
)
from mergecraft.diff import diff_lines

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from mergecraft.evidence.trajectory import ToolCallRecord

_HUNK_RE: Final[re.Pattern[str]] = re.compile(
    r"^@@ -\d+(?:,\d+)? \+(?P<start>\d+)(?:,(?P<count>\d+))? @@"
)
_SED_RANGE_RE: Final[re.Pattern[str]] = re.compile(r"^(?P<start>\d+),(?P<end>\d+)p$")
_SED_SINGLE_RE: Final[re.Pattern[str]] = re.compile(r"^(?P<start>\d+)p$")
_HEAD_N_RE: Final[re.Pattern[str]] = re.compile(r"^(?P<count>\d+)$")
# Tools whose output is the whole file, so a read of one covers every line of it.
# A command that chains, pipes or redirects is not one of these: its printed lines
# are a subset the command line cannot name.
_WHOLE_FILE_READERS: Final[frozenset[str]] = frozenset({"cat", "bat", "less", "more", "nl"})
# The git subcommand that prints a file the call named. ``git show HEAD:<path>``
# prints the whole file; ``diff``/``log``/``grep``/``blame`` print a subset the
# tracker cannot name, and ``cat-file -t|-s|-e`` prints no content at all, so
# only ``show`` earns whole-file credit.
_WHOLE_FILE_GIT_SUBCOMMANDS: Final[frozenset[str]] = frozenset({"show"})
# Options of a whole-file reader that keep one output line per file line.
_LINE_KEEPING_OPTIONS: Final[frozenset[str]] = frozenset({"-n", "--number", "-p", "--plain"})


def _options(letters: str, names: str = "") -> frozenset[str]:
    """Spell out short options from their letters and long ones from their names."""
    return frozenset(
        [*(f"-{letter}" for letter in letters), *(f"--{name}" for name in names.split())]
    )


# The options that leave each reader printing the lines of the files it was given. An
# option that is not here may print something else (``--version``), fewer lines
# (``bat --line-range``) or another file, so a command that carries one covers nothing.
_PLAIN_FLAGS: Final[dict[str, frozenset[str]]] = {
    "cat": _options(
        "AbeEnstTuv",
        "show-all number-nonblank show-ends number squeeze-blank show-tabs show-nonprinting",
    ),
    "nl": _options("p", "no-renumber"),
    "less": _options("aceEfFgGiIJKLmMnNqQrRsSuUwWX"),
    "more": _options("cdeflpsu"),
    "bat": _options(
        "AfnpPSu", "show-all force-colorization number plain unbuffered chop-long-lines"
    ),
    "head": _options("qv", "quiet silent verbose"),
    "sed": _options("nErsu", "quiet silent regexp-extended separate unbuffered"),
}
# The same for options that take a value.
_PLAIN_VALUE_OPTIONS: Final[dict[str, frozenset[str]]] = {
    "nl": _options(
        "bdfhilnsvw",
        "body-numbering section-delimiter footer-numbering header-numbering line-increment"
        " join-blank-lines number-format separator starting-line-number width",
    ),
    "less": _options("x", "tabs"),
    "bat": _options(
        "lH",
        "language highlight-line style theme color decorations paging tabs wrap terminal-width",
    ),
    "head": _options("n", "lines"),
    "sed": _options("e", "expression"),
}
_HEAD_COUNT_RE: Final[re.Pattern[str]] = re.compile(r"^-(?P<count>\d+)$")
_UNKNOWN_SPAN: Final[tuple[int, int]] = (0, 0)
# Generated artifacts are in the diff but not worth a human read. The nudge
# names them, as pullfrog does, so the agent can decide to skip deliberately
# rather than silently.
_GENERATED_MARKERS: Final[tuple[str, ...]] = (
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "Cargo.lock",
    "poetry.lock",
    "uv.lock",
    "go.sum",
    "composer.lock",
)
_GENERATED_SUFFIXES: Final[tuple[str, ...]] = (
    ".pb.go",
    ".generated.ts",
    ".generated.py",
    ".min.js",
    ".min.css",
)
_GENERATED_DIRS: Final[tuple[str, ...]] = ("__snapshots__/", "drizzle/meta/", "migrations/")


@dataclass(frozen=True, slots=True)
class LineRange:
    """An inclusive 1-based line range."""

    start: int
    end: int

    def __post_init__(self) -> None:
        """Reject an inverted or non-positive range at construction."""
        if self.start < 1 or self.end < self.start:
            msg = f"invalid line range {self.start}-{self.end}"
            raise ValueError(msg)

    @property
    def line_count(self) -> int:
        """Return the number of lines the range covers."""
        return self.end - self.start + 1

    def overlaps(self, other: LineRange) -> bool:
        """Return whether the two inclusive ranges share at least one line."""
        return self.start <= other.end and other.start <= self.end

    def intersect(self, other: LineRange) -> LineRange | None:
        """Return the shared sub-range, or ``None`` when they do not overlap."""
        start = max(self.start, other.start)
        end = min(self.end, other.end)
        return LineRange(start, end) if start <= end else None

    def __str__(self) -> str:
        """Render the canonical ``start-end`` form used in nudges."""
        return f"{self.start}-{self.end}"


@dataclass(frozen=True, slots=True)
class DiffTocEntry:
    """One file in a unified diff and the added lines a review must account for.

    ``diff_start`` / ``diff_end`` are 1-based line numbers *in the diff file*
    for this file's section. ``line_map`` pairs each added post-image line with
    the diff-file line that carries it, which is what makes a read of the diff
    path itself mappable without approximating.
    """

    path: str
    ranges: tuple[LineRange, ...]
    line_map: tuple[tuple[int, int], ...]
    """``(diff_line, post_image_line)`` for every added line, in diff order."""
    diff_start: int
    diff_end: int
    deletion_only: bool = False
    """True for a deletion-only / binary / mode-only section (no added lines)."""
    removed_lines: int = 0
    """Removed lines in hunks that add nothing: visible only in the diff itself."""

    @property
    def line_count(self) -> int:
        """Return the number of added lines across every range."""
        return sum(item.line_count for item in self.ranges)


@dataclass(frozen=True, slots=True)
class FileDiffCoverage:
    """Covered and unread added-line ranges for one changed file."""

    path: str
    ranges: tuple[LineRange, ...]
    covered: tuple[LineRange, ...]
    unread: tuple[LineRange, ...]
    deletion_only: bool = False
    read: bool = False
    section_read: bool = False
    """True when an observed read showed this file's section of the diff.

    A hunk that adds no line — a deletion — is visible only in the diff, so this
    is the evidence that covers it. ``read`` also counts a source-file read, which
    shows the current content but never the removed lines.
    """
    removed_lines: int = 0
    """Removed lines in hunks that add nothing, which only the diff section shows."""

    @property
    def line_count(self) -> int:
        """Return the file's added-line count."""
        return sum(item.line_count for item in self.ranges)

    @property
    def covered_count(self) -> int:
        """Return how many added lines were read."""
        return sum(item.line_count for item in self.covered)

    @property
    def unread_count(self) -> int:
        """Return how many added lines were not read."""
        return sum(item.line_count for item in self.unread)

    @property
    def unread_removed_count(self) -> int:
        """Return how many removed lines no observed read of the diff showed."""
        return 0 if self.section_read else self.removed_lines


@dataclass(frozen=True, slots=True)
class DiffCoverageBreakdown:
    """Whole-diff line-range coverage for one run."""

    files: tuple[FileDiffCoverage, ...]
    observed: bool
    """True when at least one read in scope was observed.

    ``False`` means coverage is *unknown*; callers must not report an unread
    finding from it, or nudge unless the driver reports its reads.
    """

    @property
    def total_lines(self) -> int:
        """Return the number of added lines in scope."""
        return sum(item.line_count for item in self.files)

    @property
    def covered_lines(self) -> int:
        """Return the number of added lines covered by an observed read."""
        return sum(item.covered_count for item in self.files)

    @property
    def unread_lines(self) -> int:
        """Return the number of added lines not covered by an observed read."""
        return sum(item.unread_count for item in self.files)

    @property
    def coverage_percent(self) -> float:
        """Return covered / total as a percentage (100.0 for an empty scope)."""
        total = self.total_lines
        if total == 0:
            return 100.0
        return round(self.covered_lines / total * 100, 2)

    def unread_files(self) -> tuple[FileDiffCoverage, ...]:
        """Return files with unread added lines or a removal the diff did not show.

        The removal branch reads ``section_read`` so this answer matches the
        coverage gate's: a source read shows the current file, never the removed
        lines, so it cannot clear a deleted file or a hunk that only removes lines.
        """
        return tuple(
            item
            for item in self.files
            if item.unread
            or item.unread_removed_count
            or (item.deletion_only and not item.section_read)
        )


def _merge_ranges(ranges: Iterable[LineRange]) -> tuple[LineRange, ...]:
    """Sort and collapse overlapping or adjacent ranges."""
    ordered = sorted(ranges, key=lambda item: (item.start, item.end))
    merged: list[LineRange] = []
    for item in ordered:
        if not merged:
            merged.append(item)
            continue
        last = merged[-1]
        if item.start <= last.end + 1:
            merged[-1] = LineRange(last.start, max(last.end, item.end))
        else:
            merged.append(item)
    return tuple(merged)


def _subtract(ranges: Sequence[LineRange], covered: Sequence[LineRange]) -> tuple[LineRange, ...]:
    """Return the parts of ``ranges`` not covered by ``covered``."""
    remaining = list(ranges)
    for cover in covered:
        next_remaining: list[LineRange] = []
        for item in remaining:
            if not item.overlaps(cover):
                next_remaining.append(item)
                continue
            if item.start < cover.start:
                next_remaining.append(LineRange(item.start, cover.start - 1))
            if item.end > cover.end:
                next_remaining.append(LineRange(cover.end + 1, item.end))
        remaining = next_remaining
    return tuple(remaining)


def _parse_file_section(
    lines: Sequence[str], *, start_line: int, end_line: int
) -> tuple[tuple[LineRange, ...], tuple[tuple[int, int], ...], int]:
    """Collect one file section's added ranges, their diff lines and its pure removals.

    The last value counts the removed lines of hunks that add nothing.
    """
    added_lines: list[tuple[int, int]] = []
    removed_only = 0
    hunk_removed = 0
    hunk_adds = False
    new_line = 0
    in_hunk = False
    for offset, raw in enumerate(lines[start_line - 1 : end_line], start=start_line):
        hunk = _HUNK_RE.match(raw)
        if hunk is not None:
            removed_only += 0 if hunk_adds else hunk_removed
            hunk_removed, hunk_adds = 0, False
            in_hunk = True
            new_line = int(hunk.group("start"))
            continue
        if not in_hunk and raw.startswith(("+++", "---")):
            continue
        if raw.startswith("\\"):
            # "\ No newline at end of file" is metadata, not a content line.
            continue
        if raw.startswith("+"):
            added_lines.append((offset, new_line))
            hunk_adds = True
            new_line += 1
        elif raw.startswith("-"):
            hunk_removed += 1
        else:
            new_line += 1
    removed_only += 0 if hunk_adds else hunk_removed
    ranges: list[LineRange] = []
    for _diff_line, source_line in added_lines:
        if ranges and source_line == ranges[-1].end + 1:
            ranges[-1] = LineRange(ranges[-1].start, source_line)
        else:
            ranges.append(LineRange(source_line, source_line))
    return tuple(ranges), tuple(added_lines), removed_only


def parse_diff_toc(diff_text: str) -> tuple[DiffTocEntry, ...]:
    """Parse a unified diff into per-file added-line ranges.

    A file with no added lines (deletion-only, binary, mode change) is returned
    with ``deletion_only=True`` and empty ranges: there is nothing on the RIGHT
    side to read, but coverage still needs to know the section exists.
    """
    lines = diff_lines(diff_text, strip_cr=True)
    # A ``None`` path is a section whose ``diff --git`` header could not be
    # decoded: it still bounds the previous file's section, but its hunks are
    # dropped rather than attributed to a neighbour.
    section_starts: list[tuple[str | None, int]] = []
    current_path: str | None = None
    current_start = 0
    in_section = False
    seen_hunk = False
    for index, raw in enumerate(lines, start=1):
        if raw.startswith("@@"):
            seen_hunk = True
            continue
        # Header paths decode exactly as the analyzer scope does, including
        # Git's C-quoted form for a space or non-ASCII byte in the path.
        header = classify_diff_header_line(raw, in_hunk=seen_hunk)
        if header is None:
            continue
        kind, path = header
        if kind == DIFF_HEADER_FILE:
            if in_section:
                section_starts.append((current_path, current_start))
            current_path = path
            current_start = index
            in_section = True
            seen_hunk = False
            continue
        if path is None:
            # A ``+++ /dev/null`` deletion-only file (or an undecodable path):
            # keep the section boundary so the previous file's section does
            # not swallow its hunks. It produces no added ranges.
            continue
        if kind == DIFF_HEADER_RENAME and in_section:
            current_path = path
            continue
        if not in_section:
            current_path = path
            current_start = index
            in_section = True
            seen_hunk = False
        elif path != current_path:
            section_starts.append((current_path, current_start))
            current_path = path
            current_start = index
            seen_hunk = False
    if in_section:
        section_starts.append((current_path, current_start))

    entries: list[DiffTocEntry] = []
    for position, (section_path, start) in enumerate(section_starts):
        if section_path is None:
            continue
        path = section_path
        end = (
            section_starts[position + 1][1] - 1
            if position + 1 < len(section_starts)
            else len(lines)
        )
        ranges, line_map, removed = _parse_file_section(lines, start_line=start, end_line=end)
        entries.append(
            DiffTocEntry(
                path=path,
                ranges=ranges,
                line_map=line_map,
                diff_start=start,
                diff_end=end,
                deletion_only=not ranges,
                removed_lines=removed,
            )
        )
    return tuple(entries)


@dataclass(frozen=True, slots=True)
class FileRead:
    """A simple read command whose output is known to be lines of the files it names."""

    tool: str
    options: tuple[tuple[str, str], ...]
    """``(option, value)`` pairs in order; the value of a flag is empty."""
    operands: tuple[str, ...]
    """The files it reads."""
    span: tuple[int, int] | None
    """The 1-based lines printed of every file, or ``None`` for all of them."""

    def values(self, *names: str) -> list[str]:
        """Return the value of every occurrence of the given options."""
        return [value for name, value in self.options if name in names]


def _parse_options(
    args: Sequence[str], *, flags: frozenset[str], takes_value: frozenset[str]
) -> tuple[list[tuple[str, str]], list[str]] | None:
    """Split *args* into options and operands; ``None`` for an option that is not known."""
    options: list[tuple[str, str]] = []
    operands: list[str] = []
    rest = list(args)
    while rest:
        token = rest.pop(0)
        if token == "--":
            operands.extend(rest)
            break
        if token == "-" or not token.startswith("-"):
            operands.append(token)
            continue
        if token.startswith("--"):
            name, equals, value = token.partition("=")
            if name in takes_value:
                if not equals:
                    if not rest:
                        return None
                    value = rest.pop(0)
            elif token not in flags:
                return None
            options.append((name, value))
            continue
        letters = token[1:]
        while letters:
            name, letters = f"-{letters[0]}", letters[1:]
            if name in takes_value:
                if not letters and not rest:
                    return None
                options.append((name, letters or rest.pop(0)))
                break
            if name not in flags:
                return None
            options.append((name, ""))
    return options, operands


def _head_span(read: FileRead) -> tuple[int, int]:
    """Return what ``head`` printed: it obeys its last count, so two name no span."""
    counts = read.values("-n", "--lines")
    if len(counts) != 1 or _HEAD_N_RE.match(counts[0]) is None:
        return _UNKNOWN_SPAN
    count = int(counts[0])
    return (1, count) if count > 0 else _UNKNOWN_SPAN


def _sed_span(read: FileRead, expressions: Sequence[str]) -> tuple[int, int]:
    """Return the first range ``sed -n`` printed.

    Every expression must be a print range, because any other can stop the output or
    change it. Line numbers run on from one file into the next, so only one is allowed.
    """
    if not read.values("-n", "--quiet", "--silent"):
        return _UNKNOWN_SPAN
    ranges = [_SED_RANGE_RE.match(text) or _SED_SINGLE_RE.match(text) for text in expressions]
    first = ranges[0] if ranges and all(ranges) else None
    if first is None or len(read.operands) > 1:
        return _UNKNOWN_SPAN
    start = int(first.group("start"))
    end = int(first.groupdict().get("end") or start)
    return (start, end) if end >= start else _UNKNOWN_SPAN


def _before_comment(text: str) -> str:
    """Stop at a shell comment while quotes, escapes and word boundaries are intact."""
    quote = ""
    escaped = False
    boundary = True
    for index, char in enumerate(text):
        if escaped:
            escaped = False
        elif char == "\\" and quote != "'":
            escaped = True
        elif quote:
            if char == quote:
                quote = ""
        elif char in "'\"":
            quote = char
        elif char == "#" and boundary:
            return text[:index]
        elif char in " \t":
            boundary = True
            continue
        boundary = False
    return text


def read_command_argv(command: str) -> list[str] | None:
    """Tokenize one static read for both line coverage and the file audit."""
    # A continuation joins adjacent word fragments. It is not a space.
    # Refuse ambiguous quoted or itself escaped continuations.
    if "\\\n" in command and ("'" in command or "\\\\" in command):
        return None
    text = command.replace("\\\n", "")
    if "\n" in text or "\r" in text:
        return None
    text = _before_comment(text)
    if any(char in text for char in ";&|<>`$*?[") or any(
        ord(char) < 32 and char != "\t" for char in text
    ):
        return None
    try:
        argv = shlex.split(text)
    except ValueError:
        return None
    if not argv or any(token.startswith("~") for token in argv):
        return None
    return argv


def parse_file_read(command: str) -> FileRead | None:
    """Parse one simple read command, or return ``None`` when its output has no name.

    ``sed -n 'A,Bp'`` / ``sed -n 'Ap'`` and ``head`` print the span they name, and a
    whole-file reader used on its own prints every line. ``None`` covers everything
    else: another tool, a command that pipes, redirects or chains, an option that is
    not known to keep the output, and a repeated line count.
    """
    argv = read_command_argv(command)
    if argv is None:
        return None
    read = reader_operands(argv)
    if read is None or (read.tool == "head" and read.values("-c", "--bytes")):
        return None
    if read.tool in _WHOLE_FILE_READERS:
        return read
    if read.tool == "head":
        span = _head_span(read)
    else:
        span = _sed_span(read, read.values("-e", "--expression"))
    return None if span == _UNKNOWN_SPAN else replace(read, span=span)


def reader_operands(argv: list[str]) -> FileRead | None:
    """Identify files for auditing even if the command cannot prove a line span."""
    tool, args = argv[0].rsplit("/", maxsplit=1)[-1], argv[1:]
    if tool not in _PLAIN_FLAGS or argv[0] not in {tool, f"/bin/{tool}", f"/usr/bin/{tool}"}:
        return None
    if tool == "head":
        args = [_HEAD_COUNT_RE.sub(r"-n\g<count>", token) for token in args]
    values = _PLAIN_VALUE_OPTIONS.get(tool, frozenset())
    if tool == "head":
        values = values | {"-c", "--bytes"}
    parsed = _parse_options(args, flags=_PLAIN_FLAGS[tool], takes_value=values)
    if parsed is None:
        return None
    options, operands = parsed
    if tool in {"less", "more"} and any(token.startswith("+") for token in operands):
        # A start command, not a file.
        return None
    read = FileRead(tool, tuple(options), tuple(operands), None)
    if tool == "sed" and not read.values("-e", "--expression"):
        if not operands:
            return None
        read = replace(
            read, operands=tuple(operands[1:]), options=(*read.options, ("-e", operands[0]))
        )
    return read


def command_line_span(command: str | None) -> tuple[int, int] | None:
    """Read the line span a simple read command printed.

    ``None`` means the whole file and ``(0, 0)`` that the printed lines cannot be told
    from the command, so it covers nothing; see :func:`parse_file_read`. The two are
    distinct so callers never credit an unknown span as whole-file. A call without a
    command is a native read, which shows the whole file unless it carries its own span.
    """
    if not command:
        return None
    read = parse_file_read(command)
    return read.span if read is not None else _UNKNOWN_SPAN


def cut_output_span(call: ToolCallRecord, command: str) -> tuple[int, int | None] | None:
    """Return the file span a call printed line by line, when its output was cut.

    ``(start, None)`` runs to the end of the file. ``None`` means an output line
    cannot be mapped onto a line of one file: several files or ranges, an option
    that adds or drops lines, or a command that prints a subset.
    """
    if call.tool == "read_diff":
        return (1, None)
    if call.tool == "git":
        return (1, None) if len(call.paths) == 1 and _git_whole_file_read(call) else None
    if call.tool != "shell":
        return None
    read = parse_file_read(command)
    if read is None or len(read.operands) != 1:
        return None
    if read.tool in {"cat", "bat", "less", "more"}:
        allowed = _LINE_KEEPING_OPTIONS
        if read.tool == "cat":
            allowed = allowed | {"-b", "--number-nonblank"}
        plain = all(name in allowed for name, _ in read.options)
        return (1, None) if plain else None
    if len(read.values("-e", "--expression")) > 1:
        return None
    if any(name in {"-v", "--verbose"} for name, _ in read.options) and read.tool == "head":
        # Its first output line is a title.
        return None
    return (1, None) if read.span is None else read.span


def _normalize_path(value: str) -> str:
    """Normalize a path for comparison without requiring it to exist."""
    return value.replace("\\", "/").rstrip("/")


def _diff_read_range(
    call: ToolCallRecord,
    *,
    diff_path: str | None,
    total_diff_lines: int,
) -> LineRange | None:
    """Return the diff-file line range a call read, when it named the diff."""
    if call.diff_read_path is not None:
        # A read of *another* diff file (the full diff while review scope is
        # incremental) cannot be mapped onto this diff's line numbers. Ignore
        # it rather than treating the whole scope as read: the reviewer was
        # told to read the incremental scope, and over-crediting here would
        # silence the nudge on exactly the re-review this feature targets.
        if diff_path is None or _normalize_path(call.diff_read_path) != _normalize_path(diff_path):
            return None
        start, end = call.diff_read or (0, 0)
        if start <= 0:
            return None if end < 0 else LineRange(1, max(total_diff_lines, 1))
        if start > total_diff_lines:
            return None
        if end < start:
            return None
        return LineRange(start, min(end, max(total_diff_lines, 1)))
    if not diff_path:
        return None
    target = _normalize_path(diff_path)
    read = parse_file_read(call.command) if call.command else None
    candidates = [*call.paths, *(read.operands if read is not None else ())]
    # A command that only mentions the path (in a comment, or as part of another
    # file's name) printed none of it.
    if all(_normalize_path(item) != target for item in candidates):
        return None
    # A row carries its own span when the output of the read was cut.
    span = call.diff_read if call.diff_read is not None else command_line_span(call.command)
    if span is None:
        return LineRange(1, max(total_diff_lines, 1))
    start, end = span
    if start <= 0 or start > total_diff_lines:
        return None
    return LineRange(start, min(end, max(total_diff_lines, 1)))


def source_read_span(call: ToolCallRecord) -> tuple[int, int] | None:
    """Return the span a call read of its ``paths``: a native read's own, else its command's.

    The dedicated ``git`` tool passes its subcommand as ``command``: only the
    subcommands that print a whole file earn whole-file credit, so ``git show
    HEAD:src/app.py`` covers it while ``git diff``/``git log`` do not.
    """
    if call.diff_read_path is None and call.diff_read is not None:
        return call.diff_read
    if call.tool == "git":
        return None if _git_whole_file_read(call) else (0, 0)
    return command_line_span(call.command)


def _git_whole_file_read(call: ToolCallRecord) -> bool:
    """True when this git-tool call printed a whole file the call named.

    ``show`` prints the file; every other subcommand prints a subset (or, for
    ``cat-file -t|-s|-e``, no content), so it earns nothing.
    """
    if not call.paths:
        return False
    parts = (call.command or "").split()
    if parts and parts[0].rsplit("/", maxsplit=1)[-1] == "git":
        parts = parts[1:]
    index = 0
    while index < len(parts) and parts[index] in {
        "-C",
        "--git-dir",
        "--work-tree",
        "--namespace",
    }:
        index += 2
    while index < len(parts) and parts[index].startswith("-"):
        index += 1
    return index < len(parts) and parts[index] in _WHOLE_FILE_GIT_SUBCOMMANDS


def _source_ranges(
    path: str,
    span: tuple[int, int] | None,
    entries: Sequence[DiffTocEntry],
) -> tuple[LineRange, ...]:
    """Return the added-line ranges of ``path`` a read covered."""
    entry = next((item for item in entries if item.path == path), None)
    if entry is None:
        return ()
    if span is None:
        return entry.ranges
    start, end = span
    if start <= 0 or end < start:
        return ()
    line_range = LineRange(start, end)
    covered: list[LineRange] = []
    for item in entry.ranges:
        overlap = item.intersect(line_range)
        if overlap is not None:
            covered.append(overlap)
    return tuple(covered)


def _diff_covered_ranges(entry: DiffTocEntry, *, diff_range: LineRange) -> tuple[LineRange, ...]:
    """Return post-image ranges whose diff-file lines fall in ``diff_range``."""
    selected = [
        source_line
        for diff_line, source_line in entry.line_map
        if diff_range.start <= diff_line <= diff_range.end
    ]
    covered: list[LineRange] = []
    for source_line in selected:
        if covered and source_line == covered[-1].end + 1:
            covered[-1] = LineRange(covered[-1].start, source_line)
        else:
            covered.append(LineRange(source_line, source_line))
    return tuple(covered)


def _mentions_diff(command: str | None, diff_path: str | None) -> bool:
    """Return whether a command text names the diff path."""
    if not command or not diff_path:
        return False
    return _normalize_path(diff_path) in _normalize_path(command)


def _delivered_entries(text: str, scope: Sequence[DiffTocEntry]) -> tuple[DiffTocEntry, ...]:
    """Keep physical diff offsets but credit only added post-image lines in scope."""
    in_scope = {entry.path: {line for _, line in entry.line_map} for entry in scope}
    delivered = []
    for entry in parse_diff_toc(text):
        if entry.path in in_scope:
            line_map = tuple(pair for pair in entry.line_map if pair[1] in in_scope[entry.path])
            delivered.append(replace(entry, line_map=line_map))
    return tuple(delivered)


def compute_diff_coverage(
    diff_text: str,
    calls: Sequence[ToolCallRecord],
    *,
    diff_path: str | None = None,
    delivered_diffs: Mapping[str, str] | None = None,
    allow_source_reads: bool = True,
) -> DiffCoverageBreakdown:
    """Compute added-line coverage for ``diff_text`` from observed reads.

    Args:
        diff_text: The unified diff that defines review scope.
        calls: Mediated and external tool-call rows, in sequence order.
        diff_path: Absolute path of ``diff_text`` on disk, when a caller knows
            it. Reads of that path are mapped onto the added lines the read
            span showed.
        delivered_diffs: Other materialized diffs at the same head, keyed by their
            physical paths. Each read uses offsets from the file actually opened.
        allow_source_reads: Disable source credit when the checkout lost its binding.
            Reads of the materialized diff remain valid.

    Returns:
        A :class:`DiffCoverageBreakdown`. ``observed`` is ``False`` when no
        read touched either the diff path or a source file in scope, which
        means *unknown* — not zero coverage.
    """
    entries = parse_diff_toc(diff_text)
    if not entries:
        return DiffCoverageBreakdown(files=(), observed=False)
    physical_diffs = dict(delivered_diffs or {})
    if diff_path:
        physical_diffs[diff_path] = diff_text
    tables = {
        path: (
            entries if text == diff_text else _delivered_entries(text, entries),
            len(diff_lines(text)),
        )
        for path, text in physical_diffs.items()
    }
    covered_by_file: dict[str, list[LineRange]] = {entry.path: [] for entry in entries}
    read_files: set[str] = set()
    section_read: set[str] = set()
    observed = False
    entry_by_path = {entry.path: entry for entry in entries}
    for call in calls:
        if not call.ok or call.outcome_ok is False or call.intent != "read":
            continue
        if call.diff_read_path is not None or call.paths:
            observed = True
        for path, (delivered_entries, line_count) in tables.items():
            if _mentions_diff(call.command, path):
                observed = True
            diff_range = _diff_read_range(call, diff_path=path, total_diff_lines=line_count)
            if diff_range is None:
                continue
            for entry in delivered_entries:
                section = LineRange(entry.diff_start, entry.diff_end)
                if diff_range.intersect(section) is not None:
                    read_files.add(entry.path)
                    section_read.add(entry.path)
                covered_by_file[entry.path].extend(
                    _diff_covered_ranges(entry, diff_range=diff_range)
                )
        if not allow_source_reads or not call.paths or call.diff_read_path is not None:
            continue
        for path in call.paths:
            matched_entry = entry_by_path.get(path)
            if matched_entry is None:
                continue
            read_files.add(path)
            covered_by_file[path].extend(_source_ranges(path, source_read_span(call), entries))

    files: list[FileDiffCoverage] = []
    for entry in entries:
        covered = _merge_ranges(covered_by_file[entry.path])
        files.append(
            FileDiffCoverage(
                path=entry.path,
                ranges=entry.ranges,
                covered=covered,
                unread=_subtract(entry.ranges, covered),
                deletion_only=entry.deletion_only,
                read=entry.path in read_files,
                section_read=entry.path in section_read,
                removed_lines=entry.removed_lines,
            )
        )
    return DiffCoverageBreakdown(files=tuple(files), observed=observed)


def part_preflight(
    breakdown: DiffCoverageBreakdown,
    entries: Sequence[DiffTocEntry],
    diff_text: str,
    ranges: str,
    *,
    calls: Sequence[ToolCallRecord],
    diff_path: str,
) -> DiffCoverageBreakdown | None:
    """Restrict advisory feedback to planner ranges without granting any read credit.

    Large files may be split at hunk headers. Parse each selected section with
    its original offsets and intersect it with the observed reads. Unrecognised
    boundaries fall back to the ordinary whole-change pre-flight.
    """
    lines = diff_lines(diff_text, strip_cr=True)
    boundaries = {entry.diff_start for entry in entries}
    boundaries.update(i for i, line in enumerate(lines, 1) if _HUNK_RE.match(line))
    boundaries.add(len(lines) + 1)
    # An observed read of another hunk in the same file cannot prove that
    # a deletion in this part was shown. Use only reads of this physical diff.
    spans = _merge_ranges(
        observed_span
        for call in calls
        if call.ok and call.outcome_ok is not False and call.intent == "read"
        if (
            observed_span := _diff_read_range(
                call, diff_path=diff_path, total_diff_lines=len(lines)
            )
        )
        is not None
    )
    reads = {file.path: file for file in breakdown.files}
    files: list[FileDiffCoverage] = []
    previous = 0
    for span in ranges.split(", "):
        match = re.fullmatch(r"([1-9][0-9]{0,9})-([1-9][0-9]{0,9})", span)
        if not match:
            return None
        first, last = map(int, match.groups())
        if (
            first <= previous
            or first > last
            or first not in boundaries
            or last + 1 not in boundaries
        ):
            return None
        previous = last
        cursor = first
        for entry in entries:
            start, end = max(first, entry.diff_start), min(last, entry.diff_end)
            if start > end:
                continue
            if start != cursor or entry.path not in reads:
                return None
            cursor = end + 1
            file = reads[entry.path]
            if start == entry.diff_start and end == entry.diff_end:
                files.append(file)
                continue
            added, _, removed = _parse_file_section(lines, start_line=start, end_line=end)
            unread = _subtract(added, file.covered)
            files.append(
                replace(
                    file,
                    ranges=added,
                    covered=_subtract(added, unread),
                    unread=unread,
                    section_read=not _subtract((LineRange(start, end),), spans),
                    removed_lines=removed,
                    deletion_only=not added,
                )
            )
        if cursor != last + 1:
            return None
    return replace(breakdown, files=tuple(files))


def _is_generated(path: str) -> bool:
    """Return whether ``path`` is a generated artifact the nudge may exempt."""
    lowered = path.casefold()
    if lowered.rsplit("/", maxsplit=1)[-1] in _GENERATED_MARKERS:
        return True
    if lowered.endswith(_GENERATED_SUFFIXES):
        return True
    return any(marker in lowered for marker in _GENERATED_DIRS)


# The pre-flight refuses at most this many submissions in one review session.
DIFF_COVERAGE_NUDGE_CAP: Final[int] = 3
# "Largely unread": more than this share of the change, and at least this many lines.
# Removed lines count when only the diff can show them, as they do for the coverage gate.
_LARGELY_UNREAD_SHARE: Final[float] = 0.10
_LARGELY_UNREAD_MIN_LINES: Final[int] = 200


def largely_unread(breakdown: DiffCoverageBreakdown) -> bool:
    """True when a large share of the non-generated change is still unread.

    This decides whether the pre-flight may refuse a second time. Removed lines that
    only the diff shows count like added ones: the coverage gate asks for both, so a
    change that mostly deletes files must not pass here and fail there. Generated
    artifacts never count: the reviewer is told it may skip them.
    """
    unread = sum(
        file.unread_count + file.unread_removed_count
        for file in breakdown.unread_files()
        if not _is_generated(file.path)
    )
    total = breakdown.total_lines + sum(file.removed_lines for file in breakdown.files)
    return unread >= _LARGELY_UNREAD_MIN_LINES and unread > total * _LARGELY_UNREAD_SHARE


# The depth pre-flight: a change this large, or in the high lane, needs more than
# its own diff. "Enough" is this many source files opened beyond the diff, or
# every changed file when the change touches fewer.
_DEEP_REVIEW_MIN_ADDED_LINES: Final[int] = 1000
_DEEP_REVIEW_SOURCE_READS: Final[int] = 5


def depth_nudge(
    breakdown: DiffCoverageBreakdown,
    *,
    source_files_read: int,
    high_lane: bool,
) -> str | None:
    """Return a one-time nudge to read past the diff, or ``None``.

    A diff shows what changed, not what the changed code calls. A review of a
    high-lane or large change that opened almost nothing beyond the diff cannot
    have checked the change against the code it depends on (#1516). An
    unobserved run gets ``None``: nothing shows what it read, so nothing shows
    what it skipped.
    """
    if not breakdown.observed:
        return None
    changed = [file for file in breakdown.files if not _is_generated(file.path)]
    added = sum(file.line_count for file in changed)
    large = added >= _DEEP_REVIEW_MIN_ADDED_LINES
    if not (high_lane or large) or not changed:
        return None
    wanted = min(_DEEP_REVIEW_SOURCE_READS, len(changed))
    if source_files_read >= wanted:
        return None
    why = "a high-risk change" if high_lane else "a large change"
    return (
        f"review depth pre-flight: this is {why} ({added} added lines across "
        f"{len(changed)} files) and this run opened {source_files_read} source file(s) "
        "beyond the diff. A diff shows what changed, not what the changed code calls. "
        "Before the verdict, open the code the changed functions depend on across module "
        "boundaries (the stores, validators, identity and permission checks they call, and "
        "the callers of any changed signature), check each claim the change makes in its "
        "documentation against that code, and record what you find. This is a one-time "
        "nudge: submit again when you have done that. It will not fire again in this "
        "review session."
    )


_READ_WITHOUT_FILE_TOOL = (
    "Without a file-read tool, use the `read_diff` MCP tool; the output of `git diff`, "
    "`git grep` and `git blame` does not count as reading. "
)


def coverage_nudge(
    breakdown: DiffCoverageBreakdown,
    *,
    diff_path: str,
    driver_reports_reads: bool = False,
    final: bool = True,
    re_review: bool = False,
) -> str | None:
    """Return a nudge naming every unread range, or ``None``.

    ``final`` says whether this is the last refusal of the session. A refusal that
    may repeat says how much is unread and that reading, not paging, clears it.
    ``re_review`` says the run was also handed an incremental diff, so the reviewer
    is told why files outside it are listed.

    A run with nothing unread gets ``None``. Unread ranges in generated
    artifacts are named but marked skippable, so the agent can choose to skip
    them explicitly rather than have the reviewer silently ignore them.

    An unobserved run gets ``None`` too, unless ``driver_reports_reads``: the
    coverage gate will hold its verdict, and on such a driver a read now would be
    seen, so this nudge is its one chance to clear that. Elsewhere it could not be.
    """
    if not (breakdown.observed or driver_reports_reads) or not breakdown.unread_files():
        return None
    rows: list[str] = []
    generated_only = True
    for file in breakdown.unread_files():
        generated = (
            " (generated — skip if not reviewing generated output)"
            if _is_generated(file.path)
            else ""
        )
        if not generated:
            generated_only = False
        if file.deletion_only:
            rows.append(f"- `{file.path}` (deleted file — read the deletion){generated}")
            continue
        if file.unread:
            ranges = ", ".join(str(item) for item in file.unread)
            rows.append(f"- `{file.path}:{ranges}`{generated}")
        if file.unread_removed_count:
            rows.append(f"- `{file.path}` (removed lines — read its diff section){generated}")
    if generated_only:
        return None
    body = "\n".join(rows)
    if re_review:
        body = (
            "The coverage check counts the whole pull request, not only the commits since "
            f"the last review.\n\n{body}"
        )
    if not final:
        removed_total = sum(file.removed_lines for file in breakdown.files)
        removed = (
            f", {sum(file.unread_removed_count for file in breakdown.files)} of "
            f"{removed_total} removed lines not shown"
            if removed_total
            else ""
        )
        return (
            "diff coverage pre-flight: most of this change was not read before the verdict "
            f"({breakdown.unread_lines} of {breakdown.total_lines} added lines unread{removed}). "
            f"Read the ranges below from `{diff_path}` (or the source files), follow the "
            "changed functions into the code they call, and report what you find before "
            f"submitting again. {_READ_WITHOUT_FILE_TOOL}You are not obligated to read generated artifacts (lockfiles, "
            "codegen output, snapshots, migration metadata). This pre-flight fires again "
            "while a large share of the change is unread.\n\n"
            f"unread ranges:\n{body}"
        )
    return (
        "diff coverage pre-flight: some changed lines were not read before the verdict. "
        "This is a one-time nudge — read the ranges below from "
        f"`{diff_path}` (or the source files), then submit again. {_READ_WITHOUT_FILE_TOOL}"
        "You are not obligated to read generated artifacts (lockfiles, codegen output, "
        "snapshots, migration metadata); if every unread range is generated, submit again "
        "immediately. This pre-flight will not fire again in this review session.\n\n"
        f"unread ranges:\n{body}"
    )


__all__ = [
    "DIFF_COVERAGE_NUDGE_CAP",
    "DiffCoverageBreakdown",
    "DiffTocEntry",
    "FileDiffCoverage",
    "FileRead",
    "LineRange",
    "command_line_span",
    "compute_diff_coverage",
    "coverage_nudge",
    "depth_nudge",
    "largely_unread",
    "parse_diff_toc",
    "parse_file_read",
    "part_preflight",
    "reader_operands",
    "source_read_span",
]
