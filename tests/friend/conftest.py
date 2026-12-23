"""Shared fixtures for the ``mergecraft friend`` test package.

The product package does not exist in the RED wave. Every product import is
deferred to first use inside a test body, so the suite collects and the red
lands on the assertion or the lazy import itself, never on collection.
"""

from __future__ import annotations

import inspect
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


def build_state(
    root: Path,
    *,
    github: Any = None,
    clones: Any = None,
    library_dir: Path | None = None,
) -> Any:
    """Build the real :class:`FriendState` for *root* (product import here).

    *github* is the fake client a test passes; without one the state gets the
    unavailable client, so no test ever starts ``gh`` or reaches the network.
    *library_dir* is the saved-pipeline directory a test owns.
    """
    from mergecraft.friend.state import FriendState
    from mergecraft.friend.workspaces import local_workspace
    from tests.friend.support_github import UnavailableGitHub

    workspace = local_workspace(root)
    workspaces = (workspace,) if workspace is not None else ()
    kwargs: dict[str, Any] = {"token": TOKEN, "port": PORT, "workspaces": workspaces}
    parameters = inspect.signature(FriendState).parameters
    if "github" in parameters:
        kwargs["github"] = github if github is not None else UnavailableGitHub()
    if "clones" in parameters:
        kwargs["clones"] = clones or {}
    if "library_dir" in parameters and library_dir is not None:
        kwargs["library_dir"] = library_dir
    return FriendState(**kwargs)


def add_clone(state: Any, repo: str, workspace: Any) -> None:
    """Record *workspace* as the local clone of *repo* in *state*."""
    index = getattr(state, "clones", None)
    assert isinstance(index, dict), "the server state keeps a clone index"
    index[repo.lower()] = workspace


def build_client(state: Any) -> Any:
    """A TestClient for *state*, addressed through the app's loopback origin."""
    from fastapi.testclient import TestClient

    from mergecraft.friend.server import create_friend_app

    return TestClient(
        create_friend_app(state),
        base_url=f"http://127.0.0.1:{PORT}",
    )


class _LazyState:
    """A fixture value whose product object is built on first attribute use."""

    def __init__(self, root: Path, *, github: Any = None, library_dir: Path | None = None) -> None:
        self._root = root
        self._github = github
        self._library_dir = library_dir
        self._state: Any = None

    def _inner(self) -> Any:
        if self._state is None:
            self._state = build_state(
                self._root,
                github=self._github,
                library_dir=self._library_dir,
            )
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
def friend_state(friend_repo: Path, library_dir: Path) -> Any:
    """The server state for the fixture repository, built on first use."""
    return _LazyState(friend_repo, library_dir=library_dir)


@pytest.fixture
def library_dir(tmp_path: Path) -> Path:
    """A saved-pipeline directory the test owns, created by the first write."""
    return tmp_path / "library"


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


@pytest.fixture
def github() -> Any:
    """An empty in-memory GitHub the test fills with repositories."""
    from tests.friend.support_github import FakeGitHub

    return FakeGitHub()


@pytest.fixture
def state_with_github(friend_repo: Path, github: Any) -> Any:
    """The server state whose client is *github*, built on first attribute use."""
    return _LazyState(friend_repo, github=github)


@pytest.fixture
def client_with_github(state_with_github: Any) -> Any:
    """A TestClient whose server talks to :func:`github`."""
    return _LazyClient(state_with_github)


def git_repo_with_origin(path: Path, origin: str) -> Path:
    """Create a git repository at *path* whose ``origin`` is *origin*."""
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=path, check=True)
    subprocess.run(["git", "remote", "add", "origin", origin], cwd=path, check=True)
    return path


@pytest.fixture(scope="module")
def served_assets(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Snapshot the bytes returned by the real editor, including nested modules."""
    from mergecraft.friend.server import static_directory

    root = static_directory()
    destination = tmp_path_factory.mktemp("served")
    with build_client(build_state(tmp_path_factory.mktemp("workspace"))) as browser:
        assets = sorted(path for path in root.rglob("*") if path.is_file())
        assert assets
        for path in assets:
            relative = path.relative_to(root)
            response = browser.get("/" + relative.as_posix())
            response.raise_for_status()
            assert response.content == path.read_bytes(), relative
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(response.content)
    return destination
