"""Prep's working-tree diff runs on the fixed git tier and never runs filters."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

    from _pytest.monkeypatch import MonkeyPatch


def test_prep_dirty_paths_never_run_attribute_filter(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """``_dirty_tracked_paths`` does not execute a filter selected by ``.gitattributes``."""
    from mergecraft.prep import _dirty_tracked_paths

    repo = tmp_path / "repo"
    repo.mkdir()

    def _git(*args: str) -> None:
        subprocess.run(
            [
                "git",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "user.name=Test",
                *args,
            ],
            cwd=repo,
            check=True,
            capture_output=True,
            text=True,
        )

    _git("init", "-q", "-b", "main")
    (repo / ".gitattributes").write_text("*.py filter=f\n", encoding="utf-8")
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    _git("add", ".")
    _git("commit", "-q", "-m", "base")

    marker = tmp_path / "filter-ran"
    script = tmp_path / "filter.sh"
    script.write_text(f"#!/bin/sh\necho ran >> {marker}\ncat\n", encoding="utf-8")
    script.chmod(0o700)
    _git("config", "filter.f.clean", str(script))
    _git("config", "filter.f.smudge", str(script))
    (repo / "a.py").write_text("x = 2\n", encoding="utf-8")
    monkeypatch.chdir(repo)

    paths = __import__("asyncio").run(_dirty_tracked_paths(local_review=True))

    assert "a.py" in paths
    assert not marker.exists(), "prep dirty-path diff ran the configured git filter"
