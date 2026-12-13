"""Make sure a written credential file is invisible to git (§C1; D3).

``write_env_value`` refuses a *tracked* ``.env`` but, before this module, never
checked that git *ignores* an untracked one. A file written at the repository
root with no rule would be added by ``git add -A`` and published with the next
push, and a review would read it back as source.

:func:`ensure_git_ignored` fails closed: when the file still cannot be hidden,
it raises :class:`NotIgnoredError` instead of letting the caller write a
credential into a checkable path.
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

from loguru import logger

from mergecraft.utils.git_hardening import git_argv

_CHECK_IGNORE_TIMEOUT_S = 15.0


class NotIgnoredError(RuntimeError):
    """Raised when a credential file cannot be made invisible to git."""


class UnsafeIgnoreFileError(NotIgnoredError):
    """Raised when the ``.gitignore`` to append to is a link or not a regular file.

    The message names only the relative path: a link's target is the cloned
    repository's choice and is never printed.
    """


def _refuse_unsafe_gitignore(gitignore: Path) -> None:
    """Raise unless ``gitignore`` is absent or a regular file (checked without following links)."""
    try:
        info = os.lstat(gitignore)
    except FileNotFoundError:
        return
    except OSError as exc:
        msg = f"cannot inspect `.gitignore` ({type(exc).__name__}); nothing was written"
        raise UnsafeIgnoreFileError(msg) from exc
    if stat.S_ISREG(info.st_mode):
        return
    kind = "a symbolic link" if stat.S_ISLNK(info.st_mode) else "not a regular file"
    msg = (
        f"`.gitignore` at the repository root is {kind}, so no ignore rule is "
        "written through it; nothing was written"
    )
    raise UnsafeIgnoreFileError(msg)


def _run_git(
    args: list[str],
    *,
    cwd: Path,
    timeout_s: float = _CHECK_IGNORE_TIMEOUT_S,
) -> subprocess.CompletedProcess[str]:
    """Run one bounded ``git`` command and return the completed process."""
    return subprocess.run(
        git_argv(args),
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout_s,
    )


def _git_root(path: Path) -> Path | None:
    """Return the work-tree root above *path*, ``None`` only outside a repo.

    ``git_repo_root`` folds "not a repository", "git is unavailable" and "the
    probe failed" into ``None``. The credential writer must treat those
    differently: only the first is a no-op; the others are an ignore rule it
    cannot confirm and therefore a refusal.
    """
    try:
        result = _run_git(["rev-parse", "--show-toplevel"], cwd=path)
    except (OSError, subprocess.SubprocessError) as exc:
        msg = f"could not ask git for the repository root above {path}: {exc}"
        raise NotIgnoredError(msg) from exc
    if result.returncode == 0:
        top = result.stdout.strip()
        if not top:
            msg = f"git reported no work-tree root above {path}; cannot confirm the ignore rule"
            raise NotIgnoredError(msg)
        try:
            return Path(top).resolve()
        except OSError as exc:
            msg = f"could not resolve the repository root {top!r}: {exc}"
            raise NotIgnoredError(msg) from exc
    detail = (result.stderr or result.stdout or "").strip()
    if "not a git repository" in detail:
        return None
    msg = f"git could not resolve the repository root above {path} ({result.returncode}): {detail}"
    raise NotIgnoredError(msg)


def _is_ignored(root: Path, rel: str) -> bool:
    """Return whether *rel* is ignored; raise when git cannot say."""
    try:
        # ``check-ignore`` rejects ``--literal-pathspecs`` (and the ``:(literal)``
        # magic); ``--`` still ends option parsing, which is the property that
        # matters here: a credential path can never be read as an option.
        result = _run_git(
            ["check-ignore", "-q", "--no-index", "--", rel],
            cwd=root,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        msg = f"could not ask git whether {rel!r} is ignored: {exc}"
        raise NotIgnoredError(msg) from exc
    if result.returncode == 0:
        return True
    if result.returncode == 1:
        return False
    detail = (result.stderr or result.stdout or "").strip()
    msg = f"git check-ignore failed for {rel!r} ({result.returncode}): {detail}"
    raise NotIgnoredError(msg)


def _ignore_rule(rel: str) -> str:
    """Return the one rule to add: ``.env`` at the root, otherwise rooted."""
    return ".env" if rel == ".env" else f"/{rel}"


def ensure_git_ignored(path: Path) -> None:
    """Make ``path`` ignored by the repository that contains it, or raise.

    Outside a git work tree there is nothing to ignore, so the call is a no-op.
    A git that cannot answer (missing, timed out, unexpected failure) is not the
    same fact and is refused. Inside a work tree, an existing rule is left
    untouched; otherwise one rule is appended to the work-tree root's
    ``.gitignore`` and the answer re-checked.

    Args:
        path (Path): The credential file that is about to be written. It need
            not exist yet.

    Raises:
        NotIgnoredError: When git cannot ignore the file (a deeper negation, an
            unreadable or unwritable ``.gitignore``, a failing ``check-ignore``).
        UnsafeIgnoreFileError: When the rule would be appended to a
            ``.gitignore`` that is a symbolic link or not a regular file; the
            file is neither read nor written.
    """
    root = _git_root(path.parent)
    if root is None:
        return
    try:
        rel = path.resolve().relative_to(root.resolve()).as_posix()
    except (OSError, ValueError):
        # The named file is not inside the discovered work tree; there is no
        # ignore rule that would hide it.
        return
    if _is_ignored(root, rel):
        return

    gitignore = root / ".gitignore"
    _refuse_unsafe_gitignore(gitignore)
    rule = _ignore_rule(rel)
    try:
        existing = gitignore.read_text(encoding="utf-8") if gitignore.is_file() else ""
    except (OSError, UnicodeDecodeError) as exc:
        msg = f"cannot read {gitignore} to ignore {rel!r}: {exc}"
        raise NotIgnoredError(msg) from exc
    suffix = "\n" if existing and not existing.endswith("\n") else ""
    try:
        gitignore.write_text(existing + suffix + rule + "\n", encoding="utf-8")
    except OSError as exc:
        msg = f"cannot write {gitignore} to ignore {rel!r}: {exc}"
        raise NotIgnoredError(msg) from exc
    logger.info("added {!r} to {} so the credential file stays ignored", rule, gitignore)

    if not _is_ignored(root, rel):
        msg = (
            f"{rel!r} is still not ignored by git after adding {rule!r} to "
            f"{gitignore}; add it to `.gitignore` or point MERGECRAFT_ENV at a "
            "file outside the repository"
        )
        raise NotIgnoredError(msg)


__all__ = ["NotIgnoredError", "UnsafeIgnoreFileError", "ensure_git_ignored"]
