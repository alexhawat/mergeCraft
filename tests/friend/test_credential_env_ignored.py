"""The editor's local credential route inherits the ignore guarantee (§C1; D4).

``PUT /api/workspaces/{id}/credentials/{provider}`` with ``scope: local`` goes
through the same ``write_env_value`` as the CLI, so a repository that cannot
ignore ``.env`` must answer with its existing write-failure error and leave no
file behind.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.friend.conftest import build_client, build_state, write_config, write_workflow

ROUTE_CONFIG = """\
providers:
  - label: anthropic
    harness: opencode
    envIndex: 1
    authKind: oauth
  - label: deepseek
    harness: opencode
    envIndex: 2
    authKind: api_key
agents:
  reviewer:
    role: reviewer
    modelChain:
      - anthropic/claude-sonnet
  reviewer2:
    role: reviewer
    after: reviewer
    modelChain:
      - deepseek/deepseek-chat
  verifier:
    role: verifier
    modelChain:
      - anthropic/claude-sonnet
"""

SECRET = "sk-test-DO-NOT-LEAK-7f3a"
DEEPSEEK_SECRET = "LLM_PROVIDER_2_API_KEY"


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, check=False, capture_output=True, text=True)


def _prepared(repo: Path) -> None:
    write_config(repo, ROUTE_CONFIG)
    write_workflow(repo)


def _put(client: Any, auth: dict[str, str], provider: str = "deepseek") -> Any:
    return client.put(
        f"/api/workspaces/local/credentials/{provider}",
        headers=auth,
        json={"value": SECRET, "scope": "local"},
    )


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_local_write_leaves_env_ignored(
    friend_repo: Path, auth: dict[str, str], client: Any
) -> None:
    """A local workspace in a repository without ``.gitignore`` ignores ``.env``."""
    _prepared(friend_repo)

    response = _put(client, auth)

    assert response.status_code == 200, response.text
    assert (friend_repo / ".env").is_file()
    assert _git(friend_repo, "check-ignore", "-q", "--no-index", "--", ".env").returncode == 0


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_a_rule_that_cannot_ignore_is_a_write_failure(
    friend_repo: Path,
    auth: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The route's existing 502 answer is used, and no credential file is left."""
    _prepared(friend_repo)
    nested = friend_repo / "sub"
    nested.mkdir()
    (nested / ".gitignore").write_text("!.env\n", encoding="utf-8")
    monkeypatch.setenv("MERGECRAFT_ENV", str(nested / ".env"))

    response = _put(build_client(build_state(friend_repo)), auth)

    assert response.status_code == 502, response.text
    assert response.json()["error"]["code"] == "write-failed"
    assert DEEPSEEK_SECRET in response.json()["error"]["message"]
    assert not (nested / ".env").exists()
    assert SECRET not in response.text
