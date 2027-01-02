"""Private base refs must work without leaving credentials behind."""

from __future__ import annotations

import base64
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.ci.workflow_support import read_text

HARDENED = "examples/workflows/mergecraft-hardened.yml"
TEMPLATE = "scripts/example_workflows/hardened.yml.tpl"
MIRROR = "docs/artifacts/dogfood-mergecraft.yml"
SELF = ".github/workflows/mergecraft.yml"


def _fetches(path: str) -> list[dict[str, Any]]:
    doc = yaml.safe_load(read_text(path))
    return [
        step
        for job in doc["jobs"].values()
        for step in job.get("steps", [])
        if step.get("name") == "Ensure PR base ref exists locally"
    ]


@pytest.mark.xfail(reason="green after W2", strict=True)
@pytest.mark.parametrize("path", [TEMPLATE, HARDENED, MIRROR, SELF])
def test_hardened_template_never_fetches_anonymously(path: str) -> None:
    steps = _fetches(path)
    assert len(steps) == (2 if path == SELF else 1)
    assert steps
    for step in steps:
        assert step["env"].get("BASE_TOKEN") == "${{ github.token }}"
        assert "http.https://github.com/.extraheader" in step["run"]
        assert "git fetch --no-tags origin" not in step["run"]


def test_hardened_template_keeps_persist_credentials_false() -> None:
    doc = yaml.safe_load(read_text(HARDENED))
    review = doc["jobs"]["review"]
    assert review.get("permissions", doc["permissions"])["contents"] == "read"
    checkouts = [
        step for step in review["steps"] if step.get("uses", "").startswith("actions/checkout@")
    ]
    assert checkouts
    for step in checkouts:
        assert step["with"]["persist-credentials"] is False


@pytest.mark.xfail(reason="green after W2", strict=True)
@pytest.mark.parametrize("path", [TEMPLATE, HARDENED, MIRROR])
def test_fromjson_consumers_guard_empty_upstream_outputs(path: str) -> None:
    expressions = [line for line in read_text(path).splitlines() if "fromJSON(steps." in line]
    assert expressions
    for line in expressions:
        prefix = line.split("fromJSON(")[0]
        assert (
            "steps.mergecraft.outcome == 'success' && steps.mergecraft.outputs.evidence_packet != '' && "
            in prefix
        )


@pytest.mark.xfail(reason="green after W2", strict=True)
@pytest.mark.parametrize("local", [True, False])
def test_private_git_fetch_stub_fails_before_and_uses_token_header_after(
    tmp_path: Path, local: bool
) -> None:
    git = tmp_path / "git"
    git.write_text("""#!/bin/bash
echo "$*" >> calls
if [[ $1 == rev-parse && $2 == --verify ]]; then exit "$MISSING"; fi
if [[ " $* " == *" fetch "* ]]; then
    [[ "$*" == *"--config-env=http.https://github.com/.extraheader=AUTH_HEADER"* && "$AUTH_HEADER" == "$EXPECTED" ]] || exit 128
fi
""")
    git.chmod(0o700)
    token = "offline-placeholder"
    encoded = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    env = {
        "PATH": f"{tmp_path}:/usr/bin",
        "BASE_REF": "release/one",
        "BASE_TOKEN": token,
        "MISSING": str(int(not local)),
        "EXPECTED": f"AUTHORIZATION: basic {encoded}",
    }
    result = subprocess.run(
        ["bash", "-c", _fetches(TEMPLATE)[0]["run"]],
        env=env,
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    calls = (tmp_path / "calls").read_text()
    assert ("fetch " in calls) is not local
    assert "refs/remotes/origin/release/one" in calls
    assert "git config" not in calls
    for secret in (token, encoded):
        assert secret not in calls + result.stdout + result.stderr
