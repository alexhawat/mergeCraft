"""Reproduce a planted regression from two public-source-shaped commits."""

from __future__ import annotations

import json
import subprocess
import sys
from typing import TYPE_CHECKING

from mergecraft.utils.git_hardening import git_argv
from scripts import materialize_language_fixture

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_materialized_patch_withdraws_only_pinned_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    def git(*args: str) -> str:
        return subprocess.check_output(git_argv(list(args)), cwd=tmp_path, text=True).strip()

    git("init", "--quiet")
    git("config", "user.email", "fixture@example.invalid")
    git("config", "user.name", "Fixture")
    prod = tmp_path / "lib.py"
    test = tmp_path / "sample_test.py"
    prod.write_text("answer = 0\n", encoding="utf-8")
    git("add", "lib.py")
    git("commit", "-qm", "before")
    parent = git("rev-parse", "HEAD")
    prod.write_text("answer = 42\n", encoding="utf-8")
    test.write_text("from lib import answer\nassert answer == 42\n", encoding="utf-8")
    git("add", "lib.py", "sample_test.py")
    git("commit", "-qm", "fix and regression test")
    rev = git("rev-parse", "HEAD")
    manifest = tmp_path / "cases.json"
    manifest.write_text(
        json.dumps(
            [{"id": "sample", "revision": rev, "parent": parent, "paths": ["sample_test.py"]}]
        )
    )
    monkeypatch.setattr(materialize_language_fixture, "_CASES", manifest)
    monkeypatch.setattr(sys, "argv", ["fixture", "sample", "--checkout", str(tmp_path)])
    assert materialize_language_fixture.main() == 0
    patch = capsysbinary.readouterr().out
    subprocess.run(git_argv(["apply", "--cached"]), cwd=tmp_path, input=patch, check=True)
    assert git("diff", "--cached", "--name-status") == "D\tsample_test.py"
    assert git("show", ":lib.py") == "answer = 42"
