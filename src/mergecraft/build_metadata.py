"""Resolve the installed build commit SHA for version display."""

from __future__ import annotations

import os
import subprocess
from functools import lru_cache
from pathlib import Path

from mergecraft import _build_metadata as _build_metadata_module
from mergecraft.utils.git_hardening import git_argv


def resolve_action_pin_sha() -> str | None:
    """Return the consumer Action pin (manifest commit C), when the Action set it."""
    from mergecraft.config.env import RunInputsEnv

    pin = RunInputsEnv().action_sha or ""
    return pin or None


def resolve_action_deployment_identity() -> tuple[str | None, str | None]:
    """Return ``(action_pin_sha, image_source_sha)`` for the run record (#641)."""
    return resolve_action_pin_sha(), resolve_build_commit()


_baked_commit: str | None = _build_metadata_module.__commit__
_baked_dirty: bool = bool(getattr(_build_metadata_module, "__dirty__", False))


@lru_cache(maxsize=1)
def resolve_build_commit() -> str | None:
    """Return the full git SHA baked at build time, or from a source checkout."""
    # Version bootstrap must not import all application settings. Match
    # RunInputsEnv's alias priority, empty-value fallback and stripped strings.
    env_commit = (
        os.environ.get("MERGECRAFT_BUILD_COMMIT")
        or os.environ.get("build_commit")  # noqa: SIM112 — preserve RunInputsEnv's field-name alias.
        or ""
    ).strip()
    if env_commit:
        return env_commit
    if _baked_commit:
        return _baked_commit
    return _git_head_commit(_package_root())


@lru_cache(maxsize=1)
def resolve_build_dirty() -> bool:
    """Return the baked dirty flag for a build, or ``False`` for a source tree."""
    if not _baked_commit:
        return False
    return _baked_dirty


def _package_root() -> Path:
    return Path(__file__).resolve().parent


def _git_head_commit(root: Path) -> str | None:
    for candidate in (root, *root.parents):
        if (candidate / ".git").exists():
            root = candidate
            break
    else:
        return None
    try:
        output = subprocess.check_output(
            git_argv(["rev-parse", "HEAD"]),
            cwd=root,
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    commit = output.strip()
    return commit or None


__all__ = [
    "resolve_action_deployment_identity",
    "resolve_action_pin_sha",
    "resolve_build_commit",
    "resolve_build_dirty",
]
