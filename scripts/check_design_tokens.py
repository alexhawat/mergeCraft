#!/usr/bin/env python3
"""Fail when the design tokens in `app.css` drift from the taste canvas.

The friend UI is plain CSS with one token block per theme. `taste/friend/index.html`
records the same palette as a canvas an agent can read and lift. Nothing keeps the
two in step on its own, so this check is the drift gate:

* both themes in `app.css` must define the same tokens;
* every `var(--token)` without a fallback must resolve;
* every canvas token (`--taste-*`) must exist in `app.css` with the same value, in
  the matching theme.

The canvas is derived from `app.css`, not the other way round: change the UI, then
refresh the canvas (`taste/friend/README.md`).

Usage:
    python3 scripts/check_design_tokens.py [--root PATH]
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

DEFAULT_ROOT = Path(__file__).resolve().parents[1]
THEME_CSS = Path("src/mergecraft/friend/static/app.css")
CANVAS_HTML = Path("taste/friend/index.html")
DARK_MEDIA = "@media (prefers-color-scheme: dark)"
CANVAS_DARK = '[data-taste="dark"]'
CANVAS_PREFIX = "--taste-"

_VAR_DECL = re.compile(r"(--[a-z0-9-]+)\s*:\s*([^;{}]+);")
_VAR_USE = re.compile(r"var\(\s*(--[a-z0-9-]+)\s*(,[^)]*)?\)")


def _block(text: str, opener: str, start: int = 0) -> str:
    """Return the brace-balanced body that follows ``opener``."""
    index = text.find(opener, start)
    if index == -1:
        msg = f"missing block: {opener!r}"
        raise ValueError(msg)
    open_brace = text.find("{", index + len(opener))
    if open_brace == -1:
        msg = f"missing '{{' after {opener!r}"
        raise ValueError(msg)
    depth = 0
    for position in range(open_brace, len(text)):
        char = text[position]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[open_brace + 1 : position]
    msg = f"unbalanced braces after {opener!r}"
    raise ValueError(msg)


def _declarations(block: str) -> dict[str, str]:
    return {name: " ".join(value.split()) for name, value in _VAR_DECL.findall(block)}


def theme_tokens(css: str) -> tuple[dict[str, str], dict[str, str]]:
    """Return the light and dark token maps of an app stylesheet."""
    light = _declarations(_block(css, ":root"))
    dark_media = _block(css, DARK_MEDIA)
    dark = _declarations(_block(dark_media, ":root"))
    return light, dark


def _all_blocks(text: str, opener: str) -> list[str]:
    """Return every brace-balanced body that follows ``opener``."""
    bodies: list[str] = []
    start = 0
    while True:
        index = text.find(opener, start)
        if index == -1:
            return bodies
        body = _block(text, opener, index)
        bodies.append(body)
        start = index + len(opener) + len(body) + 2


def canvas_tokens(html: str) -> tuple[dict[str, str], dict[str, str]]:
    """Return the light and dark token maps of a taste canvas."""
    light: dict[str, str] = {}
    for block in _all_blocks(html, ":root"):
        for name, value in _declarations(block).items():
            if name.startswith(CANVAS_PREFIX):
                light[name] = value
    dark = {
        name: value
        for name, value in _declarations(_block(html, CANVAS_DARK)).items()
        if name.startswith(CANVAS_PREFIX)
    }
    return light, dark


def _unresolved(css: str, defined: set[str]) -> list[str]:
    missing: set[str] = set()
    for match in _VAR_USE.finditer(css):
        name, fallback = match.group(1), match.group(2)
        if fallback is None and name not in defined:
            missing.add(name)
    return sorted(missing)


def _canvas_problems(canvas: dict[str, str], theme: dict[str, str], theme_name: str) -> list[str]:
    problems: list[str] = []
    for name, value in sorted(canvas.items()):
        role = name.removeprefix(CANVAS_PREFIX)
        expected = theme.get(f"--{role}")
        if expected is None:
            problems.append(f"canvas {theme_name}: {name} has no --{role} in app.css")
        elif expected != value:
            problems.append(
                f"canvas {theme_name}: {name} is {value}, app.css --{role} is {expected}"
            )
    for name in sorted(set(theme) - {f"--{n.removeprefix(CANVAS_PREFIX)}" for n in canvas}):
        problems.append(f"canvas {theme_name}: app.css defines {name} but the canvas does not")
    return problems


def check(root: Path = DEFAULT_ROOT) -> list[str]:
    """Return every drift problem found under ``root``; empty means clean."""
    css = (root / THEME_CSS).read_text(encoding="utf-8")
    html = (root / CANVAS_HTML).read_text(encoding="utf-8")

    light, dark = theme_tokens(css)
    canvas_light, canvas_dark = canvas_tokens(html)

    problems: list[str] = []
    if not light:
        problems.append(f"{THEME_CSS}: no tokens in :root")
    if not dark:
        problems.append(f"{THEME_CSS}: no tokens in the dark media block")
    for name in sorted(set(light) - set(dark)):
        problems.append(f"app.css: {name} is light-only; both themes must define it")
    for name in sorted(set(dark) - set(light)):
        problems.append(f"app.css: {name} is dark-only; both themes must define it")
    for name in _unresolved(css, set(light) | set(dark)):
        problems.append(f"app.css: var({name}) has no value and no fallback")
    problems.extend(_canvas_problems(canvas_light, light, "light"))
    problems.extend(_canvas_problems(canvas_dark, dark, "dark"))
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    args = parser.parse_args(argv)

    problems = check(args.root)
    if problems:
        print("design-token check: the taste canvas and app.css disagree.")
        for problem in problems:
            print(f"  - {problem}")
        print("Refresh taste/friend/ from app.css (see taste/friend/README.md).")
        return 1

    print("design-token check: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
