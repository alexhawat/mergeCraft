#!/usr/bin/env python3
"""Decide whether a diff touches the approval gate a blocking mutation run scores.

The blocking `Mutation (approval gate py3.14)` job runs the approval-gate test
packages against every sampled mutant. That is affordable on a pull request
that changes the gate or the tests that pin it, and wasteful everywhere else,
so this classifier scopes it. A push, a merge group and a dispatch have no
trusted diff and always run; a diff that cannot be read does the same.
`ci.yml` reads this file from the base blob, so a pull request that edits it
cannot classify itself out.

Usage: ``ci_touches_mutation_gate.py --event EVENT --base BRANCH`` writes
``run=true|false`` to ``$GITHUB_OUTPUT`` and prints it. Exit status is always 0.
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import subprocess
import sys

# fnmatch patterns over repo-relative POSIX paths (``*`` crosses ``/``).
GATE_PATTERNS: tuple[str, ...] = (
    "src/mergecraft/agents/gates.py",
    # The gate's mapped test packages (scripts/mutation_modules.toml).
    "tests/agents/*",
    "tests/evidence/*",
    "scripts/mutate_decision_modules.py",
    "scripts/mutation_modules.toml",
    "scripts/ci_touches_mutation_gate.py",
)


def touches_gate(paths: list[str]) -> bool:
    """True when any path is covered by the approval-gate mutation run."""
    if not paths:
        return False
    for path in paths:
        normalized = path.replace("\\", "/").removeprefix("./")
        if any(fnmatch.fnmatchcase(normalized, pattern) for pattern in GATE_PATTERNS):
            return True
    return False


def _changed_files(base: str) -> list[str] | None:
    for ref in (f"origin/{base}...HEAD", f"{base}...HEAD"):
        result = subprocess.run(
            ["git", "diff", "--name-only", ref], check=False, capture_output=True, text=True
        )
        if result.returncode == 0:
            return [line.strip() for line in result.stdout.splitlines() if line.strip()]
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event", default="")
    parser.add_argument("--base", default="main")
    args = parser.parse_args()

    run = True
    if args.event == "pull_request":
        changed = _changed_files(args.base)
        run = True if changed is None else touches_gate(changed)
    value = "true" if run else "false"
    output = os.environ.get("GITHUB_OUTPUT", "")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"run={value}\n")
    print(value)
    return 0


if __name__ == "__main__":
    sys.exit(main())
