"""Plan W6.4 — one pytest version across unit CI and the adversarial image (``#271``).

``docker/e2e/run_in_image_adversarial.sh`` installs its own test runner into
the baked image venv (product code stays the ``/opt/mergecraft`` install, which
is the containment boundary). When that ``uv pip install`` line carried its own
pins it drifted from ``pyproject.toml``'s ``dev`` extra, and every Dependabot
bump of pytest had to hand-edit it. The script now installs what
``docker/e2e/project_test_runner_pins.py`` reads from the mounted
``pyproject.toml``; this module pins that helper's contract: it prints the
project's exact pins, follows a bump, and refuses a missing or loose pin so the
image never installs an unpinned runner.
"""

from __future__ import annotations

import subprocess
import sys
import tomllib
from typing import TYPE_CHECKING, Final

import pytest

from tests.ci.workflow_support import REPO_ROOT

if TYPE_CHECKING:
    from pathlib import Path

_PYPROJECT: Final = REPO_ROOT / "pyproject.toml"
_SCRIPT_RELATIVE: Final = "docker/e2e/run_in_image_adversarial.sh"
_SCRIPT: Final = REPO_ROOT / _SCRIPT_RELATIVE
_HELPER: Final = REPO_ROOT / "docker" / "e2e" / "project_test_runner_pins.py"


def _pyproject_pins() -> dict[str, str]:
    """Exact ``==`` pins declared anywhere in ``pyproject.toml``'s extras."""
    data = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))
    extras = data.get("project", {}).get("optional-dependencies", {})
    pins: dict[str, str] = {}
    for requirements in extras.values():
        for requirement in requirements:
            name, sep, version = str(requirement).partition("==")
            if sep and "[" not in name:
                pins[name.strip()] = version.strip()
    return pins


def _run_helper(pyproject: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(_HELPER), str(pyproject)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def _synthetic_pyproject(tmp_path: Path, *dev: str) -> Path:
    path = tmp_path / "pyproject.toml"
    body = ", ".join(f'"{requirement}"' for requirement in dev)
    path.write_text(
        f'[project]\nname = "x"\nversion = "0"\n[project.optional-dependencies]\ndev = [{body}]\n',
        encoding="utf-8",
    )
    return path


class TestPinSourcesAreParseable:
    """The guard is only meaningful if both anchors are still where we think."""

    def test_pyproject_declares_a_pytest_pin(self) -> None:
        assert "pytest" in _pyproject_pins(), (
            "pyproject.toml no longer declares an exact `pytest==` pin — re-anchor #271"
        )

    def test_script_installs_the_helper_output(self) -> None:
        text = _SCRIPT.read_text(encoding="utf-8")
        assert "docker/e2e/project_test_runner_pins.py pyproject.toml" in text, (
            f"{_SCRIPT_RELATIVE} no longer reads its test runner pins from pyproject.toml"
        )
        assert '"pytest==' not in text, f"{_SCRIPT_RELATIVE} carries a literal pytest pin again"


class TestPinsAgree:
    """The runner the image installs is the one ``pyproject.toml`` pins."""

    def test_helper_prints_the_project_pins(self) -> None:
        completed = _run_helper(_PYPROJECT)
        pins = _pyproject_pins()

        assert completed.returncode == 0, completed.stderr
        assert completed.stdout == (
            f"pytest=={pins['pytest']} pytest-asyncio=={pins['pytest-asyncio']}\n"
        )

    def test_a_bumped_pyproject_reaches_the_image_unedited(self, tmp_path: Path) -> None:
        """The Dependabot shape: only ``pyproject.toml`` (and the lock) moved."""
        pyproject = _synthetic_pyproject(
            tmp_path, "pytest==99.1.0", "pytest-xdist==3.8.0", "pytest-asyncio==98.2.0"
        )

        completed = _run_helper(pyproject)

        assert completed.returncode == 0, completed.stderr
        assert completed.stdout == "pytest==99.1.0 pytest-asyncio==98.2.0\n"

    @pytest.mark.parametrize(
        ("dev", "missing"),
        [
            (("pytest==9.2.0",), "pytest-asyncio"),
            (("pytest>=9.2.0", "pytest-asyncio==1.5.0"), "pytest"),
            (("pytest~=9.2", "pytest-asyncio>=1.5"), "pytest, pytest-asyncio"),
        ],
    )
    def test_a_missing_or_loose_pin_fails_closed(
        self, tmp_path: Path, dev: tuple[str, ...], missing: str
    ) -> None:
        """No ``>=``/``~=`` reaches the image install, and nothing is printed to install."""
        completed = _run_helper(_synthetic_pyproject(tmp_path, *dev))

        assert completed.returncode == 1
        assert completed.stdout == ""
        assert completed.stderr == (
            "project_test_runner_pins: pyproject.toml dev extra has no exact `==` pin for: "
            f"{missing}\n"
        )


__all__ = [
    "TestPinSourcesAreParseable",
    "TestPinsAgree",
]
