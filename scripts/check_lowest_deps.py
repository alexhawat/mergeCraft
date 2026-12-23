#!/usr/bin/env python3
"""Assert the lowest-direct resolution matches the declared dependency floors (D11).

Exports:
    parse_lower_bounds — Map each runtime distribution to its declared ``>=L``.
    pinned_direct_requirements — Exact ``name[extras]==L`` lines for direct runtime deps.
    mismatches — Return human-readable differences between expected and resolved.
    main — CLI entry; print the resolved set and exit 1 on any mismatch.
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from packaging.version import InvalidVersion, Version

REPO_ROOT = Path(__file__).resolve().parents[1]
_REQUIREMENT = re.compile(r"^(?P<name>[A-Za-z0-9._-]+)(?:\[[^\]]*\])?\s*(?P<spec>.*)$")
_LOWER = re.compile(r">=\s*([^,;\s]+)")


def _normalize(name: str) -> str:
    return name.lower().replace("_", "-").replace(".", "-")


def parse_lower_bounds(pyproject: Path) -> dict[str, str]:
    """Return ``{distribution: lower-bound version}`` from runtime dependencies."""
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    bounds: dict[str, str] = {}
    for requirement in data["project"]["dependencies"]:
        head = requirement.split(";", 1)[0].strip()
        match = _REQUIREMENT.match(head)
        if match is None:
            continue
        lower = _LOWER.search(match.group("spec").strip())
        if lower is not None:
            bounds[_normalize(match.group("name"))] = lower.group(1)
    return bounds


def pinned_direct_requirements(pyproject: Path) -> list[str]:
    """Return exact ``name[extras]==L`` lines for the direct runtime dependencies."""
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    pinned: list[str] = []
    for requirement in data["project"]["dependencies"]:
        head = requirement.split(";", 1)[0].strip()
        match = _REQUIREMENT.match(head)
        if match is None:
            continue
        lower = _LOWER.search(match.group("spec").strip())
        if lower is None:
            continue
        line = head[: match.start("spec")].strip()
        pinned.append(f"{line}=={lower.group(1)}")
    return pinned


def mismatches(expected: dict[str, str], actual: dict[str, str]) -> list[str]:
    """Return each declared floor whose resolved version differs."""
    problems: list[str] = []
    for name, lower in sorted(expected.items()):
        found = actual.get(name)
        if found is None:
            problems.append(f"{name}: not installed (lower bound {lower})")
            continue
        try:
            same = Version(found) == Version(lower)
        except InvalidVersion:
            same = found == lower
        if not same:
            problems.append(f"{name}: resolved {found} != lower bound {lower}")
    return problems


def main(argv: list[str] | None = None) -> int:
    """Print the resolved runtime set and exit 1 if any dependency moved off its floor."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pyproject", type=Path, default=REPO_ROOT / "pyproject.toml")
    parser.add_argument(
        "--write-direct",
        type=Path,
        help="write exact name[extras]==lower-bound lines for direct runtime deps",
    )
    args = parser.parse_args(argv)
    if args.write_direct is not None:
        lines = pinned_direct_requirements(args.pyproject)
        args.write_direct.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return 0
    bounds = parse_lower_bounds(args.pyproject)
    actual: dict[str, str] = {}
    for name in bounds:
        try:
            actual[name] = version(name)
        except PackageNotFoundError:
            continue
    print(
        "resolved runtime dependencies: "
        + ", ".join(f"{name}=={actual.get(name, 'MISSING')}" for name in sorted(bounds))
    )
    problems = mismatches(bounds, actual)
    for problem in problems:
        print(f"check-lowest-deps: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
