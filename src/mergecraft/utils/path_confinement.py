"""Confine untrusted repository paths to a checkout root (MCB-20, D13).

Also the single credential-path denylist and tool-path confinement rule the
MCP ``git``, ``shell`` and ``upload_file`` tools share: every check resolves
the path (following symlinks, against the directory the tool runs in) before
matching, so two spellings of one file get one answer.
"""

from __future__ import annotations

import glob
import os
import re
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence


class ToolPathError(ValueError):
    """Raised when a tool path operand is refused."""


def _denied_relative_paths() -> tuple[str, ...]:
    from mergecraft.utils.git_setup import reviewer_denied_relative_paths

    return reviewer_denied_relative_paths()


def _askpass_root(tmpdir: str) -> Path:
    from mergecraft.utils.git_setup import reviewer_askpass_credentials_dir

    return reviewer_askpass_credentials_dir(tmpdir)


def resolve_tool_path(value: str, *, base: str) -> Path | None:
    """Resolve *value* the way a tool running in *base* would, or ``None``.

    A relative value is joined to *base*; symlinks that exist are followed. A
    NUL byte or an unresolvable path yields ``None``.
    """
    if "\x00" in value:
        return None
    candidate = Path(os.path.expanduser(value)) if value.startswith("~") else Path(value)
    try:
        if candidate.is_absolute():
            return candidate.resolve()
        return (Path(base) / candidate).resolve()
    except (OSError, RuntimeError):  # fmt: skip
        return None


def _casefold_parts(path: Path) -> tuple[str, ...]:
    return tuple(part.casefold() for part in path.parts)


def _tail_matches(resolved: Path, denied_rel: str) -> bool:
    denied = _casefold_parts(Path(denied_rel))
    parts = _casefold_parts(resolved)
    return len(parts) >= len(denied) and parts[-len(denied) :] == denied


def _is_under(resolved: Path, root: Path) -> bool:
    parts, root_parts = _casefold_parts(resolved), _casefold_parts(root)
    return parts[: len(root_parts)] == root_parts


def _same_file(left: Path, right: Path) -> bool:
    try:
        return os.path.samefile(left, right)
    except OSError:
        return False


# Files of a git directory that hold, or include, stored credentials.
_GIT_DIR_CREDENTIAL_FILES = frozenset({"config", "config.worktree", "credentials"})
# Subtrees of a git directory that hold further git directories (submodules,
# linked worktrees), nested at any depth.
_GIT_DIR_NESTING_SUBTREES = frozenset({"modules", "worktrees"})
# Credential store files, denied by name wherever they sit.
_CREDENTIAL_STORE_NAME_RE = re.compile(r"\.git-credentials|git-credentials-.*\.config")
_POINTER_FILE_MAX_BYTES = 4096


def _read_pointer(pointer: Path, *, prefix: str = "") -> Path | None:
    """Return the directory a small pointer file names, resolved, or ``None``.

    Reads ``.git`` files (``gitdir: <path>``) and a git directory's
    ``commondir`` file (a bare path). A relative target is relative to the
    directory holding the pointer file. Nothing is spawned.
    """
    try:
        if not pointer.is_file():
            return None
        with pointer.open("rb") as handle:
            raw = handle.read(_POINTER_FILE_MAX_BYTES)
        text = raw.decode("utf-8", "surrogateescape").strip()
        if not text.startswith(prefix):
            return None
        target = text[len(prefix) :].strip()
        if not target or "\x00" in target:
            return None
        return (pointer.parent / target).resolve()
    except (OSError, RuntimeError, ValueError):  # fmt: skip
        return None


def _checkout_git_directories(roots: Iterable[str]) -> list[Path]:
    """Return the git directories of the checkouts at *roots*, resolved.

    A root's git directory is its ``.git`` directory or, when ``.git`` is a
    file, the directory that file points at (a separate git dir or a linked
    worktree). A linked worktree's common directory is included too.
    """
    found: list[Path] = []
    for root in roots:
        if not root:
            continue
        entry = Path(root) / ".git"
        try:
            git_dir = entry.resolve() if entry.is_dir() else _read_pointer(entry, prefix="gitdir:")
        except (OSError, RuntimeError):  # fmt: skip
            continue
        if git_dir is None:
            continue
        found.append(git_dir)
        common = _read_pointer(git_dir / "commondir")
        if common is not None:
            found.append(common)
    return found


def _is_git_dir_credential_file(relative: Sequence[str]) -> bool:
    """Whether *relative* (casefolded parts under a git directory) is credential material.

    True for ``config``, ``config.worktree`` and ``credentials`` directly in
    the git directory and anywhere under its ``modules/`` or ``worktrees/``
    subtree, where nested git directories live.
    """
    if not relative or relative[-1] not in _GIT_DIR_CREDENTIAL_FILES:
        return False
    return len(relative) == 1 or relative[0] in _GIT_DIR_NESTING_SUBTREES


def _names_git_credential_file(resolved: Path, git_dirs: Sequence[Path]) -> bool:
    parts = _casefold_parts(resolved)
    if not parts:
        return False
    if _CREDENTIAL_STORE_NAME_RE.fullmatch(parts[-1]) is not None:
        return True
    if parts[-1] not in _GIT_DIR_CREDENTIAL_FILES:
        return False
    if any(
        part == ".git" and _is_git_dir_credential_file(parts[index + 1 :])
        for index, part in enumerate(parts)
    ):
        return True
    for git_dir in git_dirs:
        git_dir_parts = _casefold_parts(git_dir)
        if parts[: len(git_dir_parts)] == git_dir_parts and _is_git_dir_credential_file(
            parts[len(git_dir_parts) :]
        ):
            return True
    return False


def names_git_directory(path: str, *, cwd: str, checkout_roots: Iterable[str] = ()) -> bool:
    """Whether *path* is a git directory, or a directory of nested git directories.

    The path is resolved against *cwd* first and must be an existing
    directory. True for any ``.git`` directory, for the git directory (and
    common directory) a ``.git`` file under *cwd* or any of *checkout_roots*
    points at, and for anything at or under the ``modules/`` or ``worktrees/``
    subtree of one of those, where the config files of nested git directories
    live. Other subdirectories (``refs``, ``objects``) are not included.
    """
    resolved = resolve_tool_path(path, base=cwd)
    if resolved is None:
        return False
    try:
        if not resolved.is_dir():
            return False
    except OSError:
        return False

    def _git_dir_or_nested(relative: Sequence[str]) -> bool:
        return not relative or relative[0] in _GIT_DIR_NESTING_SUBTREES

    parts = _casefold_parts(resolved)
    if any(
        part == ".git" and _git_dir_or_nested(parts[index + 1 :])
        for index, part in enumerate(parts)
    ):
        return True
    for git_dir in _checkout_git_directories(root for root in (cwd, *checkout_roots) if root):
        git_dir_parts = _casefold_parts(git_dir)
        if parts[: len(git_dir_parts)] == git_dir_parts and _git_dir_or_nested(
            parts[len(git_dir_parts) :]
        ):
            return True
    return False


def is_denied_credential_path(
    path: str,
    *,
    cwd: str,
    tmpdir: str = "",
    checkout_roots: Iterable[str] = (),
) -> bool:
    """Whether *path* names git credential material or the askpass tree.

    The path is resolved against *cwd* first. It is denied when its resolved
    location is ``config``, ``config.worktree`` or ``credentials`` of a git
    directory: any ``.git`` directory, a git directory nested under its
    ``modules/`` or ``worktrees/`` subtree, or the git directory (and common
    directory) a ``.git`` file under *cwd* or any of *checkout_roots* points
    at. Names are compared case-insensitively so a case-insensitive filesystem
    gives no second spelling. It is also denied when it is the same file as
    one of those in a registered git directory, is a credential store file
    (``.git-credentials``, ``git-credentials-*.config``), or sits inside the
    askpass credentials tree under *tmpdir*.
    """
    resolved = resolve_tool_path(path, base=cwd)
    if resolved is None:
        return False
    roots = [root for root in (cwd, *checkout_roots) if root]
    git_dirs = _checkout_git_directories(roots)
    if _names_git_credential_file(resolved, git_dirs):
        return True
    denied_rel = _denied_relative_paths()
    if any(_tail_matches(resolved, rel) for rel in denied_rel):
        return True
    for root in roots:
        for rel in denied_rel:
            if _same_file(resolved, Path(root) / rel):
                return True
    for git_dir in git_dirs:
        for name in _GIT_DIR_CREDENTIAL_FILES:
            if _same_file(resolved, git_dir / name):
                return True
    if tmpdir:
        try:
            askpass = _askpass_root(tmpdir).resolve()
        except OSError:
            return False
        if _is_under(resolved, askpass):
            return True
    return False


_GLOB_CHARS = frozenset("*?[")


def expand_operand(operand: str, *, base: str, include_hidden: bool = True) -> list[str]:
    """Return *operand* plus whatever a shell glob in it matches under *base*.

    With *include_hidden* (the default, the wider reading) a wildcard also
    matches names starting with a dot; without it the match follows the shell's
    default, where only a pattern that itself starts with a dot does.
    """
    if not _GLOB_CHARS.intersection(operand):
        return [operand]
    pattern = operand if os.path.isabs(operand) else os.path.join(base, operand)
    try:
        matches = glob.glob(pattern, include_hidden=include_hidden)
    except (OSError, ValueError):  # fmt: skip
        matches = []
    return [operand, *matches]


def confine_tool_path(
    value: str,
    *,
    base: str,
    tmpdir: str = "",
    checkout_roots: Sequence[str] = (),
    extra_roots: Sequence[str] = (),
) -> Path:
    """Resolve *value*, refuse credential material, and confine it to the workspace.

    The one rule for a tool that reads a caller-named file: resolve against
    *base*, refuse anything :func:`is_denied_credential_path` denies, then
    require the result to sit under an allowed workspace root (or one of
    *extra_roots*, such as the session tmpdir).

    Raises:
        ToolPathError: when the path is credential material or out of bounds.
    """
    from mergecraft.utils.workspace import WorkspacePathError, confine_to_workspace

    if is_denied_credential_path(value, cwd=base, tmpdir=tmpdir, checkout_roots=checkout_roots):
        name = Path(value).name or value
        msg = f"'{name}' is credential material and is not available to tools"
        raise ToolPathError(msg)
    try:
        return confine_to_workspace(value, base=base, extra_roots=extra_roots)
    except WorkspacePathError as exc:
        raise ToolPathError(str(exc)) from exc


def checkout_identity_paths(roots: Iterable[str]) -> tuple[set[Path], set[Path]]:
    """Return the resolved work-tree roots and git dirs of registered checkouts.

    A root's git dir is its ``.git`` entry and, when git can resolve one, the
    directory ``rev-parse --absolute-git-dir`` names (a linked worktree keeps
    it outside the tree).
    """
    from mergecraft.utils.git_hardening import absolute_git_dir

    work_trees: set[Path] = set()
    git_dirs: set[Path] = set()
    root_list = [root for root in roots if root]
    for root in root_list:
        with suppress(OSError):
            resolved = Path(root).resolve()
            work_trees.add(resolved)
            git_dirs.add((resolved / ".git").resolve())
        found = absolute_git_dir(root, safe_directories=root_list)
        if found is not None:
            git_dirs.add(found)
    return work_trees, git_dirs


def resolve_confined_path(
    root: str | Path,
    untrusted_path: str,
    *,
    changed_paths: frozenset[str] | None = None,
    allow_absolute: bool = False,
    allow_internal_symlinks: bool = True,
    require_file: bool = True,
) -> str:
    """Resolve ``untrusted_path`` inside ``root`` or raise ``ValueError``.

    Rejects absolute paths, traversal, NUL bytes, prefix collisions
    (``/repo`` vs ``/repo2``), symlinks that resolve outside ``root``, and
    (when provided) paths outside ``changed_paths``. Callers may explicitly
    allow absolute paths or missing/directory paths; symlinks always remain
    confined, and can additionally be refused at every path component.
    """
    if "\x00" in untrusted_path:
        msg = "path contains a NUL byte"
        raise ValueError(msg)
    if not allow_absolute and Path(untrusted_path).is_absolute():
        msg = "absolute paths are not allowed"
        raise ValueError(msg)

    repo_root = Path(root).resolve()
    unresolved = repo_root / untrusted_path
    candidate = unresolved.resolve()
    if not _is_under_root(candidate, repo_root):
        msg = f"path {untrusted_path!r} escapes the repository root"
        raise ValueError(msg)
    if not allow_internal_symlinks:
        try:
            parts = unresolved.relative_to(repo_root).parts
        except ValueError as exc:
            msg = f"path {untrusted_path!r} escapes the repository root"
            raise ValueError(msg) from exc
        current = repo_root
        for part in parts:
            current = current / part
            if current.is_symlink():
                msg = f"path {untrusted_path!r} is a symlink"
                raise ValueError(msg)
    if require_file and not candidate.is_file():
        msg = f"path {untrusted_path!r} is not a file in the checkout"
        raise ValueError(msg)

    relative = candidate.relative_to(repo_root).as_posix()
    if changed_paths is not None and relative not in changed_paths:
        msg = f"path {untrusted_path!r} is not in the changed-path set"
        raise ValueError(msg)
    return str(candidate)


def resolved_within_root(path: Path, root: Path) -> bool:
    """True when ``path``'s resolved location stays inside the resolved ``root``.

    The one reference-resolver rule shared by instruction discovery and the
    agent-security scanner: resolve (following every symlink), then require the
    result to sit under ``root``. A filename is not a location — a symlink whose
    target lives outside the repository is not an in-repo file, however its link
    is named. ``root`` must already be resolved. Any resolution failure counts as
    an escape.
    """
    try:
        resolve_confined_path(root, str(path.resolve()), allow_absolute=True, require_file=False)
    except (OSError, ValueError, RuntimeError):
        return False
    return True


def _is_under_root(candidate: Path, repo_root: Path) -> bool:
    try:
        candidate.relative_to(repo_root)
    except ValueError:
        return False
    return True


__all__ = [
    "ToolPathError",
    "checkout_identity_paths",
    "confine_tool_path",
    "expand_operand",
    "is_denied_credential_path",
    "names_git_directory",
    "resolve_confined_path",
    "resolve_tool_path",
    "resolved_within_root",
]
