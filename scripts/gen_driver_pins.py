#!/usr/bin/env python3
"""Generate the driver-version column of the TRACING.md driver table (D12).

The table sits between ``<!-- BEGIN:driver-pins -->`` and ``<!-- END:driver-pins -->``.
The pinned versions come from ``docker/agent-clis/package.json`` so the docs
cannot drift from the image's agent CLIs.

Exports:
    render_driver_pins — Return the updated TRACING document text.
    main — Regenerate the table block (default) or check it (``--check``).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
TRACING_PATH = REPO_ROOT / "docs" / "TRACING.md"
PACKAGE_JSON_PATH = REPO_ROOT / "docker" / "agent-clis" / "package.json"
BEGIN_MARKER = "<!-- BEGIN:driver-pins -->"
END_MARKER = "<!-- END:driver-pins -->"

# driver row -> (display label, npm package in package.json)
_DRIVERS: dict[str, tuple[str, str]] = {
    "claude": ("Claude Code", "@anthropic-ai/claude-code"),
    "codex": ("codex-cli", "@openai/codex"),
    "gemini": ("gemini-cli", "@google/gemini-cli"),
    "opencode": ("@opencode/cli", "@opencode/cli"),
}
_CELL_DRIVER = re.compile(r"^\s*`([a-z]+)`\s*$")


def _pinned_versions(package_json: Path) -> dict[str, str]:
    data: dict[str, Any] = json.loads(package_json.read_text(encoding="utf-8"))
    dependencies = data.get("dependencies") or {}
    return {driver: str(dependencies[package]) for driver, (_, package) in _DRIVERS.items()}


def render_driver_pins(text: str, package_json: Path = PACKAGE_JSON_PATH) -> str:
    """Return *text* with the driver-pins block's version cells synced."""
    if BEGIN_MARKER not in text or END_MARKER not in text:
        msg = "docs/TRACING.md is missing the driver-pins markers"
        raise ValueError(msg)
    versions = _pinned_versions(package_json)
    start = text.index(BEGIN_MARKER)
    end = text.index(END_MARKER, start) + len(END_MARKER)
    block = text[start:end]
    lines = block.splitlines(keepends=True)
    updated_lines: list[str] = []
    for line in lines:
        cells = line.split("|")
        if len(cells) >= 3:
            match = _CELL_DRIVER.match(cells[1])
            if match is not None and match.group(1) in versions:
                driver = match.group(1)
                label, _package = _DRIVERS[driver]
                cells[2] = f" {label} {versions[driver]} "
                line = "|".join(cells)
        updated_lines.append(line)
    updated_block = "".join(updated_lines)
    return text[:start] + updated_block + text[end:]


def main(argv: list[str] | None = None) -> int:
    """Regenerate or check the driver-pins block."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Fail when the block drifts.")
    parser.add_argument("--tracing", type=Path, default=TRACING_PATH)
    parser.add_argument("--package-json", type=Path, default=PACKAGE_JSON_PATH)
    args = parser.parse_args(argv)
    current = args.tracing.read_text(encoding="utf-8")
    updated = render_driver_pins(current, args.package_json)
    if args.check:
        if updated != current:
            print(
                "scripts/gen_driver_pins.py: docs/TRACING.md driver-pins block drifted "
                "(run: make docs)",
                file=sys.stderr,
            )
            return 1
        print("driver pins match docker/agent-clis/package.json")
        return 0
    if updated != current:
        args.tracing.write_text(updated, encoding="utf-8")
        print(f"wrote {args.tracing.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
