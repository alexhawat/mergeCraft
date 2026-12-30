"""Shared utilities for the mergecraft runtime."""

from __future__ import annotations

# This function shares its submodule name. Bind it eagerly so importing the
# submodule first cannot replace the public callable with a module object.
from mergecraft.utils.normalize_env import normalize_env

__all__ = ["normalize_env"]
