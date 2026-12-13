"""Resolve and verify hash-pinned eval artifacts below one trusted root.

Module: mergecraft.evals.artifacts
Depends: (stdlib only)

Exports:
    Functions:
        sha256_file — Content hash of one file.
        resolve_verified — Resolve a confined, non-symlink artifact and verify it.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path


def sha256_file(path: Path) -> str:
    """Return the SHA-256 of a file's exact bytes."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def resolve_verified(root: Path, relative: str, expected_hash: str) -> Path:
    """Resolve a regular non-symlink artifact below ``root`` and verify it.

    Args:
        root: The trusted directory; it must not itself be a symlink.
        relative: A confined path relative to ``root``.
        expected_hash: The pinned SHA-256 the file's bytes must match.

    Returns:
        Path: The resolved file.

    Raises:
        ValueError: The root is a symlink, the path is a symlink, escapes
            ``root``, is missing, or its content hash drifted.
    """
    if root.is_symlink():
        raise ValueError("artifact directory must not be a symlink")
    candidate = root / relative
    current = candidate
    while current != root and current != current.parent:
        if current.is_symlink():
            raise ValueError(f"artifact must not be a symlink: {relative}")
        current = current.parent
    resolved_root = root.resolve()
    resolved = candidate.resolve()
    if not resolved.is_relative_to(resolved_root) or not resolved.is_file():
        raise ValueError(f"artifact is missing or escapes its root: {relative}")
    if sha256_file(resolved) != expected_hash:
        raise ValueError(f"artifact hash drift: {relative}")
    return resolved


__all__ = ["resolve_verified", "sha256_file"]
