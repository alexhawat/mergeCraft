"""Where the review-history index lives.

Module: mergecraft.history.location
Depends: mergecraft.config.env, mergecraft.config.layered

Exports:
    Functions:
        history_index_path — Resolve the index file for a repository.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Final

from mergecraft.config.env import PathsEnv
from mergecraft.config.layered import running_in_github_actions

INDEX_FILE_NAME: Final[str] = "index.sqlite3"
_LOCAL_DIR: Final[str] = ".mergecraft/history"
HISTORY_GITIGNORE_LINE: Final[str] = f"{_LOCAL_DIR}/"


def history_index_path(repo_root: Path) -> Path:
    """Return the index file, first match wins.

    1. ``MERGECRAFT_HISTORY_DIR``, an explicit override.
    2. ``$RUNNER_TEMP/mergecraft/history`` under GitHub Actions. It is outside
       the checkout, so nothing staged there can end up in a commit.
    3. ``.mergecraft/history`` in the repository.

    Args:
        repo_root (Path): Repository the history describes.

    Returns:
        Path: The ``index.sqlite3`` path. Nothing is created.
    """
    if override := PathsEnv().history_dir:
        return Path(override).expanduser() / INDEX_FILE_NAME
    runner_temp = os.environ.get("RUNNER_TEMP", "")
    if runner_temp and running_in_github_actions():
        return Path(runner_temp) / "mergecraft" / "history" / INDEX_FILE_NAME
    return repo_root / _LOCAL_DIR / INDEX_FILE_NAME
