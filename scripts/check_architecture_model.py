#!/usr/bin/env python3
"""Fail when the review pipeline changes without the LikeC4 model changing.

The model under ``model/`` is authored, not generated from source, so nothing
detects drift on its own. This check is the drift gate: a pull request that
changes ``src/mergecraft/`` must also touch ``model/``.

Usage:
    uv run python scripts/check_architecture_model.py <base-sha>
"""

from __future__ import annotations

import argparse
import subprocess
import sys

SOURCE_PREFIX = "src/mergecraft/"
MODEL_PREFIX = "model/"


def changed_files(base: str, head: str = "HEAD") -> list[str]:
    result = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", f"{base}...{head}"],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise SystemExit(
            "architecture-model check: cannot diff against "
            f"{base}: {result.stderr.strip()}"
        )
    return [line for line in result.stdout.splitlines() if line]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", help="base commit or ref to diff against")
    args = parser.parse_args(argv)

    if set(args.base) == {"0"}:
        print("architecture-model check: no base commit, skipping")
        return 0

    files = changed_files(args.base)
    source_changed = [f for f in files if f.startswith(SOURCE_PREFIX)]
    model_changed = [f for f in files if f.startswith(MODEL_PREFIX)]

    if source_changed and not model_changed:
        print(
            "architecture-model check: src/mergecraft/ changed but model/ did not.\n"
            "Update the LikeC4 model in the same change (model/README.md).\n"
            "Changed pipeline files:\n  " + "\n  ".join(source_changed)
        )
        return 1

    if model_changed:
        print(f"architecture-model check: model updated ({len(model_changed)} file(s))")
    else:
        print("architecture-model check: no pipeline change, nothing to update")
    return 0


if __name__ == "__main__":
    sys.exit(main())
