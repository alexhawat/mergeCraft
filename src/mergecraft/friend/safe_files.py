"""Confined reads and one two-file writer for the editor's pipeline files.

The editor writes ``.mergecraft/config.yaml`` and ``.github/workflows/mergecraft.yml``
inside a workspace. Both paths are user-controlled: a repository can carry a
symbolic link where either file belongs, and following it would read or write
somewhere the operator never opened.

Every content read and every write of those two files on the editor's pipeline routes
(``GET /pipeline``, ``POST /pipeline/check``, ``POST /pipeline/edit``,
``POST /pipeline/preview``, ``PUT /pipeline``) and every save target goes through
this module. The starter-template helpers read the document through the
repository's own loader for derived data only; the catalog route reads through
:func:`mergecraft.friend.document.load_document` like the pipeline routes.

* :func:`confined_path` walks each component below the resolved workspace root
  with :func:`os.lstat` and refuses a symlink, a non-directory where a directory
  is needed, and a leaf that is not a regular file. A link that points back
  inside the workspace is refused too: one rule, no resolution of in-repo
  aliases.
* :func:`read_confined_bytes` opens the leaf with ``O_NOFOLLOW`` after that walk.
* :func:`write_pipeline_files` writes every named file or none of them: it backs
  the current bytes up, writes each new text to a sibling temporary with a fresh
  name opened ``O_EXCL`` (:func:`tempfile.mkstemp`), replaces the targets in
  order, and on any failure puts back every file it already replaced, removes the
  files and directories it created, and raises :class:`PipelineWriteFailed`.

A refusal names the workspace-relative path only. It never carries the link
target or an absolute path.
"""

from __future__ import annotations

import os
import stat
import tempfile
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING

from mergecraft.utils.path_confinement import resolve_confined_path

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping


class UnsafePath(Exception):
    """Raised when a pipeline file's path is a link or leaves the workspace."""

    def __init__(self, relative: str) -> None:
        super().__init__(
            f"{relative} is a symbolic link or leaves the workspace; nothing was written"
        )


class PipelineWriteFailed(OSError):
    """Raised when the two pipeline files could not both be written.

    ``restored`` is false when putting an already replaced file back failed as
    well, so the message stops claiming the workspace is unchanged.
    """

    def __init__(self, *, restored: bool = True) -> None:
        super().__init__(
            "the pipeline files could not be written; both files are unchanged"
            if restored
            else "the pipeline files could not be written and the earlier file could not be "
            "restored; inspect both files before retrying"
        )
        self.restored = restored


def confined_path(root: Path, relative: str) -> Path:
    """Return the path of *relative* under *root*, refusing any link on the way.

    The rule is the repository's own: :func:`resolve_confined_path` with
    ``allow_internal_symlinks=False`` refuses a link at every component, absolute
    paths, traversal and an escape from the root. A missing component is allowed
    (a save creates it one level at a time), and an existing leaf must be a
    regular file.
    """
    try:
        resolved = resolve_confined_path(
            root, relative, allow_internal_symlinks=False, require_file=False
        )
    except ValueError:
        raise UnsafePath(relative) from None
    path = Path(resolved)
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return path
    except OSError:
        raise UnsafePath(relative) from None
    if not stat.S_ISREG(info.st_mode):
        raise UnsafePath(relative)
    return path


def read_confined_bytes(root: Path, relative: str) -> bytes | None:
    """Return the file's bytes, ``None`` when it does not exist, refusing a link."""
    path = confined_path(root, relative)
    try:
        # O_NOFOLLOW guards the leaf between the walk above and this open.
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == getattr(os, "ELOOP", None):
            raise UnsafePath(relative) from None
        raise
    with os.fdopen(descriptor, "rb") as handle:
        return handle.read()


def read_confined_text(root: Path, relative: str) -> str:
    """Return the file's text, ``""`` when it does not exist, refusing a link."""
    data = read_confined_bytes(root, relative)
    return "" if data is None else data.decode("utf-8")


@contextmanager
def spool_confined_file(root: Path, relative: str) -> Iterator[Path]:
    """Yield a temporary copy of a confined file for a helper that needs a path.

    The loaders and parsers this module feeds (``load_config_dict``,
    ``config_has_yaml_comments``, ``parse_auth_manifest``) take a path. Copying
    the confined bytes into a temporary directory keeps one implementation of
    each rule instead of a second in-memory reader. A missing file yields an
    empty temporary.
    """
    data = read_confined_bytes(root, relative)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / Path(relative).name
        path.write_bytes(data or b"")
        yield path


def write_pipeline_files(root: Path, files: Mapping[str, str | None]) -> None:
    """Write every named file or none of them; a ``None`` text removes a file.

    Missing ``.mergecraft``, ``.github`` and ``.github/workflows`` are created one
    level at a time, and a directory this call created is removed again when a
    later step fails. A file whose text is unchanged is not rewritten. On failure
    every file already replaced is restored from its backup, every temporary is
    removed, and :class:`PipelineWriteFailed` is raised.
    """
    targets = [(relative, confined_path(root, relative), text) for relative, text in files.items()]
    base = root.resolve()
    created: list[Path] = []
    backups: dict[Path, bytes | None] = {}
    pending: list[tuple[Path, Path]] = []
    replaced: list[tuple[Path, bytes | None]] = []
    committed = False
    restored = True
    error: BaseException | None = None
    try:
        try:
            for relative, path, _text in targets:
                _create_parents(base, path, relative, created)
            for _relative, path, _text in targets:
                backups[path] = _read_leaf(path)
            for _relative, path, text in targets:
                if text is None:
                    continue
                backup = backups[path]
                if backup is not None and backup == text.encode("utf-8"):
                    continue
                pending.append((_write_temporary(path, text.encode("utf-8")), path))
            for temporary, path in pending:
                os.replace(temporary, path)
                replaced.append((path, backups[path]))
            for _relative, path, text in targets:
                backup = backups[path]
                if text is not None or backup is None:
                    continue
                path.unlink()
                replaced.append((path, backup))
            committed = True
        except BaseException as caught:
            error = caught
    finally:
        if not committed:
            restored = _roll_back(pending, replaced, created)
    if error is not None:
        if isinstance(error, UnsafePath):
            raise error
        if isinstance(error, Exception):
            raise PipelineWriteFailed(restored=restored) from error
        raise error


def _create_parents(base: Path, path: Path, relative: str, created: list[Path]) -> None:
    """Create *path*'s missing parent directories one level at a time."""
    current = base
    for part in path.relative_to(base).parts[:-1]:
        current = current / part
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            try:
                os.mkdir(current)
            except FileExistsError:
                info = os.lstat(current)
            else:
                created.append(current)
                info = os.lstat(current)
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise UnsafePath(relative)


def _read_leaf(path: Path) -> bytes | None:
    """Return the leaf's bytes without following a link, or ``None`` when absent."""
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return None
    with os.fdopen(descriptor, "rb") as handle:
        return handle.read()


def _write_temporary(path: Path, data: bytes) -> Path:
    """Write *data* beside *path* in a fresh temporary file and flush it to disk.

    ``mkstemp`` gives every attempt its own name and refuses an existing one, so a
    temporary left behind by a killed save (or committed in the repository) cannot
    wedge the next save. An existing target keeps its mode; a new file takes the
    temporary's own (``0600``), as ``config.io``'s atomic writer does.
    """
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode)
    except OSError:
        mode = None
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temporary = Path(name)
    owns_descriptor = True
    try:
        if mode is not None:
            os.chmod(temporary, mode)
        handle = os.fdopen(descriptor, "wb")
        owns_descriptor = False
        with handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        if owns_descriptor:
            with suppress(OSError):
                os.close(descriptor)
        temporary.unlink(missing_ok=True)
        raise
    return temporary


def _roll_back(
    pending: list[tuple[Path, Path]],
    replaced: list[tuple[Path, bytes | None]],
    created: list[Path],
) -> bool:
    """Undo a failed write; return whether every replaced file came back.

    A restore renames a fresh temporary over the leaf, so it never writes through a
    link that appeared between the two renames. The temporaries, then the replaced
    files in reverse order, then the directories this call created are undone.
    """
    for temporary, _path in pending:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            continue
    restored = True
    for path, backup in reversed(replaced):
        restore_temporary: Path | None = None
        try:
            if backup is None:
                path.unlink(missing_ok=True)
            else:
                restore_temporary = _write_temporary(path, backup)
                os.replace(restore_temporary, path)
        except (OSError, UnsafePath):
            restored = False
            if restore_temporary is not None:
                with suppress(OSError):
                    restore_temporary.unlink(missing_ok=True)
    for directory in reversed(created):
        try:
            directory.rmdir()
        except OSError:
            continue
    return restored


__all__ = [
    "PipelineWriteFailed",
    "UnsafePath",
    "confined_path",
    "read_confined_bytes",
    "read_confined_text",
    "spool_confined_file",
    "write_pipeline_files",
]
