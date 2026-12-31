"""Shared unified-diff parsing: one reader for the paths a ``git diff`` touches.

Exports:
    DiffFile: One ``diff --git`` section and the paths it names.
    parse_diff: Parse a unified diff into a :class:`ParsedDiff`.
    changed_paths_in_diff: The post-image path of every section, in first-seen order.
    reveal_hidden_text: Restore readable changes Git rendered as binary.
    review_diff: The diff a reviewer is shown, for reading and for planning.
    diff_lines: Split diff text on ``\\n`` only, as Git does.
    unquote_git_path: Decode one possibly C-quoted Git path token.
    split_diff_git_paths: Split a ``diff --git`` header body into its two paths.
"""

from __future__ import annotations

from mergecraft.diff.hidden_text import reveal_hidden_text, review_diff
from mergecraft.diff.quoting import split_diff_git_paths, unquote_git_path
from mergecraft.diff.sections import (
    DiffFile,
    changed_paths_in_diff,
    diff_lines,
    parse_diff,
)

__all__ = [
    "DiffFile",
    "changed_paths_in_diff",
    "diff_lines",
    "parse_diff",
    "reveal_hidden_text",
    "review_diff",
    "split_diff_git_paths",
    "unquote_git_path",
]
