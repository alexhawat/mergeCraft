"""Shared fixtures for the ``mergecraft friend`` test package.

The product package does not exist in the RED wave. Every product import is
deferred to first use inside a test body, so the suite collects and the red
lands on the assertion or the lazy import itself, never on collection.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

TOKEN = "test-token"
PORT = 43117

CONFIG_YAML = """\
# Pipeline for the fixture repository. Keep this comment.
trust:
  selfReview: "off"
  agentSandbox: dispatch

agents:
  # The primary reviewer.
  reviewer:
    role: reviewer
    modelChain:
      - anthropic/claude-sonnet
  reviewer2:
    role: reviewer
    after: reviewer
    required: true
    modelChain:
      - anthropic/claude-sonnet
  verifier:
    role: verifier
    modelChain:
      - anthropic/claude-sonnet

# Review gates: keep this comment too.
review:
  rosterRequired: all
"""

WORKFLOW_YAML = """\
name: mergecraft
on:
  pull_request:
jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - uses: alexhawat/mergeCraft@v1
        env:
          LLM_PROVIDER_1: anthropic
          LLM_PROVIDER_1_API_KEY: ${{ secrets.LLM_PROVIDER_1_API_KEY }}
"""

#: A fixture document with registered provider rows and top-level model slugs.
#: The roster operations validate a chain slug against these rows, so tests that
#: exercise ``chain.assign`` / ``chain.add`` need a document whose slugs pass.
REGISTERED_CONFIG_YAML = """\
providers:
  - label: anthropic
    harness: opencode
    envIndex: 1
    models:
      - id: claude-sonnet
        modelIndex: 1
      - id: claude-haiku
        modelIndex: 2
      - id: claude-opus
        modelIndex: 3
models:
  - anthropic/claude-sonnet
  - anthropic/claude-haiku
  - anthropic/claude-opus
agents:
  reviewer:
    role: reviewer
    modelChain:
      - anthropic/claude-sonnet
  reviewer2:
    role: reviewer
    after: reviewer
    modelChain:
      - anthropic/claude-sonnet
      - anthropic/claude-haiku
  reviewer3:
    role: reviewer
    modelChain:
      - anthropic/claude-sonnet
  verifier:
    role: verifier
    modelChain:
      - anthropic/claude-sonnet
"""


def write_config(repo: Path, text: str = CONFIG_YAML) -> Path:
    """Write the fixture configuration under *repo* and return its path."""
    config_dir = repo / ".mergecraft"
    config_dir.mkdir(parents=True, exist_ok=True)
    path = config_dir / "config.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def write_workflow(repo: Path) -> Path:
    """Write the fixture workflow under *repo* and return its path."""
    workflow_dir = repo / ".github" / "workflows"
    workflow_dir.mkdir(parents=True, exist_ok=True)
    path = workflow_dir / "mergecraft.yml"
    path.write_text(WORKFLOW_YAML, encoding="utf-8")
    return path


def build_state(root: Path) -> Any:
    """Build the real :class:`FriendState` for *root* (product import here)."""
    from mergecraft.friend.state import FriendState
    from mergecraft.friend.workspaces import local_workspace

    workspace = local_workspace(root)
    assert workspace is not None
    return FriendState(token=TOKEN, port=PORT, workspaces=(workspace,))


class _LazyState:
    """A fixture value whose product object is built on first attribute use."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._state: Any = None

    def _inner(self) -> Any:
        if self._state is None:
            self._state = build_state(self._root)
        return self._state

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner(), name)


class _LazyClient:
    """A TestClient built on first request, so setup never imports the product."""

    def __init__(self, state: Any) -> None:
        self._state = state
        self._client: Any = None

    def _inner(self) -> Any:
        if self._client is None:
            from fastapi.testclient import TestClient

            from mergecraft.friend.server import create_friend_app

            self._client = TestClient(
                create_friend_app(self._state),
                base_url=f"http://127.0.0.1:{PORT}",
            )
        return self._client

    def close(self) -> None:
        """Close the underlying client when it was created."""
        if self._client is not None:
            self._client.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner(), name)


@pytest.fixture
def friend_repo(tmp_path: Path) -> Path:
    """A temporary git repository with a commented config and a wired workflow."""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    write_config(repo)
    write_workflow(repo)
    return repo


@pytest.fixture
def friend_state(friend_repo: Path) -> Any:
    """The server state for the fixture repository, built on first use."""
    return _LazyState(friend_repo)


class _LazyWorkspace:
    """The local workspace, resolved on first attribute use."""

    def __init__(self, state: Any) -> None:
        self._state = state
        self._workspace: Any = None

    def _inner(self) -> Any:
        if self._workspace is None:
            self._workspace = self._state.workspaces[0]
        return self._workspace

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner(), name)


@pytest.fixture
def workspace(friend_state: Any) -> Any:
    """The single local workspace of :func:`friend_state`, built on first use."""
    return _LazyWorkspace(friend_state)


@pytest.fixture
def auth() -> dict[str, str]:
    """The bearer header the page sends."""
    return {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def client(friend_state: Any) -> Any:
    """A TestClient addressed through the app's loopback origin, built on first request."""
    return _LazyClient(friend_state)
