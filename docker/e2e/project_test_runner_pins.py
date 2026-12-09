#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Print the project's exact test-runner pins for an in-image ``uv pip install``.

``run_in_image_adversarial.sh`` and ``run_in_image_privilege.sh`` install a test
runner into the baked image venv. They take its version from here, read out of
the mounted checkout's ``pyproject.toml`` ``dev`` extra, so a Dependabot bump of
``pytest`` or ``pytest-asyncio`` reaches the image job without a second literal
to edit, and the image never runs a different pytest than unit CI.

Runs inside the Action image with its own interpreter: standard library only.

Usage:
    python docker/e2e/project_test_runner_pins.py [path/to/pyproject.toml]

Prints one line, ``pytest==X pytest-asyncio==Y``. Exits 1, printing nothing to
stdout, when either package is missing from the ``dev`` extra or is not pinned
with ``==``; the calling script then fails instead of installing an unpinned
runner.
"""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

RUNNER_PACKAGES = ("pytest", "pytest-asyncio")
_EXACT_PIN = re.compile(r"^\s*([A-Za-z0-9._-]+)\s*==\s*([A-Za-z0-9._+!-]+)\s*$")


def runner_pins(pyproject_text: str) -> list[str]:
    """Return ``["pytest==X", "pytest-asyncio==Y"]`` from the ``dev`` extra.

    Raises:
        ValueError: A runner package is absent or not pinned exactly.
    """
    data = tomllib.loads(pyproject_text)
    dev = data.get("project", {}).get("optional-dependencies", {}).get("dev", [])
    exact: dict[str, str] = {}
    for requirement in dev:
        match = _EXACT_PIN.match(str(requirement))
        if match:
            exact[match.group(1).lower()] = match.group(2)
    missing = [name for name in RUNNER_PACKAGES if name not in exact]
    if missing:
        msg = f"pyproject.toml dev extra has no exact `==` pin for: {', '.join(missing)}"
        raise ValueError(msg)
    return [f"{name}=={exact[name]}" for name in RUNNER_PACKAGES]


def main(argv: list[str]) -> int:
    path = Path(argv[1]) if len(argv) > 1 else Path("pyproject.toml")
    try:
        pins = runner_pins(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        print(f"project_test_runner_pins: {exc}", file=sys.stderr)
        return 1
    print(" ".join(pins))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
