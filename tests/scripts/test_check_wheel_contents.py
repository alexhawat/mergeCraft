"""Wheel contents are the static import closure of the installed entry points (D6)."""

from __future__ import annotations

import importlib.util
import sys
import zipfile
from types import ModuleType
from typing import TYPE_CHECKING

from tests.ci.workflow_support import REPO_ROOT

if TYPE_CHECKING:
    from pathlib import Path

_SCRIPT = REPO_ROOT / "scripts" / "check_wheel_contents.py"


def _load() -> ModuleType:
    assert _SCRIPT.is_file(), "scripts/check_wheel_contents.py is missing"
    module_name = "check_wheel_contents_test_module"
    spec = importlib.util.spec_from_file_location(module_name, _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _package(tmp_path: Path) -> Path:
    package_root = tmp_path / "src" / "pkg"
    package_root.mkdir(parents=True)
    (package_root / "__init__.py").write_text("", encoding="utf-8")
    (package_root / "entry.py").write_text(
        "def run():\n    from pkg.used import helper\n    return helper()\n",
        encoding="utf-8",
    )
    (package_root / "used.py").write_text("def helper():\n    return 1\n", encoding="utf-8")
    (package_root / "dead.py").write_text("VALUE = 1\n", encoding="utf-8")
    return package_root


def _wheel(tmp_path: Path, modules: set[str]) -> Path:
    path = tmp_path / "pkg-0.1.0-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as archive:
        for module in modules:
            name = "pkg/__init__.py" if module == "pkg" else module.replace(".", "/") + ".py"
            archive.writestr(name, "")
    return path


def test_function_level_import_is_in_the_closure(tmp_path: Path) -> None:
    module = _load()
    package_root = _package(tmp_path)
    closure = module.compute_closure(package_root, roots={"pkg.entry"}, package_name="pkg")
    assert "pkg.entry" in closure
    assert "pkg.used" in closure
    assert "pkg" in closure
    assert "pkg.dead" not in closure


def test_unreachable_module_in_wheel_fails(tmp_path: Path) -> None:
    module = _load()
    package_root = _package(tmp_path)
    wheel = _wheel(tmp_path, {"pkg", "pkg.entry", "pkg.used", "pkg.dead"})
    errors = module.check_wheel(wheel, package_root, roots={"pkg.entry"}, package_name="pkg")
    assert any("pkg.dead" in error for error in errors), errors


def test_reachable_module_missing_from_wheel_fails(tmp_path: Path) -> None:
    module = _load()
    package_root = _package(tmp_path)
    wheel = _wheel(tmp_path, {"pkg", "pkg.entry"})
    errors = module.check_wheel(wheel, package_root, roots={"pkg.entry"}, package_name="pkg")
    assert any("pkg.used" in error for error in errors), errors


def test_wheel_matching_the_closure_is_clean(tmp_path: Path) -> None:
    module = _load()
    package_root = _package(tmp_path)
    wheel = _wheel(tmp_path, {"pkg", "pkg.entry", "pkg.used"})
    assert module.check_wheel(wheel, package_root, roots={"pkg.entry"}, package_name="pkg") == []


def test_real_tree_closure_excludes_uninstalled_eval_modules() -> None:
    module = _load()
    closure = module.real_tree_closure(REPO_ROOT)
    assert "mergecraft.cli.eval_cmd" not in closure
    assert "mergecraft.cli.eval_gate_cmd" not in closure
    assert "mergecraft.evals.eval_metadata" in closure
    assert "mergecraft.evals.faithfulness" in closure
    # D6 locked decision: scoring is only imported by the excluded eval command
    # and by findings/precision_corpus, which no installed entry point reaches.
    assert "mergecraft.evals.scoring" not in closure
    assert "mergecraft.analyzers.catalog_docs" not in closure


def test_find_spec_guarded_import_is_outside_closure_unless_unguarded(tmp_path: Path) -> None:
    module = _load()
    package_root = tmp_path / "src" / "pkg"
    package_root.mkdir(parents=True)
    (package_root / "__init__.py").write_text("", encoding="utf-8")
    (package_root / "guarded.py").write_text("VALUE = 1\n", encoding="utf-8")
    (package_root / "entry_guarded.py").write_text(
        "from importlib.util import find_spec\n\n"
        'if find_spec("pkg.guarded") is not None:\n'
        "    from pkg.guarded import VALUE\n",
        encoding="utf-8",
    )
    (package_root / "entry_unguarded.py").write_text(
        "from pkg.guarded import VALUE\n",
        encoding="utf-8",
    )

    guarded = module.compute_closure(package_root, roots={"pkg.entry_guarded"}, package_name="pkg")
    assert "pkg.guarded" not in guarded

    unguarded = module.compute_closure(
        package_root, roots={"pkg.entry_unguarded"}, package_name="pkg"
    )
    assert "pkg.guarded" in unguarded
