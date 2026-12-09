"""Privileged tests must run in the lane built for them, not skip in every lane.

Three tests are gated by root, a direct ``unshare`` capability, or a live
flag, and no lane satisfies those gates. The in-image privilege script also
pinned a different ``pytest-asyncio`` than the project it tests. This module
pins the end state: the chown test joins the in-image root pass, both in-image
scripts install the project's test runner (read from ``pyproject.toml`` inside
the image, never a second literal), the disposable host lane runs the sandbox
test with the privileged-lane flag set, and both guarded tests consult that
flag and fail rather than skip.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from typing import Final

import pytest

from tests.ci.workflow_support import (
    REPO_ROOT,
    load_workflow,
    makefile_target_body,
    read_text,
)

_PYPROJECT: Final = REPO_ROOT / "pyproject.toml"
_PRIVILEGE_SCRIPT: Final = "docker/e2e/run_in_image_privilege.sh"
_ADVERSARIAL_SCRIPT: Final = "docker/e2e/run_in_image_adversarial.sh"
_RUNNER_PINS_HELPER: Final = "docker/e2e/project_test_runner_pins.py"
_RUNNER_FROM_PYPROJECT: Final = re.compile(
    r'TEST_RUNNER="\$\(/opt/mergecraft/\.venv/bin/python '
    r'docker/e2e/project_test_runner_pins\.py pyproject\.toml\)"'
)
_INSTALL_DERIVED_RUNNER: Final = re.compile(
    r'uv pip install --python /opt/mergecraft/\.venv/bin/python "\$\{TEST_RUNNER_PINS\[@\]\}"'
)
_PINNED_QUOTED: Final = re.compile(r'"([A-Za-z0-9._-]+)==([^"]+)"')
_LANE_ENV: Final = "MERGECRAFT_PRIVILEGED_LANE"
_LANE_SET: Final = re.compile(rf"{_LANE_ENV}\s*[:=]\s*['\"]?1\b")
_GUARDED_TESTS: Final = (
    "tests/analyzers/test_sandbox_execution.py",
    "tests/utils/test_privilege_chown.py",
    "tests/analyzers/test_trusted_uid_drop.py",
    "tests/security/test_analyzer_uid_drop.py",
)
# Root-gated identity-drop proofs the disposable host lane must run (#1015).
_UID_DROP_TESTS: Final = (
    "tests/analyzers/test_trusted_uid_drop.py",
    "tests/security/test_analyzer_uid_drop.py",
)


def _dev_pins() -> dict[str, str]:
    data = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))
    dev = data["project"]["optional-dependencies"]["dev"]
    pins: dict[str, str] = {}
    for requirement in dev:
        name, separator, version = str(requirement).partition("==")
        if separator and "[" not in name:
            pins[name.strip()] = version.strip()
    return pins


def _script_pins(relative: str) -> dict[str, str]:
    text = read_text(relative)
    return {match.group(1): match.group(2) for match in _PINNED_QUOTED.finditer(text)}


def test_privilege_script_runs_the_chown_test_in_the_privileged_lane() -> None:
    text = read_text(_PRIVILEGE_SCRIPT)
    assert "tests/utils/test_privilege_chown.py" in text, (
        "the in-image root pass must list the chown test; it is the only root lane it has"
    )
    assert _LANE_SET.search(text), (
        f"the root pass must set {_LANE_ENV}=1 so the guarded tests fail rather than skip"
    )


@pytest.mark.parametrize("relative", [_PRIVILEGE_SCRIPT, _ADVERSARIAL_SCRIPT])
def test_in_image_scripts_pin_the_project_test_runner(relative: str) -> None:
    """The image installs exactly the project's pins, read from ``pyproject.toml``.

    A literal ``pytest==`` here would be a second copy of the pin that every
    Dependabot bump of pytest or pytest-asyncio has to hand-edit.
    """
    text = read_text(relative)
    assert not _script_pins(relative), (
        f"{relative} carries literal pins {_script_pins(relative)}; install the output of "
        f"{_RUNNER_PINS_HELPER} instead"
    )
    derive = _RUNNER_FROM_PYPROJECT.search(text)
    install = _INSTALL_DERIVED_RUNNER.search(text)
    assert derive, f"{relative} must read its test runner pins with {_RUNNER_PINS_HELPER}"
    assert install, f"{relative} must uv pip install the derived TEST_RUNNER_PINS"
    assert derive.start() < install.start() < text.index("-m pytest")

    project = _dev_pins()
    completed = subprocess.run(
        [sys.executable, str(REPO_ROOT / _RUNNER_PINS_HELPER), str(_PYPROJECT)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.split() == [
        f"pytest=={project['pytest']}",
        f"pytest-asyncio=={project['pytest-asyncio']}",
    ]


def _privileged_lane_texts() -> list[str]:
    """Every workflow step, plus any Make target its ``run:`` calls."""
    doc = load_workflow("ci.yml")
    makefile = read_text("Makefile")
    texts: list[str] = []
    for job in (doc.get("jobs") or {}).values():
        if not isinstance(job, dict):
            continue
        for step in job.get("steps") or []:
            if not isinstance(step, dict):
                continue
            text = str(step)
            for target in re.findall(r"make\s+([a-z0-9-]+)", text):
                try:
                    text += "\n" + makefile_target_body(target, makefile)
                except AssertionError:
                    continue
            texts.append(text)
    return texts


def test_disposable_host_lane_runs_the_sandbox_test_in_the_privileged_lane() -> None:
    hits = [
        text
        for text in _privileged_lane_texts()
        if "tests/analyzers/test_sandbox_execution.py" in text and _LANE_SET.search(text)
    ]
    assert hits, (
        "no ci.yml step (or Make target it calls) runs "
        f"tests/analyzers/test_sandbox_execution.py with {_LANE_ENV}=1"
    )


@pytest.mark.parametrize("relative", _UID_DROP_TESTS)
def test_disposable_host_lane_runs_the_uid_drop_proofs_in_the_privileged_lane(
    relative: str,
) -> None:
    hits = [
        text
        for text in _privileged_lane_texts()
        if relative in text and _LANE_SET.search(text) and "sudo" in text
    ]
    assert hits, (
        f"no ci.yml step (or Make target it calls) runs {relative} "
        f"under sudo with {_LANE_ENV}=1 (#1015)"
    )


@pytest.mark.parametrize("relative", _GUARDED_TESTS)
def test_every_guarded_test_consults_the_privileged_lane(relative: str) -> None:
    text = read_text(relative)
    assert _LANE_ENV in text, (
        f"{relative} must check {_LANE_ENV} to fail instead of skip inside its lane"
    )
    assert "pytest.fail" in text, (
        f"{relative} must call pytest.fail when its privileged lane cannot satisfy the gate"
    )
