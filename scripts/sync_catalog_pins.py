#!/usr/bin/env python3
"""Generate the catalog ``version:`` copies of the repo-native Python analyzers.

``typos``, ``vulture`` and ``bandit`` are ``runtime: repo-native`` analyzers with
no managed download (``provenance: {}``). At review time mergeCraft runs the
binary the reviewed repository provides and reports that binary's own version,
or skips the analyzer when there is none; the catalog ``version:`` field for
these three is a record of the release mergeCraft itself develops against, not
an input to any download, checksum or resolution.

The single source of that release is ``uv.lock``, which Dependabot moves. This
script copies the locked version into each manifest's ``version:`` line and
into the matching row of ``docs/dev/local-analyzers.md``. ``make catalog-pins``
writes the copies; ``make catalog-pins-check`` reports a stale one. The check is
deliberately not a required pull-request gate (a lock-only Dependabot bump must
pass CI unedited); ``.github/workflows/catalog-pins.yml`` runs it on ``main``
and keeps a tracking issue open while a copy is stale.

Module: scripts.sync_catalog_pins
Depends: argparse, re, sys, tomllib, dataclasses, pathlib

Exports:
    main — rewrite (default) or ``--check`` the generated copies.
    CatalogPin — one catalog manifest whose ``version:`` tracks a locked package.
    SYNCED_PINS — the manifests this script owns.
    PinSyncError — the lock, a manifest or the doc is not in the expected shape.
    StaleCopy — one generated file that differs from ``uv.lock``, with its rewrite.
    lock_versions — ``{package: version}`` for the requested packages in ``uv.lock``.
    plan_updates — every generated file whose copy differs from ``uv.lock``.
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Final

REPO_ROOT: Final = Path(__file__).resolve().parents[1]
CATALOG_DIR: Final = Path("src") / "mergecraft" / "analyzers" / "catalog"
UV_LOCK: Final = Path("uv.lock")
LOCAL_ANALYZERS_DOC: Final = Path("docs") / "dev" / "local-analyzers.md"

_MANIFEST_VERSION_RE: Final = re.compile(r'^version:[ \t]*"?([^"\s]*)"?[ \t]*$', re.MULTILINE)


@dataclass(frozen=True, slots=True)
class CatalogPin:
    """One catalog manifest whose ``version:`` is a copy of a ``uv.lock`` package.

    ``doc_row`` names whether ``docs/dev/local-analyzers.md`` lists the tool in
    its ``| `<id>` | `<version>` |`` table; when it does, that cell is generated
    too, and a missing row is an error rather than a silent skip.
    """

    manifest_id: str
    package: str
    doc_row: bool


SYNCED_PINS: Final[tuple[CatalogPin, ...]] = (
    CatalogPin(manifest_id="typos", package="typos", doc_row=True),
    CatalogPin(manifest_id="vulture", package="vulture", doc_row=True),
    CatalogPin(manifest_id="bandit", package="bandit", doc_row=False),
)


class PinSyncError(Exception):
    """A source or generated file is not in the shape this script rewrites."""


def lock_versions(lock_text: str, packages: tuple[str, ...]) -> dict[str, str]:
    """Return ``{package: version}`` from ``uv.lock`` text for each of *packages*.

    Args:
        lock_text: The contents of ``uv.lock``.
        packages: Normalised package names to look up.

    Returns:
        The single locked version of each package.

    Raises:
        PinSyncError: A package is absent, or locked at more than one version
            (a forked resolution has no single version to copy).
    """
    data = tomllib.loads(lock_text)
    found: dict[str, set[str]] = {name: set() for name in packages}
    for entry in data.get("package") or []:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        version = entry.get("version")
        if name in found and isinstance(version, str):
            found[name].add(version)
    versions: dict[str, str] = {}
    for name, seen in found.items():
        if not seen:
            msg = f"uv.lock has no package {name!r}"
            raise PinSyncError(msg)
        if len(seen) > 1:
            msg = f"uv.lock locks {name!r} at more than one version: {sorted(seen)}"
            raise PinSyncError(msg)
        versions[name] = seen.pop()
    return versions


@dataclass(frozen=True, slots=True)
class StaleCopy:
    """A generated file whose copy differs from ``uv.lock``, and its rewrite."""

    path: Path
    text: str
    changes: tuple[str, ...]


def _render_manifest(text: str, *, path: Path, version: str) -> tuple[str, str]:
    matches = list(_MANIFEST_VERSION_RE.finditer(text))
    if len(matches) != 1:
        msg = f"{path}: expected exactly one top-level `version:` line, found {len(matches)}"
        raise PinSyncError(msg)
    match = matches[0]
    rendered = text[: match.start()] + f'version: "{version}"' + text[match.end() :]
    return rendered, match.group(1)


def _doc_row_re(manifest_id: str) -> re.Pattern[str]:
    return re.compile(rf"^(\|\s*`{re.escape(manifest_id)}`\s*\|\s*`)([^`]*)(`\s*\|)", re.MULTILINE)


def _render_doc(text: str, *, path: Path, versions: dict[str, str]) -> tuple[str, tuple[str, ...]]:
    rendered = text
    changes: list[str] = []
    for manifest_id, version in versions.items():
        row = _doc_row_re(manifest_id)
        found = list(row.finditer(rendered))
        if len(found) != 1:
            msg = f"{path}: expected one `{manifest_id}` table row, found {len(found)}"
            raise PinSyncError(msg)
        match = found[0]
        current = match.group(2)
        if current != version:
            changes.append(f"{manifest_id} {current!r} -> {version!r}")
        rendered = rendered[: match.start(2)] + version + rendered[match.end(2) :]
    return rendered, tuple(changes)


def plan_updates(root: Path, pins: tuple[CatalogPin, ...] = SYNCED_PINS) -> list[StaleCopy]:
    """Return every generated file whose copy differs from ``uv.lock``.

    Args:
        root: Repository root holding ``uv.lock``, the catalog and the doc.
        pins: The manifests to synchronise.

    Returns:
        One :class:`StaleCopy` per stale file (paths relative to *root*); empty
        when every copy matches ``uv.lock``.

    Raises:
        PinSyncError: See :func:`lock_versions`, or a file lacks the line or row
            this script owns.
    """
    locked = lock_versions(
        (root / UV_LOCK).read_text(encoding="utf-8"), tuple(pin.package for pin in pins)
    )
    stale: list[StaleCopy] = []
    for pin in pins:
        relative = CATALOG_DIR / f"{pin.manifest_id}.yaml"
        current = (root / relative).read_text(encoding="utf-8")
        version = locked[pin.package]
        rendered, was = _render_manifest(current, path=relative, version=version)
        if rendered != current:
            stale.append(StaleCopy(relative, rendered, (f"version {was!r} -> {version!r}",)))
    doc_versions = {pin.manifest_id: locked[pin.package] for pin in pins if pin.doc_row}
    if doc_versions:
        current = (root / LOCAL_ANALYZERS_DOC).read_text(encoding="utf-8")
        rendered, changes = _render_doc(current, path=LOCAL_ANALYZERS_DOC, versions=doc_versions)
        if rendered != current:
            stale.append(StaleCopy(LOCAL_ANALYZERS_DOC, rendered, changes))
    return stale


def main(argv: list[str] | None = None) -> int:
    """Rewrite (default) or ``--check`` the catalog and doc copies of the locked pins."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit non-zero when a generated copy differs from uv.lock; write nothing.",
    )
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    root: Path = args.root

    try:
        stale = plan_updates(root)
    except PinSyncError as exc:
        print(f"sync_catalog_pins: {exc}", file=sys.stderr)
        return 2

    if args.check:
        for copy in stale:
            print(f"stale {copy.path}: {'; '.join(copy.changes)} (uv.lock)", file=sys.stderr)
        if stale:
            print("run `make catalog-pins` to regenerate the copies from uv.lock", file=sys.stderr)
            return 1
        return 0

    for copy in stale:
        (root / copy.path).write_text(copy.text, encoding="utf-8")
        print(f"updated {copy.path}: {'; '.join(copy.changes)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
