#!/usr/bin/env python3
"""Print a planted fixture patch from a local checkout of its public upstream."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from mergecraft.utils.git_hardening import git_argv

_CASES = Path(__file__).resolve().parents[1] / "evals/fixtures/languages/cases.json"


def main() -> int:
    cases = {row["id"]: row for row in json.loads(_CASES.read_text(encoding="utf-8"))}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=sorted(cases))
    parser.add_argument("--checkout", type=Path, required=True)
    args = parser.parse_args()
    case = cases[args.case]
    rev, parent = case["revision"], case["parent"]
    actual = subprocess.check_output(
        git_argv(["rev-parse", "--verify", f"{rev}^1"]), cwd=args.checkout, text=True
    ).strip()
    if actual != parent:
        parser.error("the checkout must contain the pinned revision and its first parent")
    patch = subprocess.check_output(
        git_argv(
            [
                "--literal-pathspecs",
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--binary",
                "--no-renames",
                rev,
                parent,
                "--",
                *case["paths"],
            ]
        ),
        cwd=args.checkout,
    )
    if not patch:
        parser.error("pinned fixture paths produced an empty patch")
    sys.stdout.buffer.write(patch)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
