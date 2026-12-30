"""``mergecraft init`` ignores the local review-history index."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from tests.cli.support_init_audit_jsonl import git_check_ignores, gitignore_path
from tests.cli.test_init_audit_jsonl_gitignore import _init_git_repo
from typer.testing import CliRunner

from mergecraft.cli.app import app

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.xfail(reason="pending: history ignore line", strict=False)


def test_init_adds_history_ignore_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _init_git_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    exits = [CliRunner().invoke(app, ["init", "--force"]).exit_code for _ in range(2)]
    assert exits == [0, 0]
    lines = gitignore_path(tmp_path).read_text(encoding="utf-8").splitlines()
    assert lines.count(".mergecraft/history/") == 1
    assert git_check_ignores(tmp_path, ".mergecraft/history/index.sqlite3")
    assert not git_check_ignores(tmp_path, ".mergecraft/config.yaml")
