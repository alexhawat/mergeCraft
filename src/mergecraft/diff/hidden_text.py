"""Restore the text of changes that Git rendered without any lines.

Git prints ``Binary files a/x and b/x differ`` when it judges a file binary, and
also when a ``.gitattributes`` rule tells it to. The attributes come from the tree
under review, so the marker alone never proves that a change has nothing to read.
Each such section is rendered again as text and put back when it is readable.

A file whose lines cannot be shown stays a header-only section and is reported as
unreadable, unless its type is on a short list of opaque types: media, archives,
compiled code and lock databases. A script or a mostly readable file under such a name
is reported as well, and so is a large-file pointer that replaces content.

Exports:
    head_pointers: The files whose new content is a large-file pointer.
    is_opaque_path: Whether a path's type holds no text to review.
    reveal_hidden_text: The diff with readable sections restored, and what is left.
    review_diff: The diff a reviewer is shown, from one ``git diff`` invocation.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Final

from loguru import logger

from mergecraft.diff.sections import DiffFile, diff_lines, parse_diff

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

_BATCH: Final[int] = 50
_NUL: Final[str] = "\0"
_NUL_PICTURE: Final[str] = "\u2400"
_REPLACEMENT: Final[str] = "\ufffd"
_UNREADABLE_PATH: Final[str] = "(unreadable path)"

# The types that hold no text to review. The list is short on purpose: a changed file of
# any other type is named when its lines cannot be shown. ``docs/REVIEW-CHECKS.md`` lists
# the same types for users; a data or model format that can carry code is not one of them.
_MEDIA_SUFFIXES: Final[frozenset[str]] = frozenset(
    {
        # Images
        ".avif", ".bmp", ".gif", ".heic", ".icns", ".ico", ".jpeg", ".jpg", ".png", ".psd",
        ".tif", ".tiff", ".webp",
        # Fonts
        ".eot", ".otf", ".ttf", ".woff", ".woff2",
        # Audio
        ".aac", ".flac", ".m4a", ".mp3", ".ogg", ".wav",
        # Video
        ".avi", ".mkv", ".mov", ".mp4", ".webm",
    }
)  # fmt: skip
_COMPILED_SUFFIXES: Final[frozenset[str]] = frozenset(
    {
        ".class", ".dll", ".dylib", ".exe", ".o", ".obj", ".pyc", ".pyd", ".so", ".wasm",
        # Compiled model graphs
        ".onnx", ".tflite",
    }
)  # fmt: skip
_ARCHIVE_SUFFIXES: Final[frozenset[str]] = frozenset(
    {
        ".7z", ".bz2", ".dmg", ".gz", ".iso", ".jar", ".lz4", ".rar", ".tar", ".tgz", ".whl",
        ".xz", ".zip", ".zst",
        # Static libraries are archives of objects
        ".a", ".lib",
    }
)  # fmt: skip
_LOCK_DATABASE_SUFFIXES: Final[frozenset[str]] = frozenset({".lockb"})
_OPAQUE_SUFFIXES: Final[frozenset[str]] = (
    _MEDIA_SUFFIXES | _COMPILED_SUFFIXES | _ARCHIVE_SUFFIXES | _LOCK_DATABASE_SUFFIXES
)
# A shared library with its version after the suffix: ``libx.so.1.2``.
_VERSIONED_LIBRARY_RE: Final[re.Pattern[str]] = re.compile(r"\.so(?:\.\d+)+$")

# The first line of a large-file pointer, in every version the format has had.
_POINTER_SIGNATURES: Final[frozenset[str]] = frozenset(
    {
        "version https://git-lfs.github.com/spec/v1",
        "version https://hawser.github.com/spec/v1",
        "version http://git-media.io/v/2",
    }
)

# A hunk that shows the start of the new file.
_FIRST_HUNK_RE: Final[re.Pattern[str]] = re.compile(
    r"^@@ -\d+(?:,\d+)? \+1(?:,\d+)? @@[^\n]*\n", re.M
)
# The post-image path in git's marker line, for a section whose quoted path is not UTF-8.
_MARKER_SUFFIX_RE: Final[re.Pattern[str]] = re.compile(r"(\.\w+)\"? differ$", re.M)
# Text holds few odd characters and a compiled or padded file holds many.
_MAX_TEXT_NUL_SHARE: Final[float] = 0.1
_MAX_TEXT_ODD_SHARE: Final[float] = 0.05


def _opaque_suffix(path: str) -> str | None:
    """Return the listed opaque type of *path*, or ``None`` when it has none."""
    name = PurePosixPath(path).name.lower()
    suffix = ".so" if _VERSIONED_LIBRARY_RE.search(name) else PurePosixPath(name).suffix
    return suffix if suffix in _OPAQUE_SUFFIXES else None


def _blob_sizes(objects: dict[str, str], root: Path | None) -> dict[str, str]:
    """Read only Git metadata, even for staged changes and historical ranges."""
    if not objects or root is None:
        return {}
    from mergecraft.utils.git_hardening import run_offline_git_bytes

    try:
        process = run_offline_git_bytes(
            ["cat-file", "--batch-check=%(objecttype) %(objectsize)"],
            cwd=root,
            input_bytes="".join(f"{oid}\n" for oid in objects.values()).encode("ascii"),
            timeout_s=10,
        )
    except (OSError, subprocess.SubprocessError, RuntimeError):
        return {}
    rows = process.stdout.decode("ascii", "replace").split("\n")
    return {
        path: row[5:] + " bytes"
        for path, row in zip(objects, rows, strict=False)
        if re.fullmatch(r"blob [0-9]+", row)
    }


def opaque_files(
    diff: str,
    *,
    root: Path | None,
    missing: Iterable[str] = (),
    gaps: Iterable[str] = (),
    worktree: bool = False,
) -> list[str]:
    """Describe textless post-images separately from gaps that affect approval."""
    paths = set(missing)
    objects: dict[str, str] = {}
    if "Binary files " in diff or "GIT binary patch" in diff:
        for section in parse_diff(diff).files:
            path = section.new_path
            if not section.binary or path is None or not is_opaque_path(path):
                continue
            paths.add(path)
            match = re.search(r"^index [0-9a-f]+\.\.([0-9a-f]{4,64})(?: |$)", section.text, re.M)
            if match:
                objects[path] = match[1]
    sizes = _blob_sizes(objects, root)
    if worktree and root is not None:
        # An unstaged post-image may have no object in the Git database.
        for path in paths.difference(sizes):
            target = root / path
            try:
                if (
                    not Path(path).is_absolute()
                    and target.resolve() == root.resolve() / path
                    and target.is_file()
                ):
                    sizes[path] = f"{target.stat().st_size} bytes"
            except (OSError, ValueError, RuntimeError):
                continue
    notes = []
    for path in sorted(paths.difference(gaps)):
        suffix = _opaque_suffix(path)
        code = suffix in _ARCHIVE_SUFFIXES or suffix in _COMPILED_SUFFIXES
        size = sizes.get(path, "size unavailable")
        safe = "".join(
            c if c.isprintable() and c not in "`@<>" else f"\\u{ord(c):04x}" for c in path
        )
        notes.append(f"`{safe}` ({size}{', can carry code' if code else ''})")
    return notes


def opaque_notice(notes: Sequence[str]) -> str:
    """Render the same disclosure on all review surfaces."""
    return (
        "\n".join(["### Not readable as text, not reviewed", "", *(f"- {note}" for note in notes)])
        if notes
        else ""
    )


def is_opaque_path(path: str) -> bool:
    """Return whether *path* names a type that holds no text to review."""
    return _opaque_suffix(path) is not None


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


def _is_shown(text: str, *, opaque: bool) -> bool:
    """Return whether a section rendered as text shows exactly what changed.

    A replacement character stands for bytes the reader can't see, so a section
    that holds one is never shown as if it were complete.
    """
    if _REPLACEMENT in text:
        return False
    nuls = text.count(_NUL)
    if opaque:
        return not nuls
    return nuls <= len(text) * _MAX_TEXT_NUL_SHARE


def _image_start(section_text: str, side: str) -> list[str]:
    """Return the first lines of one side of a change, or nothing when they are not shown.

    Args:
        section_text (str): One file's section of the diff.
        side (str): ``"+"`` for the new file, ``"-"`` for the old one.
    """
    hunk = _FIRST_HUNK_RE.search(section_text)
    if hunk is None:
        return []
    body = section_text[hunk.end() :].partition("\n@@ ")[0]
    return [line[1:] for line in diff_lines(body, strip_cr=True) if line.startswith((side, " "))]


def _odd_count(text: str) -> int:
    return text.count(_NUL) + text.count(_REPLACEMENT)


def _is_text_under_opaque_name(suffix: str, text: str | None) -> bool:
    """Return whether the new file is a script or mostly text, whatever its type says.

    Media and compiled files open with a binary signature and hold many characters that
    are not text. An archive may hold plain text, and a lock database opens like a
    script, so neither of those marks says anything about them.
    """
    image = _image_start(text or "", "+")
    if not image or suffix in _LOCK_DATABASE_SUFFIXES:
        return False
    if image[0].startswith("#!"):
        return True
    if suffix in _ARCHIVE_SUFFIXES or _odd_count(image[0]):
        return False
    body = "\n".join(image)
    return _odd_count(body) <= len(body) * _MAX_TEXT_ODD_SHARE


def _is_gap(section: DiffFile, text: str | None) -> bool:
    """Return whether a section left without lines may hold something to review."""
    if section.path is None:
        marker = _MARKER_SUFFIX_RE.search(section.text)
        return marker is None or marker.group(1).lower() not in _OPAQUE_SUFFIXES
    suffix = _opaque_suffix(section.path)
    return suffix is None or _is_text_under_opaque_name(suffix, text)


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
        if text is not None and _is_shown(text, opaque=is_opaque_path(path or "")):
            restored = text.replace(_NUL, _NUL_PICTURE)
            out.append(restored if restored.endswith("\n") else f"{restored}\n")
            continue
        out.append(section.text)
        if _is_gap(section, text):
            unreadable.append(path or _UNREADABLE_PATH)
    return "".join(out), tuple(dict.fromkeys(unreadable))


def _is_pointer(image: list[str]) -> bool:
    """Return whether a file that starts with these lines is a large-file pointer."""
    first = next((line.strip() for line in image if line.strip()), "")
    return first in _POINTER_SIGNATURES


def head_pointers(text: str) -> list[str]:
    """Name the files whose new content is a large-file pointer.

    The content a pointer stands for is not in the diff, whatever the file is called
    and however long the pointer is. A pointer that replaces a pointer changes no
    content kept in the repository, so it is reviewed as the text it is.
    """
    if not any(f"+{signature}" in text for signature in _POINTER_SIGNATURES):
        return []
    return [
        section.path or _UNREADABLE_PATH
        for section in parse_diff(text).files
        if _is_pointer(_image_start(section.text, "+"))
        and not _is_pointer(_image_start(section.text, "-"))
    ]


def pointer_limitations(text: str) -> tuple[str, ...]:
    """Name the files whose content is stored outside the reviewed diff."""
    return tuple(f"large-file pointer not reviewed: {path}" for path in head_pointers(text))


def textless_limitations(paths: Iterable[str]) -> tuple[str, ...]:
    """Name the files that changed but show no readable line."""
    return tuple(f"file without readable text not reviewed: {path}" for path in paths)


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
    return text, (*unreadable, *head_pointers(text))


__all__ = [
    "head_pointers",
    "is_opaque_path",
    "opaque_files",
    "opaque_notice",
    "pointer_limitations",
    "reveal_hidden_text",
    "review_diff",
    "textless_limitations",
]
