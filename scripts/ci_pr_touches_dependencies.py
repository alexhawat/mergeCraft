#!/usr/bin/env python3
"""Decide whether a pull request changes a dependency input worth auditing.

`pip-audit` and `npm audit` read a live advisory database, so a dependency
advisory published between a green run and a merge used to turn a required
check red for a pull request that changed nothing. On `pull_request`, those two
audits now run only when the diff touches a dependency input; the required
`Verify (security audit …)` job keeps its name and still runs bandit, semgrep,
trufflehog and the waiver checks on every pull request.

The scheduled `security-sweep.yml` owns advisory freshness. Every other event
(`push`, `merge_group`, `workflow_dispatch`) has no trusted diff to scope
against and reports ``deps=true``; a diff that cannot be read does the same.

Usage: ``ci_pr_touches_dependencies.py --event EVENT --base BRANCH`` writes
``deps=true|false`` to ``$GITHUB_OUTPUT`` and prints it. Exit status is always 0.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys

# Repo-relative POSIX paths whose change can change an installed dependency set.
DEPENDENCY_PATHS: frozenset[str] = frozenset(
    {
        "uv.lock",
        "pyproject.toml",
        "docker/agent-clis/package.json",
        "docker/agent-clis/package-lock.json",
        "scripts/package.json",
        "scripts/package-lock.json",
        ".github/scanner-waivers.toml",
        "Makefile",
        ".github/workflows/ci.yml",
        "scripts/ci_pr_touches_dependencies.py",
    }
)


def touches_dependency_inputs(paths: list[str]) -> bool:
    """True when any path is a dependency input."""
    normalized = {_normalize(path) for path in paths}
    return bool(normalized & DEPENDENCY_PATHS)


def _normalize(path: str) -> str:
    return path.replace("\\", "/").removeprefix("./")


def _changed_files(base: str) -> list[str] | None:
    """Return the PR's changed paths (both sides of a rename), or None if unreadable."""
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
            # ``M\tpath`` or ``R100\told\tnew``; both sides of a rename count.
            paths.extend(field for field in fields[1:] if field)
        return [_normalize(path) for path in paths]
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event", default="")
    parser.add_argument("--base", default="main")
    args = parser.parse_args()

    deps = True
    if args.event == "pull_request":
        changed = _changed_files(args.base)
        deps = True if changed is None else touches_dependency_inputs(changed)
    value = "true" if deps else "false"
    output = os.environ.get("GITHUB_OUTPUT", "")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"deps={value}\n")
    print(f"deps={value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
