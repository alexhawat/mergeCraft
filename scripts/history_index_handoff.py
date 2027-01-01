"""Hand the restored review history index from a job without secrets to one with them.

``seal`` runs in the job that unpacked the cache. It checks the index and copies a
usable one, with its SHA-256, to where the workflow uploads it. ``accept`` runs in
the job that holds credentials, before that job touches pull request content. It
takes the file only when the digest matches, and never opens it with SQLite.

The digest proves that the file is the one ``seal`` copied. It proves nothing about
the job that ran ``seal``: a cache archive can write anywhere on that runner, so a
hostile one could choose the file, the status and the digest. Every reader must
therefore still check the index itself, as ``mergecraft.history.precedent`` does.

Neither command fails on a bad or missing index: the outcome is the ``status`` output
(``valid``, ``absent`` or ``rejected``) and one line in the job summary.

Module: scripts.history_index_handoff
Depends: stdlib only; ``seal`` imports mergecraft.history

Exports:
    seal — Check the restored index and copy a usable one for upload.
    accept — Take the uploaded index if it is the one that was sealed.
    main — CLI entry.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import stat
import sys
from pathlib import Path
from typing import BinaryIO, Final

INDEX_NAME: Final = "index.sqlite3"
# The artifact is the bare file, not an archive, so its name is the artifact's name.
ARTIFACT_NAME: Final = "mergecraft-history-index.sqlite3"
HANDOFF_DIR: Final = "history-handoff"
# The same limits as mergecraft.history.validate; ``accept`` runs without the package.
MAX_INDEX_BYTES: Final = 200 * 1024 * 1024
SQLITE_HEADER: Final = b"SQLite format 3\x00"
_RECOVERY_SUFFIXES: Final = ("-journal", "-wal", "-shm")
_CHUNK: Final = 1024 * 1024


class RefusedError(Exception):
    """The file is not used; the message is fixed text, safe to print."""


def _runner_temp() -> Path:
    return Path(os.environ["RUNNER_TEMP"])


def _index_path() -> Path:
    return _runner_temp() / "mergecraft" / "history" / INDEX_NAME


def _handoff_path() -> Path:
    return _runner_temp() / HANDOFF_DIR / ARTIFACT_NAME


def _copy(source: Path, target: Path, *, mode: int) -> str:
    """Copy a bounded regular file to a new ``target`` and return its SHA-256."""
    try:
        # O_NONBLOCK: opening a named pipe must not wait for a writer.
        descriptor = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as err:
        msg = "it is missing or is not an ordinary file"
        raise RefusedError(msg) from err
    with os.fdopen(descriptor, "rb") as reader:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            msg = "it is missing or is not an ordinary file"
            raise RefusedError(msg)
        target.parent.mkdir(parents=True, exist_ok=True)
        created = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(created, "wb") as writer:
                digest = _pump(reader, writer)
            target.chmod(mode)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
    return digest


def _pump(reader: BinaryIO, writer: BinaryIO) -> str:
    """Copy at most ``MAX_INDEX_BYTES`` of an SQLite file and return the SHA-256."""
    digest = hashlib.sha256()
    chunk = reader.read(_CHUNK)
    if not chunk.startswith(SQLITE_HEADER):
        msg = "it is not an SQLite file"
        raise RefusedError(msg)
    size = 0
    while chunk:
        size += len(chunk)
        if size > MAX_INDEX_BYTES:
            msg = "it is too large"
            raise RefusedError(msg)
        digest.update(chunk)
        writer.write(chunk)
        chunk = reader.read(_CHUNK)
    return digest.hexdigest()


def _clear(path: Path) -> None:
    """Remove ``path`` and what SQLite would replay into it."""
    for name in (path.name, *(path.name + suffix for suffix in _RECOVERY_SUFFIXES)):
        path.with_name(name).unlink(missing_ok=True)


def seal(repository: str) -> tuple[str, str, str]:
    """Check the restored index and copy a usable one to the upload path.

    Args:
        repository (str): ``owner/name`` the index must describe.

    Returns:
        tuple[str, str, str]: Status, reason and SHA-256; the last is empty unless valid.
    """
    from mergecraft.history.validate import check_index

    handoff = _handoff_path()
    _clear(handoff)
    result = check_index(_index_path(), repository=repository)
    if result.status != "valid":
        return result.status, result.reason or "", ""
    return "valid", "", _copy(_index_path(), handoff, mode=0o600)


def accept(status: str, sha256: str, *, writable: bool = False) -> tuple[str, str]:
    """Put the downloaded index in place if it is the one that was sealed.

    Args:
        status (str): What ``seal`` reported; empty when that job did not run or failed.
        sha256 (str): The digest ``seal`` reported.
        writable (bool, optional): Let the owner write to the result. Defaults to False.

    Returns:
        tuple[str, str]: Status and reason. Unless it is ``valid``, no index is in place.
    """
    index = _index_path()
    _clear(index)
    if status == "absent":
        return "absent", ""
    if status == "":
        return "absent", "it was not restored"
    if status != "valid":
        return "rejected", "it did not pass the check"
    if re.fullmatch(r"[0-9a-f]{64}", sha256) is None:
        return "rejected", "its digest is missing"
    if _copy(_handoff_path(), index, mode=0o600 if writable else 0o444) != sha256:
        index.unlink()
        return "rejected", "its digest does not match"
    return "valid", ""


def _report(status: str, reason: str, sha256: str | None) -> None:
    """Write the step outputs and the summary line."""
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as handle:
        handle.write(f"status={status}\n")
        if sha256 is not None:
            handle.write(f"sha256={sha256}\n")
    detail = f" ({reason})" if reason else ""
    line = f"Review history index: {status}{detail}"
    if status != "valid":
        line += ". This job continues without history."
    print(line)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as handle:
        handle.write(f"- {line}\n")


def main(argv: list[str] | None = None) -> int:
    """Run one command. A history problem is an outcome, not a failure.

    Args:
        argv (list[str] | None, optional): Arguments without the program name.

    Returns:
        int: Always 0 once the outcome is written.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("seal", help="check the restored index and copy it for upload")
    accepting = commands.add_parser("accept", help="take the uploaded index if it is intact")
    accepting.add_argument("--writable", action="store_true", help="for the job that updates it")
    args = parser.parse_args(argv)

    sha256 = ""
    try:
        if args.command == "seal":
            status, reason, sha256 = seal(os.environ["GITHUB_REPOSITORY"])
        else:
            status, reason = accept(
                os.environ.get("HISTORY_STATUS", ""),
                os.environ.get("HISTORY_SHA256", ""),
                writable=args.writable,
            )
    except RefusedError as err:
        status, reason = "rejected", str(err)
    except Exception as err:  # the type only: a message could repeat text from the file
        print(f"{args.command} failed: {type(err).__name__}", file=sys.stderr)
        status, reason = "rejected", "it could not be checked"
    _report(status, reason, sha256 if args.command == "seal" else None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
