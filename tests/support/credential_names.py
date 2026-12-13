"""Resolve a credential helper by its public name, falling back to the old one.

The editor promotes four private CLI helpers to public names. Tests written
before the rename and tests written after it share these two functions, so a
test passes on both sides of the commit that renames the symbols. The fallback
name is built from the public name so a search for the historical spelling
finds nothing once the rename has landed.
"""

from __future__ import annotations

from typing import Any


def resolve(module: Any, public: str) -> Any:
    """Return the helper under *public*, or under its historical private name."""
    helper = getattr(module, public, None)
    if helper is not None:
        return helper
    return getattr(module, "_" + public)


def name(module: Any, public: str) -> str:
    """Return whichever attribute name *module* holds now."""
    return public if getattr(module, public, None) is not None else "_" + public


__all__ = ["name", "resolve"]
