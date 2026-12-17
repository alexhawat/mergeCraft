#!/usr/bin/env python3
"""Refuse a release wheel whose build stamp is dirty or missing (D4).

The build hook stamps ``mergecraft/_build_metadata.py`` with the full commit
SHA and ``__dirty__``. A wheel built from a tree with modified tracked files or
untracked non-ignored files marks ``__dirty__ = True``; this guard reads the
stamp straight from the wheel archive so the release workflow cannot publish
it. A missing stamp or an unreadable stamp is refused as well.

Exports:
    check_wheel — Return the reasons a wheel is refused (empty when clean).
    main — CLI entry; exit 0 for a clean stamp, 1 for dirty or missing.
"""

from __future__ import annotations

import argparse
import ast
import sys
import zipfile
from pathlib import Path

_STAMP_MEMBER = "mergecraft/_build_metadata.py"


def _stamp_values(text: str) -> dict[str, object]:
    tree = ast.parse(text)
    values: dict[str, object] = {}
    for node in tree.body:
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.value is not None
        ):
            try:
                values[node.target.id] = ast.literal_eval(node.value)
            except (ValueError, SyntaxError):
                continue
    return values


def check_wheel(wheel: Path) -> list[str]:
    """Return the reasons *wheel* is refused; an empty list means clean."""
    errors: list[str] = []
    try:
        with zipfile.ZipFile(wheel) as archive:
            names = set(archive.namelist())
            if _STAMP_MEMBER not in names:
                return [f"{wheel.name}: missing {_STAMP_MEMBER} build stamp"]
            text = archive.read(_STAMP_MEMBER).decode("utf-8")
    except (OSError, zipfile.BadZipFile, UnicodeDecodeError) as exc:
        return [f"{wheel.name}: cannot read build stamp ({exc})"]
    try:
        values = _stamp_values(text)
    except SyntaxError as exc:
        return [f"{wheel.name}: invalid build stamp ({exc})"]
    commit = values.get("__commit__")
    dirty = values.get("__dirty__")
    if not isinstance(commit, str) or not commit.strip():
        errors.append(f"{wheel.name}: missing __commit__ in build stamp")
    if not isinstance(dirty, bool):
        errors.append(f"{wheel.name}: missing __dirty__ in build stamp")
    elif dirty:
        errors.append(f"{wheel.name}: dirty build stamp (uncommitted changes at build time)")
    return errors


def main(argv: list[str] | None = None) -> int:
    """Exit 1 when any named wheel carries a dirty or missing stamp."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheels", nargs="+", type=Path, help="Wheel file(s) to inspect")
    args = parser.parse_args(argv)
    failed = False
    for wheel in args.wheels:
        errors = check_wheel(wheel)
        for error in errors:
            print(f"check-dist-clean: {error}", file=sys.stderr)
        failed = failed or bool(errors)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
