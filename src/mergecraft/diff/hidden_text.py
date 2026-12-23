"""Restore the text of changes that Git rendered without any lines.

Git prints ``Binary files a/x and b/x differ`` when it judges a file binary, and
also when a ``.gitattributes`` rule tells it to. The attributes come from the tree
under review, so the marker alone never proves that a change has nothing to read.
Each such section is rendered again as text and put back when it is readable.

A file Git calls binary by its content (a NUL byte, and bytes that are not UTF-8)
stays a header-only section, as before. When its name or its content says that it is
source code or mostly text, it is reported as unreadable.

Exports:
    reveal_hidden_text: The diff with readable sections restored, and what is left.
    review_diff: The diff a reviewer is shown, from one ``git diff`` invocation.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Final

from loguru import logger

from mergecraft.diff.sections import DiffFile, parse_diff

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

_BATCH: Final[int] = 50
_NUL: Final[str] = "\0"
_NUL_PICTURE: Final[str] = "\u2400"
_REPLACEMENT: Final[str] = "\ufffd"

# Media, archive, compiled and data formats: these have no text to review.
_BINARY_SUFFIXES: Final[frozenset[str]] = frozenset(
    [
        ".7z",
        ".a",
        ".aac",
        ".arrow",
        ".avi",
        ".avif",
        ".bin",
        ".bmp",
        ".bz2",
        ".ckpt",
        ".class",
        ".db",
        ".dll",
        ".dmg",
        ".dylib",
        ".eot",
        ".exe",
        ".feather",
        ".flac",
        ".gguf",
        ".gif",
        ".gz",
        ".h5",
        ".heic",
        ".icns",
        ".ico",
        ".iso",
        ".jar",
        ".joblib",
        ".jpeg",
        ".jpg",
        ".lib",
        ".lz4",
        ".m4a",
        ".mkv",
        ".mov",
        ".mp3",
        ".mp4",
        ".npy",
        ".npz",
        ".o",
        ".ogg",
        ".onnx",
        ".otf",
        ".parquet",
        ".pb",
        ".pdf",
        ".pickle",
        ".pkl",
        ".png",
        ".psd",
        ".pt",
        ".pth",
        ".pyc",
        ".rar",
        ".safetensors",
        ".so",
        ".sqlite",
        ".sqlite3",
        ".tar",
        ".tflite",
        ".tgz",
        ".tif",
        ".tiff",
        ".ttf",
        ".wasm",
        ".wav",
        ".webm",
        ".webp",
        ".whl",
        ".woff",
        ".woff2",
        ".xz",
        ".zip",
        ".zst",
    ]
)
# Files that are read or run as text, so "binary" is never a complete answer.
_SOURCE_SUFFIXES: Final[frozenset[str]] = frozenset(
    [
        ".bash",
        ".bat",
        ".c",
        ".cc",
        ".cfg",
        ".cjs",
        ".clj",
        ".cmd",
        ".conf",
        ".cpp",
        ".cs",
        ".css",
        ".cts",
        ".cxx",
        ".dart",
        ".ex",
        ".exs",
        ".fs",
        ".go",
        ".gradle",
        ".graphql",
        ".groovy",
        ".h",
        ".hcl",
        ".hpp",
        ".hs",
        ".htm",
        ".html",
        ".ini",
        ".ipynb",
        ".java",
        ".jl",
        ".js",
        ".json",
        ".jsx",
        ".kt",
        ".kts",
        ".less",
        ".lua",
        ".m",
        ".md",
        ".mjs",
        ".mm",
        ".mts",
        ".php",
        ".pl",
        ".pm",
        ".proto",
        ".ps1",
        ".py",
        ".pyi",
        ".pyx",
        ".r",
        ".rb",
        ".rs",
        ".sass",
        ".scala",
        ".scss",
        ".sh",
        ".sol",
        ".sql",
        ".svelte",
        ".svg",
        ".swift",
        ".tf",
        ".tfvars",
        ".toml",
        ".ts",
        ".tsx",
        ".vb",
        ".vue",
        ".xml",
        ".yaml",
        ".yml",
        ".zig",
        ".zsh",
    ]
)
_SOURCE_NAMES: Final[frozenset[str]] = frozenset(
    {"dockerfile", "jenkinsfile", "justfile", "makefile", "procfile", "rakefile"}
)


# A script names its interpreter on its first line, whatever the file is called.
_SCRIPT_RE: Final[re.Pattern[str]] = re.compile(
    r"^@@ -[01](?:,\d+)? \+1(?:,\d+)? @@.*\n[+ ]#!", re.M
)
# The end of git's marker line, for a section whose quoted path is not UTF-8.
_MARKER_SUFFIX_RE: Final[re.Pattern[str]] = re.compile(r"(\.\w+)\"? differ$", re.M)
# Text holds few odd characters and a compiled or padded file holds many.
_MAX_TEXT_NUL_SHARE: Final[float] = 0.1
_MAX_TEXT_ODD_SHARE: Final[float] = 0.05


def is_source_path(path: str) -> bool:
    """Return whether *path* names a file that is read or run as text."""
    name = PurePosixPath(path)
    return name.suffix.lower() in _SOURCE_SUFFIXES or name.name.lower() in _SOURCE_NAMES


def _render_batch(
    sections: Sequence[DiffFile], render: Callable[[list[str]], str]
) -> dict[str, DiffFile]:
    """Render *sections* as text, halving a batch whose output git refused."""
    pathspecs = [f":(top,literal){path}" for path in dict.fromkeys(_all_paths(sections))]
    try:
        text = render(pathspecs)
    except RuntimeError as exc:
        if len(sections) == 1:
            logger.info("could not render {} as text: {}", sections[0].path, exc)
            return {}
        middle = len(sections) // 2
        return {
            **_render_batch(sections[:middle], render),
            **_render_batch(sections[middle:], render),
        }
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        logger.info("could not render {} file(s) as text: {}", len(sections), exc)
        return {}
    return {
        section.path: section
        for section in parse_diff(text).files
        if section.path is not None and not section.binary
    }


def _all_paths(sections: Sequence[DiffFile]) -> list[str]:
    return [path for section in sections for path in section.paths]


def _is_shown(text: str, suffix: str) -> bool:
    """Return whether a section rendered as text shows exactly what changed.

    A replacement character stands for bytes the reader can't see, so a section
    that holds one is never shown as if it were complete.
    """
    if _REPLACEMENT in text:
        return False
    nuls = text.count(_NUL)
    if suffix in _BINARY_SUFFIXES:
        return not nuls
    return nuls <= len(text) * _MAX_TEXT_NUL_SHARE


def _is_gap(section: DiffFile, text: str | None) -> bool:
    """Return whether a section left without lines may hide something to review."""
    if section.path is None:
        marker = _MARKER_SUFFIX_RE.search(section.text)
        return marker is None or marker.group(1).lower() not in _BINARY_SUFFIXES
    if is_source_path(section.path):
        return True
    if PurePosixPath(section.path).suffix.lower() in _BINARY_SUFFIXES:
        return False
    if text is None or _SCRIPT_RE.search(text):
        return True
    body = text.partition("\n@@")[2]
    odd = body.count(_NUL) + body.count(_REPLACEMENT)
    return odd <= len(body) * _MAX_TEXT_ODD_SHARE


def reveal_hidden_text(
    diff_text: str, render: Callable[[list[str]], str]
) -> tuple[str, tuple[str, ...]]:
    """Put back the lines of every readable file that Git showed as binary.

    Args:
        diff_text (str): The diff as ``git diff`` wrote it.
        render (Callable[[list[str]], str]): Runs the same diff with ``--text``,
            limited to the given pathspecs. It raises ``RuntimeError`` when git fails.

    Returns:
        tuple[str, tuple[str, ...]]: The diff with those sections replaced, and the
            paths that changed but still show no reviewable line. A NUL in a restored
            section is written as its visible symbol, so the diff stays plain text.
    """
    parsed = parse_diff(diff_text)
    hidden = [section for section in parsed.files if section.binary]
    if not hidden:
        return diff_text, ()
    rendered: dict[str, DiffFile] = {}
    named = [section for section in hidden if section.path is not None]
    for start in range(0, len(named), _BATCH):
        rendered.update(_render_batch(named[start : start + _BATCH], render))

    out = [parsed.preamble]
    unreadable: list[str] = []
    for section in parsed.files:
        path = section.path
        if not section.binary:
            out.append(section.text)
            continue
        text = rendered[path].text if path is not None and path in rendered else None
        if text is not None and _is_shown(text, PurePosixPath(path or "").suffix.lower()):
            restored = text.replace(_NUL, _NUL_PICTURE)
            out.append(restored if restored.endswith("\n") else f"{restored}\n")
            continue
        out.append(section.text)
        if _is_gap(section, text):
            unreadable.append(path or "(unreadable path)")
    return "".join(out), tuple(dict.fromkeys(unreadable))


def source_pointers(text: str) -> list[str]:
    """Find source post-images replaced by a small Git LFS pointer.

    A new pointer must add the signature at line one. An existing pointer
    changes its object id, leaving the signature as context or outside the hunk.
    """
    signature = "version https://git-lfs.github.com/spec/v1"
    if f"+{signature}" not in text:
        return []
    paths: list[str] = []
    for section in parse_diff(text).files:
        if not section.path or not is_source_path(section.path):
            continue
        hunk = re.search(r"^@@ -[01](?:,\d+)? \+1(?:,\d+)? @@.*$", section.text, re.MULTILINE)
        if not hunk:
            continue
        lines = section.text[hunk.end() :].splitlines()
        image = [line[1:] for line in lines if line.startswith(("+", " "))]
        if (
            image
            and image[0] == signature
            and f"-{signature}" not in lines
            and len("\n".join(image).encode()) < 1024
        ):
            paths.append(section.path)
    return paths


def pointer_limitations(text: str) -> tuple[str, ...]:
    """Name source files whose content is stored outside the reviewed diff."""
    return tuple(f"large-file pointer not reviewed: {path}" for path in source_pointers(text))


def review_diff(args: list[str], run: Callable[[list[str]], str]) -> tuple[str, tuple[str, ...]]:
    """Return the diff of *args* as a reviewer sees it, and the paths left unreadable.

    Whatever plans or measures a review must use this too: a plain ``git diff`` has
    other lines when the reviewed tree hides text or a submodule.

    Args:
        args (list[str]): The revisions and options after ``git diff``.
        run (Callable[[list[str]], str]): Runs git with the given arguments. It raises
            ``RuntimeError`` when git fails.

    Returns:
        tuple[str, tuple[str, ...]]: As :func:`reveal_hidden_text` returns them.
    """
    # ``.gitmodules`` in the reviewed tree can ask Git to leave a submodule out.
    args = [*args, "--ignore-submodules=none"]
    text, unreadable = reveal_hidden_text(
        run(["diff", *args]), lambda specs: run(["diff", "--text", *args, "--", *specs])
    )
    return text, (*unreadable, *source_pointers(text))


__all__ = ["is_source_path", "reveal_hidden_text", "review_diff"]
