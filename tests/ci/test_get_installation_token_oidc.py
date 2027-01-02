"""Exercise the actual credential selector without requesting live credentials."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.ci.workflow_support import REPO_ROOT

_MANIFEST = REPO_ROOT / "get-installation-token" / "action.yml"


def _action() -> dict[str, Any]:
    action = yaml.safe_load(_MANIFEST.read_text(encoding="utf-8"))
    assert isinstance(action, dict)
    return action


def _steps() -> dict[str, Any]:
    return {step["id"]: step for step in _action()["runs"]["steps"]}


def test_create_github_app_token_pinned_by_sha_v3_5_or_newer() -> None:
    pins = re.findall(
        r"uses: actions/create-github-app-token@(\S+) # v(\d+)\.(\d+)\.(\d+)",
        _MANIFEST.read_text(encoding="utf-8"),
    )
    assert len(pins) == 2
    for sha, major, minor, patch in pins:
        assert re.fullmatch("[a-f0-9]{40}", sha)
        assert (int(major), int(minor), int(patch)) >= (3, 5, 0)


def test_private_key_already_optional_on_base() -> None:
    assert _action()["inputs"]["private_key"]["required"] is False


def test_client_id_input_present_and_private_key_optional() -> None:
    inputs = _action()["inputs"]
    assert "client_id" in inputs
    assert inputs["client_id"]["default"] == ""
    assert inputs["client_id"]["required"] is False
    assert inputs["private_key"]["required"] is False


def _select(
    tmp_path: Path, app: str, key: str, client: str, fallback: str
) -> subprocess.CompletedProcess[str]:
    steps = _steps()
    assert next(iter(steps)) == "select"
    return subprocess.run(
        ["bash", "-eu", "-c", steps["select"]["run"]],
        env={
            "GITHUB_OUTPUT": str(tmp_path / "output"),
            "APP_ID": app,
            "HAS_KEY": key,
            "CLIENT_ID": client,
            "FALLBACK_CLIENT_ID": fallback,
        },
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    ("app", "key", "client", "fallback", "expected"),
    [
        ("42", "true", "", "", "pem"),
        ("42", "true", "", "ambient", "pem"),
        ("", "false", "client", "", "oidc"),
        ("42", "false", "", "ambient", "oidc"),
        ("42", "false", "client", "ambient", "oidc"),
    ],
)
def test_shell_validator_accepts_valid_pem_and_valid_oidc(
    tmp_path: Path, app: str, key: str, client: str, fallback: str, expected: str
) -> None:
    result = _select(tmp_path, app, key, client, fallback)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "output").read_text() == f"mode={expected}\n"


@pytest.mark.parametrize(
    ("app", "key", "client", "fallback"),
    [
        ("", "false", "", ""),
        ("42", "false", "", ""),
        ("", "true", "", ""),
        ("42", "true", "explicit", ""),
        ("", "true", "explicit", ""),
        ("  ", "true", "", ""),
        ("", "false", " ", "ambient"),
    ],
)
def test_shell_validator_rejects_incomplete_and_ambiguous_combinations(
    tmp_path: Path, app: str, key: str, client: str, fallback: str
) -> None:
    result = _select(tmp_path, app, key, client, fallback)
    assert result.returncode != 0
    assert "::error::" in result.stderr
    assert "explicit" not in result.stderr
    assert not (tmp_path / "output").exists()


def test_oidc_branch_does_not_pass_private_key_to_upstream() -> None:
    steps = _steps()
    assert "oidc" in steps
    assert steps["oidc"]["if"] == "steps.select.outputs.mode == 'oidc'"
    assert steps["mint"]["if"] == "steps.select.outputs.mode == 'pem'"
    assert steps["oidc"]["uses"] == steps["mint"]["uses"]
    oidc = steps["oidc"]["with"].copy()
    pem = steps["mint"]["with"].copy()
    assert oidc.pop("client-id", None) == "${{ inputs.client_id || env.GITHUB_APP_CLIENT_ID }}"
    assert pem.pop("private-key") == "${{ inputs.private_key || env.GITHUB_APP_PRIVATE_KEY }}"
    assert pem.pop("app-id") == "${{ inputs.app_id || env.GITHUB_APP_ID }}"
    assert "private-key" not in oidc
    assert oidc == pem


def test_selector_only_receives_key_presence() -> None:
    env = _steps()["select"]["env"]
    assert env == {
        "APP_ID": "${{ inputs.app_id || env.GITHUB_APP_ID }}",
        "HAS_KEY": "${{ (inputs.private_key || env.GITHUB_APP_PRIVATE_KEY) != '' }}",
        "CLIENT_ID": "${{ inputs.client_id }}",
        "FALLBACK_CLIENT_ID": "${{ env.GITHUB_APP_CLIENT_ID }}",
    }


@pytest.mark.parametrize(
    ("expected", "actual", "token", "success"),
    [
        ("", "42", "placeholder", True),
        ("42", "42", "placeholder", True),
        ("41", "42", "placeholder", False),
        ("", "", "placeholder", False),
        ("42", "42", "", False),
    ],
)
def test_validate_before_exposing_token(
    tmp_path: Path, expected: str, actual: str, token: str, success: bool
) -> None:
    step = _steps()["validate"]
    assert step["env"]["APP_TOKEN"] == "${{ steps.mint.outputs.token || steps.oidc.outputs.token }}"
    assert step["env"]["ACTUAL_ID"] == (
        "${{ steps.mint.outputs.installation-id || steps.oidc.outputs.installation-id }}"
    )
    output = tmp_path / "output"
    result = subprocess.run(
        ["bash", "-eu", "-c", step["run"]],
        env={
            "GITHUB_OUTPUT": str(output),
            "EXPECTED_ID": expected,
            "ACTUAL_ID": actual,
            "APP_TOKEN": token,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert (result.returncode == 0) is success
    assert "placeholder" not in result.stderr + result.stdout
    observed = output.read_text() if output.exists() else None
    expected_output = "token=placeholder\n" if success else None
    assert observed == expected_output
