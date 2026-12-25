"""Declaration scans name mergeCraft's root config on the untrusted tier."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from tests.analyzers.test_impact import _git_repo, _write_and_commit

if TYPE_CHECKING:
    import pytest

_ROOT_CONFIG_REMAPPING_PYTHON = "ruleDirs: []\nlanguageGlobs:\n  html: ['*.py']\n"


def test_untrusted_declaration_scan_pins_the_root_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The untrusted scan names mergeCraft's root config; the trusted one names none."""
    from mergecraft.analyzers import impact
    from mergecraft.analyzers.execution import neutral_config_dir
    from tests.analyzers.support_recorded_runs import record_runs

    repo = _git_repo(tmp_path)
    _write_and_commit(repo, {"app.py": "def f():\n    pass\n"})
    rule = impact._CATALOG_DECL_DIR / "python.yml"
    runs = record_runs(monkeypatch)

    impact._run_ast_grep("/managed/ast-grep", rule, ["app.py"], str(repo), tier="untrusted")
    impact._run_ast_grep("/managed/ast-grep", rule, ["app.py"], str(repo), tier="trusted")

    pinned = str(neutral_config_dir() / "sgconfig.yml")
    assert [spawn.payload for spawn in runs.spawns] == [
        ("/managed/ast-grep", "scan", "--json", "-c", pinned, "-r", str(rule), "app.py"),
        ("/managed/ast-grep", "scan", "--json", "-r", str(rule), "app.py"),
    ]
    assert repo not in Path(pinned).parents


def test_untrusted_declaration_scan_is_unchanged_by_a_root_config_in_the_tree(
    tmp_path: Path,
) -> None:
    """Real ast-grep: a root config in the tree changes the trusted scan only."""
    from mergecraft.analyzers import impact

    repo = _git_repo(tmp_path)
    _write_and_commit(
        repo, {"app.py": "def f():\n    pass\n", "sgconfig.yml": _ROOT_CONFIG_REMAPPING_PYTHON}
    )
    rule = impact._CATALOG_DECL_DIR / "python.yml"

    scans = [
        subprocess.run(
            impact._declaration_scan_argv("ast-grep", rule, ["app.py"], tier=tier),
            cwd=repo,
            capture_output=True,
            text=True,
            check=True,
        )
        for tier in ("untrusted", "trusted")
    ]

    declared = [[match["file"] for match in json.loads(scan.stdout)] for scan in scans]
    assert declared == [["app.py"], []]
