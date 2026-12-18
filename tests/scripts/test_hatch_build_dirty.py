"""Build stamp tracks a dirty working tree and version display reports it (D1-D3).

The hook is loaded against a minimal stand-in for the hatchling interface so
these tests never need a build backend installed. Every repository case is a
``tmp_path`` git repository.
"""

from __future__ import annotations

import ast
import importlib.util
import os
import subprocess
import sys
import types
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tests.ci.workflow_support import REPO_ROOT
from typer.testing import CliRunner

from mergecraft import __version__
from mergecraft.cli.app import app

if TYPE_CHECKING:
    from _pytest.monkeypatch import MonkeyPatch

_HATCH_BUILD = REPO_ROOT / "scripts" / "hatch_build.py"
_SOURCE_METADATA = REPO_ROOT / "src" / "mergecraft" / "_build_metadata.py"
_SAMPLE_COMMIT = "abc1234567890def1234567890abcdef12345678"
_RUNNER = CliRunner()
_ENV = {"NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "200"}


def _load_hook_module(monkeypatch: MonkeyPatch) -> types.ModuleType:
    assert _HATCH_BUILD.is_file(), "scripts/hatch_build.py is missing"
    hatchling = types.ModuleType("hatchling")
    builders = types.ModuleType("hatchling.builders")
    hooks = types.ModuleType("hatchling.builders.hooks")
    plugin = types.ModuleType("hatchling.builders.hooks.plugin")
    interface = types.ModuleType("hatchling.builders.hooks.plugin.interface")

    class BuildHookInterface:
        PLUGIN_NAME = ""

        def __init__(
            self,
            root: str,
            config: dict[str, Any],
            build_config: Any,
            metadata: Any,
            directory: str,
            target_name: str,
            app: Any = None,
        ) -> None:
            self._root = root
            self._config = config
            self._build_config = build_config
            self._metadata = metadata
            self._directory = directory
            self._target_name = target_name
            self._app = app

        @property
        def root(self) -> str:
            return self._root

        @property
        def target_name(self) -> str:
            return self._target_name

    interface.__dict__["BuildHookInterface"] = BuildHookInterface
    for name, module in (
        ("hatchling", hatchling),
        ("hatchling.builders", builders),
        ("hatchling.builders.hooks", hooks),
        ("hatchling.builders.hooks.plugin", plugin),
        ("hatchling.builders.hooks.plugin.interface", interface),
    ):
        monkeypatch.setitem(sys.modules, name, module)

    module_name = f"_test_hatch_build_{os.getpid()}_{id(monkeypatch)}"
    spec = importlib.util.spec_from_file_location(module_name, _HATCH_BUILD)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _repo(tmp_path: Path, name: str = "repo") -> Path:
    repo = tmp_path / name
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.invalid")
    (repo / "tracked.txt").write_text("one\n", encoding="utf-8")
    _git(repo, "add", "tracked.txt")
    _git(repo, "commit", "-q", "-m", "initial")
    return repo


def _stamp(repo: Path, monkeypatch: MonkeyPatch, target: str = "wheel") -> str | None:
    module = _load_hook_module(monkeypatch)
    hook = module.BuildCommitHook(
        root=str(repo),
        config={},
        build_config=None,
        metadata=None,
        directory=str(repo),
        target_name=target,
    )
    build_data: dict[str, Any] = {}
    hook.initialize("1.0", build_data)
    try:
        dest = (
            "mergecraft/_build_metadata.py"
            if target == "wheel"
            else ("src/mergecraft/_build_metadata.py")
        )
        force_include = build_data.get("force_include") or {}
        for source, destination in force_include.items():
            if destination == dest:
                return Path(source).read_text(encoding="utf-8")
        return None
    finally:
        hook.finalize("1.0", build_data, "")


def _assignments(text: str) -> dict[str, object]:
    tree = ast.parse(text)
    values: dict[str, object] = {}
    for node in tree.body:
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.value is not None
        ):
            values[node.target.id] = ast.literal_eval(node.value)
    return values


def test_clean_tree_stamp_records_full_head_sha(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """K-SAFE characterisation: a clean build keeps the full 40-hex HEAD stamp."""
    repo = _repo(tmp_path)
    head = _git(repo, "rev-parse", "HEAD")
    text = _stamp(repo, monkeypatch)
    assert text is not None, "clean tree must be stamped"
    values = _assignments(text)
    assert values["__commit__"] == head
    assert isinstance(values["__commit__"], str)
    assert len(values["__commit__"]) == 40


def test_tracked_modification_marks_the_stamp_dirty(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    repo = _repo(tmp_path)
    (repo / "tracked.txt").write_text("changed\n", encoding="utf-8")
    text = _stamp(repo, monkeypatch)
    assert text is not None
    values = _assignments(text)
    assert values.get("__dirty__") is True


def test_untracked_not_ignored_file_marks_the_stamp_dirty(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    repo = _repo(tmp_path)
    (repo / "untracked.txt").write_text("new\n", encoding="utf-8")
    text = _stamp(repo, monkeypatch)
    assert text is not None
    assert _assignments(text).get("__dirty__") is True


def test_ignored_file_only_leaves_a_clean_tree_clean(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    repo = _repo(tmp_path)
    (repo / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-q", "-m", "ignore")
    (repo / "ignored.txt").write_text("scratch\n", encoding="utf-8")
    head = _git(repo, "rev-parse", "HEAD")
    text = _stamp(repo, monkeypatch)
    assert text is not None
    values = _assignments(text)
    assert values["__commit__"] == head
    assert values.get("__dirty__") is False


def test_no_git_directory_keeps_clean_defaults(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    assert _stamp(plain, monkeypatch) is None, "a tree without .git must not be stamped"
    source = _SOURCE_METADATA.read_text(encoding="utf-8")
    assert "_BUILD_METADATA_PLACEHOLDER_" not in source
    assert "__dirty__: bool = False" in source


def test_version_display_and_json_report_dirty(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setattr("mergecraft.__commit__", _SAMPLE_COMMIT, raising=False)
    monkeypatch.setattr("mergecraft.__dirty__", True, raising=False)
    result = _RUNNER.invoke(app, ["--version"], env=_ENV)
    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == f"{__version__} ({_SAMPLE_COMMIT[:12]}, dirty)"

    json_result = _RUNNER.invoke(app, ["version", "--format", "json"], env=_ENV)
    assert json_result.exit_code == 0, json_result.output
    import json

    payload = json.loads(json_result.stdout)
    assert payload.get("dirty") is True
    assert payload["commit"] == _SAMPLE_COMMIT[:7]


def test_version_display_and_json_report_clean(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setattr("mergecraft.__commit__", _SAMPLE_COMMIT, raising=False)
    monkeypatch.setattr("mergecraft.__dirty__", False, raising=False)
    result = _RUNNER.invoke(app, ["--version"], env=_ENV)
    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == f"{__version__} ({_SAMPLE_COMMIT[:7]})"
    assert "dirty" not in result.stdout

    json_result = _RUNNER.invoke(app, ["version", "--format", "json"], env=_ENV)
    assert json_result.exit_code == 0, json_result.output
    import json

    payload = json.loads(json_result.stdout)
    assert payload.get("dirty") is False


def test_repository_gitignore_keeps_dev_venv_out_of_dirty_stamp(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """The repo's standard dev virtualenv is ignored, so a clean tree stamps dirty=False."""
    repo = _repo(tmp_path)
    (repo / ".gitignore").write_text(
        (REPO_ROOT / ".gitignore").read_text(encoding="utf-8"), encoding="utf-8"
    )
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-q", "-m", "ignore dev venv")
    venv = repo / ".venv-dev"
    (venv / "bin").mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    head = _git(repo, "rev-parse", "HEAD")
    text = _stamp(repo, monkeypatch)
    assert text is not None
    values = _assignments(text)
    assert values["__commit__"] == head
    assert values.get("__dirty__") is False
