#!/usr/bin/env python3
"""Decide whether a pull request should run the analyzers image security scan.

The analyzers image build is expensive (~12 minutes). On ``pull_request`` this
job runs only when the diff can change that image or its dependencies. Every
other event has no trusted diff to scope against and reports ``analyzers=true``.

Usage: ``ci_pr_touches_analyzer_image.py --event EVENT --base BRANCH`` writes
``analyzers=true|false`` to ``$GITHUB_OUTPUT`` and prints it. Exit status is always 0.
"""

from __future__ import annotations

import argparse
import os
import subprocess

# Repo-relative POSIX paths whose change can affect the analyzers image build.
_ANALYZER_IMAGE_PATHS: frozenset[str] = frozenset(
    {
        "docker/Dockerfile.analyzers",
        "docker/Dockerfile",
        ".dockerignore",
        "uv.lock",
        "pyproject.toml",
        "Makefile",
        "scripts/package.json",
        "scripts/package-lock.json",
        "scripts/hatch_build.py",
        ".github/workflows/ci.yml",
        ".github/workflows/image-security.yml",
        "scripts/ci_pr_touches_analyzer_image.py",
    }
)

_ANALYZER_PREFIXES: tuple[str, ...] = (
    "src/mergecraft/analyzers/",
    "docker/",
)


def _normalize(path: str) -> str:
    return path.replace("\\", "/").removeprefix("./")


def touches_analyzer_image(paths: list[str]) -> bool:
    """True when any path can change the analyzers Action image."""
    normalized = {_normalize(path) for path in paths}
    if normalized & _ANALYZER_IMAGE_PATHS:
        return True
    return any(path.startswith(_ANALYZER_PREFIXES) for path in normalized)


def _changed_files(base: str) -> list[str] | None:
    for ref in (f"origin/{base}...HEAD", f"{base}...HEAD"):
        result = subprocess.run(
            ["git", "diff", "--name-status", "-M", ref],
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            continue
        paths: list[str] = []
        for line in result.stdout.splitlines():
            fields = line.split("\t")
            paths.extend(field for field in fields[1:] if field)
        return [_normalize(path) for path in paths]
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event", default="")
    parser.add_argument("--base", default="main")
    args = parser.parse_args()

    analyzers = True
    if args.event == "pull_request":
        changed = _changed_files(args.base)
        analyzers = True if changed is None else touches_analyzer_image(changed)

    output = f"analyzers={'true' if analyzers else 'false'}"
    print(output)
    github_output = os.environ.get("GITHUB_OUTPUT")
    if github_output:
        with open(github_output, "a", encoding="utf-8") as handle:
            handle.write(output + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
