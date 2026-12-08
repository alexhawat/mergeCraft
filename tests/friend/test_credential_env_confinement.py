"""The editor never writes a symlinked workspace ``.env`` (plan 0011, W1.4).

The provider must be one whose default auth kind is ``api_key``: the route refuses a
terminal-sign-in provider before it reaches the writer.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.friend.conftest import write_config

CONFIG = ".mergecraft/config.yaml"
WORKFLOW = ".github/workflows/mergecraft.yml"

GOOGLE_CONFIG = """\
agents:
  reviewer:
    role: reviewer
    modelChain:
      - google/gemini-pro
  verifier:
    role: verifier
    modelChain:
      - google/gemini-pro
"""

GOOGLE_WORKFLOW = """\
name: mergecraft
on:
  pull_request:
jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - uses: alexhawat/mergeCraft@v1
        env:
          LLM_PROVIDER_1: google
          LLM_PROVIDER_1_API_KEY: ${{ secrets.LLM_PROVIDER_1_API_KEY }}
"""

SECRET = "sk-placeholder-value"


def _prepare(repo: Path) -> None:
    write_config(repo, GOOGLE_CONFIG)
    (repo / WORKFLOW).parent.mkdir(parents=True, exist_ok=True)
    (repo / WORKFLOW).write_text(GOOGLE_WORKFLOW, encoding="utf-8")


def _put(client: Any, auth: dict[str, str]) -> Any:
    return client.put(
        "/api/workspaces/local/credentials/google",
        headers=auth,
        json={"value": SECRET, "scope": "local"},
    )


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_a_symlinked_env_is_not_written(
    client: Any, auth: dict[str, str], friend_repo: Path, tmp_path: Path
) -> None:
    _prepare(friend_repo)
    outside = tmp_path / "outside.env"
    outside.write_text("OTHER=1\n", encoding="utf-8")
    outside.chmod(0o644)
    (friend_repo / ".env").symlink_to(outside)
    before_bytes = outside.read_bytes()
    before_mode = outside.stat().st_mode & 0o777

    response = _put(client, auth)

    assert response.status_code == 502, response.text
    body = response.json()["error"]
    assert body["code"] == "write-failed"
    assert SECRET not in response.text
    assert outside.read_bytes() == before_bytes
    assert outside.stat().st_mode & 0o777 == before_mode
    assert (friend_repo / ".env").is_symlink()


def test_a_pinned_env_file_is_still_written(
    client: Any,
    auth: dict[str, str],
    friend_repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _prepare(friend_repo)
    pinned = tmp_path / "pinned.env"
    pinned.write_text("", encoding="utf-8")
    monkeypatch.setenv("MERGECRAFT_ENV", str(pinned))

    response = _put(client, auth)

    assert response.status_code == 200, response.text
    written = response.json()["written"]
    assert written
    text = pinned.read_text(encoding="utf-8")
    assert f"{written[0]}={SECRET}" in text
    assert not (friend_repo / ".env").exists()


def test_a_plain_env_is_still_written(client: Any, auth: dict[str, str], friend_repo: Path) -> None:
    _prepare(friend_repo)

    response = _put(client, auth)

    assert response.status_code == 200, response.text
    text = (friend_repo / ".env").read_text(encoding="utf-8")
    assert SECRET in text
    assert not (friend_repo / ".env").is_symlink()
