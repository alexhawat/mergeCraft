"""Packages outside the supported surface are gone from the package and extras.

``mergecraft.yes``, ``mergecraft.browser``, ``mergecraft.verify`` and
``mergecraft.harbor`` were removed with the commands that reached them.
"""

from __future__ import annotations

import importlib.util
import tomllib

import pytest
from tests.ci.workflow_support import REPO_ROOT

_PYPROJECT = REPO_ROOT / "pyproject.toml"
_REMOVED_PACKAGES = ("browser", "harbor", "verify", "yes")


def _pyproject() -> dict[str, object]:
    return tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))


def _extras() -> dict[str, object]:
    project = _pyproject()["project"]
    assert isinstance(project, dict)
    extras = project.get("optional-dependencies", {})
    assert isinstance(extras, dict)
    return extras


def _runtime_dependencies() -> list[str]:
    project = _pyproject()["project"]
    assert isinstance(project, dict)
    dependencies = project.get("dependencies", [])
    assert isinstance(dependencies, list)
    return [str(item) for item in dependencies]


@pytest.mark.parametrize("package", _REMOVED_PACKAGES, ids=_REMOVED_PACKAGES)
@pytest.mark.xfail(reason="green after W5", strict=True)
def test_removed_package_is_unimportable_and_has_no_extra(package: str) -> None:
    """The removed package module is absent and pyproject declares no extra for it."""
    assert importlib.util.find_spec(f"mergecraft.{package}") is None
    assert package not in _extras()
    websockets_declared = any(
        requirement.startswith("websockets") for requirement in _runtime_dependencies()
    )
    assert package != "browser" or not websockets_declared
