"""Which working-tree paths are credential files, never review input (§C1; D1).

A local review builds its diff from the operator's checkout. An untracked
credential file must not enter that diff, because the diff is sent to the
provider. This module is the single definition of "credential file" for that
exclusion, so the untracked-addition walk and any future caller agree.

The three rules:

* the basename matches ``.env*`` at any depth (``.env``, ``.env.local``,
  ``.envrc``, and, fail closed, ``.env.example``);
* the path is ``.mergecraft/config.local.yaml``, the local settings overlay that
  holds provider and model overrides;
* the path resolves to the same file ``MERGECRAFT_ENV`` names.

Tracked files are unaffected: they enter through git's own diff, where the
operator chose to commit them.
"""

from __future__ import annotations

import os
from pathlib import Path

_LOCAL_CONFIG_REL = ".mergecraft/config.local.yaml"


def is_credential_file(rel: str, *, root: Path) -> bool:
    """Return whether *rel* (relative to *root*) is a credential file.

    Args:
        rel (str): Repository-relative path as git lists it.
        root (Path): Directory *rel* is relative to.

    Returns:
        bool: ``True`` for an untracked credential file. The caller must not
        read the file's bytes.
    """
    path = Path(rel)
    if path.name.startswith(".env"):
        return True
    if path.as_posix() == _LOCAL_CONFIG_REL:
        return True

    from mergecraft.config.env import LocalDotEnv, from_env

    configured = from_env(LocalDotEnv, os.environ).MERGECRAFT_ENV
    if not configured:
        return False
    try:
        return (root / rel).resolve() == Path(configured).resolve()
    except OSError:
        return False


__all__ = ["is_credential_file"]
