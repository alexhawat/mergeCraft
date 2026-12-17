"""The release dist guard refuses a dirty or unstamped wheel (D4)."""

from __future__ import annotations

import importlib.util
import sys
import zipfile
from types import ModuleType
from typing import TYPE_CHECKING

import pytest
from tests.ci.workflow_support import REPO_ROOT

if TYPE_CHECKING:
    from pathlib import Path

_SCRIPT = REPO_ROOT / "scripts" / "check_dist_clean.py"
_CLEAN_STAMP = "__commit__: str | None = 'a' * 40\n__dirty__: bool = False\n"
_DIRTY_STAMP = "__commit__: str | None = 'a' * 40\n__dirty__: bool = True\n"


def _load() -> ModuleType:
    assert _SCRIPT.is_file(), "scripts/check_dist_clean.py is missing"
    module_name = "check_dist_clean_test_module"
    spec = importlib.util.spec_from_file_location(module_name, _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _wheel(tmp_path: Path, name: str, metadata: str | None) -> Path:
    path = tmp_path / f"{name}.whl"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("mergecraft/__init__.py", "")
        if metadata is not None:
            archive.writestr("mergecraft/_build_metadata.py", metadata)
    return path


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_clean_stamp_exits_zero(tmp_path: Path) -> None:
    module = _load()
    assert module.main([str(_wheel(tmp_path, "clean", _CLEAN_STAMP))]) == 0


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_dirty_stamp_exits_one(tmp_path: Path) -> None:
    module = _load()
    assert module.main([str(_wheel(tmp_path, "dirty", _DIRTY_STAMP))]) == 1


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_missing_metadata_file_exits_one(tmp_path: Path) -> None:
    module = _load()
    assert module.main([str(_wheel(tmp_path, "missing", None))]) == 1


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_missing_dirty_assignment_exits_one(tmp_path: Path) -> None:
    module = _load()
    stamp = "__commit__: str | None = 'a' * 40\n"
    assert module.main([str(_wheel(tmp_path, "no-dirty", stamp))]) == 1


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_missing_commit_assignments_exit_one(tmp_path: Path) -> None:
    module = _load()
    assert (
        module.main(
            [
                str(
                    _wheel(
                        tmp_path,
                        "no-commit",
                        "__commit__: str | None = None\n__dirty__: bool = False\n",
                    )
                )
            ]
        )
        == 1
    )
