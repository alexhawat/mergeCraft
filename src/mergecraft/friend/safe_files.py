"""Confined reads and one two-file writer for the editor's pipeline files.

The editor writes ``.mergecraft/config.yaml`` and ``.github/workflows/mergecraft.yml``
inside a workspace. Both paths are user-controlled: a repository can carry a
symbolic link where either file belongs, and following it would read or write
somewhere the operator never opened.

Every read and every write of those two files goes through this module:

* :func:`confined_path` walks each component below the resolved workspace root
  with :func:`os.lstat` and refuses a symlink, a non-directory where a directory
  is needed, and a leaf that is not a regular file. A link that points back
  inside the workspace is refused too: one rule, no resolution of in-repo
  aliases.
* :func:`read_confined_bytes` opens the leaf with ``O_NOFOLLOW`` after that walk.

A refusal names the workspace-relative path only. It never carries the link
target or an absolute path.
"""

from __future__ import annotations

import os
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator


class UnsafePath(Exception):
    """Raised when a pipeline file's path is a link or leaves the workspace."""

    def __init__(self, relative: str) -> None:
        super().__init__(
            f"{relative} is a symbolic link or leaves the workspace; nothing was written"
        )
        self.relative = relative


def confined_path(root: Path, relative: str) -> Path:
    """Return ``root/relative`` after refusing any link on the way to it.

    Missing components are allowed: a save creates them one level at a time with
    :func:`os.mkdir`. An existing component must be a real directory (or, for the
    leaf, a regular file), and the final path must still resolve inside *root*.
    """
    base = root.resolve()
    candidate = Path(relative)
    if candidate.is_absolute() or ".." in candidate.parts or not candidate.parts:
        raise UnsafePath(relative)
    parts = candidate.parts
    current = base
    missing = False
    for index, part in enumerate(parts):
        current = current / part
        if missing:
            continue
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            missing = True
            continue
        except OSError:
            raise UnsafePath(relative) from None
        if stat.S_ISLNK(info.st_mode):
            raise UnsafePath(relative)
        if index == len(parts) - 1:
            if not stat.S_ISREG(info.st_mode):
                raise UnsafePath(relative)
        elif not stat.S_ISDIR(info.st_mode):
            raise UnsafePath(relative)
    path = base / candidate
    if not path.resolve().is_relative_to(base):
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


__all__ = [
    "UnsafePath",
    "confined_path",
    "read_confined_bytes",
    "read_confined_text",
    "spool_confined_file",
]
