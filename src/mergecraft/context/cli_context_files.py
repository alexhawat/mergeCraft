"""Whether a tree holds files the Gemini CLI would load as its own instructions or settings.

The Gemini CLI loads every ``GEMINI.md`` it reaches in the repository it runs
in as instructions (with the files those import), reads project configuration
from ``.gemini/`` in its working directory, and loads a ``.gemini/.env`` found
in its working directory or any directory above it into its environment. No
setting turns any of this off, so mergeCraft does not run the CLI on a tree
that holds such a file, whoever wrote it.

The rule, used before a run, before any of mergeCraft's own tools changes the
tree during a run, and after a run:

- any file, link or directory named ``GEMINI.md`` (compared without regard to
  case) anywhere in the repository, from the root the CLI uses (the nearest
  directory upward holding ``.git``; the working directory when there is none);
- ``.gemini`` of any kind in the working directory;
- ``.gemini/.env`` in the working directory or any directory above it.

Anything the check cannot read with certainty (a walk error, a limit) counts as
found. The run's own ``HOME``, where mergeCraft writes the CLI's user settings,
is not part of the tree.
"""

from __future__ import annotations

import os
import posixpath
import time
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

CONTEXT_FILE_NAME = "GEMINI.md"
PROJECT_DIR_NAME = ".gemini"
_CONTEXT_KEY = CONTEXT_FILE_NAME.casefold()
# Past either limit the walk stops and the tree counts as holding a file.
_MAX_WALK_ENTRIES = 2_000_000
_MAX_WALK_SECONDS = 60.0

REFUSAL_PREFIX = "gemini run refused:"


def repository_root(workdir: Path) -> Path | None:
    """Return the nearest directory at or above ``workdir`` holding a ``.git`` entry."""
    try:
        current = workdir.resolve()
    except (OSError, ValueError):
        return None
    for directory in (current, *current.parents):
        if os.path.lexists(directory / ".git"):
            return directory
    return None


def _same_directory(first: Path, second: Path) -> bool:
    try:
        return first.resolve() == second.resolve()
    except (OSError, ValueError):
        return False


def _env_file_locations(workdir: Path, home: Path | None) -> list[Path]:
    """Every ``.gemini/.env`` the CLI looks for, outside the run's own ``HOME``.

    The CLI walks from its working directory up to the filesystem root; both
    the given path and its resolved form are walked.
    """
    seen: set[Path] = set()
    locations: list[Path] = []
    for start in (workdir, workdir.resolve()):
        for directory in (start, *start.parents):
            if directory in seen:
                continue
            seen.add(directory)
            if home is not None and _same_directory(directory, home):
                continue
            locations.append(directory / PROJECT_DIR_NAME / ".env")
    return locations


def _context_file_found(root: Path) -> str | None:
    """Return the first ``GEMINI.md`` below ``root``, or why the walk is uncertain."""
    deadline = time.monotonic() + _MAX_WALK_SECONDS
    entries = 0
    errors: list[OSError] = []
    for current, dirnames, filenames in os.walk(root, followlinks=False, onerror=errors.append):
        if errors:
            return f"the repository could not be read ({errors[0].strerror or errors[0]})"
        dirnames[:] = [name for name in dirnames if name != ".git"]
        for name in (*dirnames, *filenames):
            entries += 1
            if name.casefold() == _CONTEXT_KEY:
                return str((Path(current) / name).relative_to(root).as_posix())
        if entries > _MAX_WALK_ENTRIES or time.monotonic() > deadline:
            return "the repository is too large to check"
    if errors:
        return f"the repository could not be read ({errors[0].strerror or errors[0]})"
    return None


def tree_refusal(workdir: Path, home: Path | None = None) -> str | None:
    """Apply the rule to the tree on disk; return the refusal text or ``None``."""
    for location in _env_file_locations(workdir, home):
        if os.path.lexists(location):
            return (
                f"{REFUSAL_PREFIX} {location} exists, and the Gemini CLI would load it into "
                "its environment"
            )
    in_home = home is not None and _same_directory(workdir, home)
    if not in_home and os.path.lexists(workdir / PROJECT_DIR_NAME):
        return (
            f"{REFUSAL_PREFIX} the working directory holds a {PROJECT_DIR_NAME}/ folder, "
            "which the Gemini CLI reads as its own project configuration"
        )
    root = repository_root(workdir) or workdir
    found = _context_file_found(root)
    if found is not None:
        return (
            f"{REFUSAL_PREFIX} the repository holds {CONTEXT_FILE_NAME} files the Gemini CLI "
            f"would load as its own instructions ({found})"
        )
    return None


def names_refusal(names: Iterable[str], workdir_rel: str) -> str | None:
    """Apply the rule to a list of repository-relative paths (a commit's tree).

    ``workdir_rel`` is the working directory relative to the repository root
    (``""`` for the root itself).
    """
    workdir_rel = workdir_rel.strip("/")
    project = posixpath.join(workdir_rel, PROJECT_DIR_NAME) if workdir_rel else PROJECT_DIR_NAME
    parents = [""]
    if workdir_rel:
        parts = workdir_rel.split("/")
        parents += ["/".join(parts[:end]) for end in range(1, len(parts) + 1)]
    env_files = {posixpath.join(parent, PROJECT_DIR_NAME, ".env") for parent in parents}
    for raw in names:
        path = raw.strip("/")
        if any(part.casefold() == _CONTEXT_KEY for part in path.split("/")):
            return (
                f"{REFUSAL_PREFIX} the tree being checked out holds {CONTEXT_FILE_NAME} files "
                f"the Gemini CLI would load as its own instructions ({path})"
            )
        if path in env_files:
            return (
                f"{REFUSAL_PREFIX} the tree being checked out holds {path}, which the Gemini "
                "CLI would load into its environment"
            )
        if path == project or path.startswith(project + "/"):
            return (
                f"{REFUSAL_PREFIX} the tree being checked out holds a {PROJECT_DIR_NAME}/ "
                "folder in the working directory, which the Gemini CLI reads as its own "
                "project configuration"
            )
    return None
