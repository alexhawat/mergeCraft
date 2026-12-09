"""``friend.credentials.status`` and its route: one row per roster provider."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.friend.conftest import TOKEN, build_state, write_config
from tests.friend.support_github import FakeGitHub

STATUS_CONFIG = """\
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
      - deepseek/deepseek-chat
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

WIRED_WORKFLOW = """\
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
          ANTHROPIC_API_KEY: ${{ secrets.LLM_PROVIDER_1_API_KEY }}
"""


def _repo(tmp_path: Path, *, workflow: str = WIRED_WORKFLOW) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    write_config(repo, STATUS_CONFIG)
    workflow_path = repo / ".github" / "workflows" / "mergecraft.yml"
    workflow_path.parent.mkdir(parents=True, exist_ok=True)
    workflow_path.write_text(workflow, encoding="utf-8")
    return repo


def _rows(workspace: Any, state: Any) -> dict[str, Any]:
    from mergecraft.friend.credentials import status

    return {row.provider: row for row in status(workspace, state)}


def _remote_workspace(repo: Path, *, repo_slug: str | None = "alex/sample") -> Any:
    from mergecraft.friend.workspaces import Workspace

    return Workspace(
        id="probe",
        kind="remote" if repo_slug else "local",
        root=repo,
        repo=repo_slug,
        label="probe",
        writable=False,
    )


def test_one_row_per_provider_named_by_the_roster(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    workspace = _remote_workspace(repo)
    rows = _rows(workspace, build_state(repo))
    assert list(rows) == ["anthropic", "deepseek"]
    assert "openai" not in rows


IMPLICIT_CONFIG = """\
models:
  - deepseek/deepseek-chat
providers:
  - label: deepseek
    harness: opencode
    envIndex: 2
    authKind: api_key
"""


def test_implicit_agents_are_reported_with_their_default_chain(tmp_path: Path) -> None:
    """A reviewer the config leaves implicit still runs, so its provider needs a credential."""
    repo = _repo(tmp_path)
    write_config(repo, IMPLICIT_CONFIG)
    workspace = _remote_workspace(repo)

    rows = _rows(workspace, build_state(repo))
    assert "deepseek" in rows
    assert rows["deepseek"].workflow == "missing"

    from mergecraft.config.io import load_config_dict
    from mergecraft.friend.credentials import effective_model_slots
    from mergecraft.friend.document import check

    document = load_config_dict(workspace.config_path)
    slots = effective_model_slots(document)
    assert ("reviewer", "p0", "deepseek/deepseek-chat") in slots
    unwired = [issue for issue in check(workspace, document) if issue["code"] == "unwired-model"]
    assert "agents.reviewer.modelChain.p0" in [issue["path"] for issue in unwired]


def test_workflow_is_wired_or_missing(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    rows = _rows(_remote_workspace(repo), build_state(repo))
    assert rows["anthropic"].workflow == "wired"
    assert rows["deepseek"].workflow == "missing"


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (["LLM_PROVIDER_1_CLAUDE_CODE_OAUTH_TOKEN"], "set"),
        ([], "missing"),
        (None, "unknown"),
    ],
)
def test_github_is_set_missing_or_unknown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answer: list[str] | None,
    expected: str,
) -> None:
    from mergecraft.friend import credentials

    repo = _repo(tmp_path)
    monkeypatch.setattr(credentials, "list_repo_secrets", lambda _repo: answer)
    credentials.clear_github_cache()
    rows = _rows(_remote_workspace(repo), build_state(repo, github=FakeGitHub()))
    assert rows["anthropic"].github == expected


def test_github_is_unknown_without_a_repository_and_never_asks_gh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.friend import credentials

    repo = _repo(tmp_path)
    calls: list[str] = []
    monkeypatch.setattr(credentials, "list_repo_secrets", lambda name: calls.append(name))
    rows = _rows(_remote_workspace(repo, repo_slug=None), build_state(repo, github=FakeGitHub()))
    assert rows["anthropic"].github == "unknown"
    assert calls == []


def test_github_is_unknown_when_the_client_is_unavailable(tmp_path: Path) -> None:
    from mergecraft.friend import credentials
    from tests.friend.support_github import UnavailableGitHub

    repo = _repo(tmp_path)
    credentials.clear_github_cache()
    state = build_state(repo, github=UnavailableGitHub())
    rows = _rows(_remote_workspace(repo), state)
    assert rows["anthropic"].github == "unknown"


def test_local_reads_the_env_file_beside_the_workspace(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / ".env").write_text("LLM_PROVIDER_2_API_KEY=placeholder\n", encoding="utf-8")
    rows = _rows(_remote_workspace(repo, repo_slug=None), build_state(repo))
    assert rows["deepseek"].local == "set"
    assert rows["anthropic"].local == "missing"


def test_local_never_reads_the_process_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "present-in-the-process")
    rows = _rows(_remote_workspace(repo, repo_slug=None), build_state(repo))
    assert rows["anthropic"].local == "missing"


def test_terminal_command_names_the_sign_in_for_a_non_api_key_provider(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path)
    rows = _rows(_remote_workspace(repo, repo_slug=None), build_state(repo))
    assert rows["deepseek"].terminal_command is None
    command = rows["anthropic"].terminal_command
    assert command == "mergecraft provider auth anthropic --scope both"


def test_an_overlay_workflow_counts_as_the_workflow(tmp_path: Path) -> None:
    repo = _repo(tmp_path, workflow=WIRED_WORKFLOW.replace("LLM_PROVIDER_2: deepseek", ""))
    workspace = _remote_workspace(repo, repo_slug=None)
    workspace.overlay["workflow_text"] = WIRED_WORKFLOW.replace(
        "          ANTHROPIC_API_KEY: ${{ secrets.LLM_PROVIDER_1_API_KEY }}\n",
        "          ANTHROPIC_API_KEY: ${{ secrets.LLM_PROVIDER_1_API_KEY }}\n"
        "          LLM_PROVIDER_2: deepseek\n"
        "          LLM_PROVIDER_2_API_KEY: ${{ secrets.LLM_PROVIDER_2_API_KEY }}\n",
    )
    rows = _rows(workspace, build_state(repo))
    assert rows["deepseek"].workflow == "wired"


def test_the_github_answer_is_cached_until_it_is_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.friend import credentials

    repo = _repo(tmp_path)
    calls: list[str] = []

    def answer(name: str) -> list[str]:
        calls.append(name)
        return ["ANTHROPIC_API_KEY"]

    monkeypatch.setattr(credentials, "list_repo_secrets", answer)
    credentials.clear_github_cache()
    workspace = _remote_workspace(repo)
    state = build_state(repo, github=FakeGitHub())
    _rows(workspace, state)
    _rows(workspace, state)
    assert calls == ["alex/sample"]
    credentials.clear_github_cache()
    _rows(workspace, state)
    assert calls == ["alex/sample", "alex/sample"]


def test_the_route_returns_names_only_and_needs_the_token(
    client: Any, auth: dict[str, str], workspace: Any
) -> None:
    without = client.get("/api/workspaces/local/credentials")
    assert without.status_code == 401
    response = client.get("/api/workspaces/local/credentials", headers=auth)
    assert response.status_code == 200
    rows = response.json()
    assert isinstance(rows, list)
    assert rows
    row = rows[0]
    assert set(row) == {
        "provider",
        "authKind",
        "secretNames",
        "workflow",
        "github",
        "local",
        "terminalCommand",
    }
    assert row["secretNames"]
    assert "placeholder-value" not in response.text
    assert TOKEN not in response.text


def _quiet_client(state: Any) -> Any:
    """A client that turns an unhandled server exception into a response."""
    from fastapi.testclient import TestClient

    from mergecraft.friend.server import create_friend_app
    from tests.friend.conftest import PORT

    return TestClient(
        create_friend_app(state),
        base_url=f"http://127.0.0.1:{PORT}",
        raise_server_exceptions=False,
    )


def test_a_non_utf8_workflow_leaves_the_status_routes_answering(
    friend_state: Any, auth: dict[str, str], friend_repo: Path
) -> None:
    """A workflow the reader cannot decode reports no wired providers, as before.

    The whole file used to be read through the confined reader, which decodes
    UTF-8, so an undecodable workflow turned the pipeline and credential routes
    into a bare 500 instead of the warning and the empty wiring they gave before.
    """
    workflow = friend_repo / ".github" / "workflows" / "mergecraft.yml"
    workflow.write_bytes(b"\xff\xfe\x00not utf-8 \xc3\x28\n")
    client = _quiet_client(friend_state)

    pipeline = client.get("/api/workspaces/local/pipeline", headers=auth)

    assert pipeline.status_code == 200, pipeline.text
    issues = pipeline.json()["issues"]
    assert any(item["code"] == "workflow" and item["severity"] == "warning" for item in issues), (
        issues
    )

    credentials = client.get("/api/workspaces/local/credentials", headers=auth)

    assert credentials.status_code == 200, credentials.text
    rows = {row["provider"]: row for row in credentials.json()}
    assert rows["anthropic"]["workflow"] == "missing"
