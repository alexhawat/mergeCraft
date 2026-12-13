"""``PUT …/credentials/{provider}``: the write-only key route (spec §5.6, §9)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.friend.conftest import write_config
from tests.friend.support_github import CONFIG_PATH, WORKFLOW_PATH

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

GOOGLE_CONFIG = """\
providers:
  - label: anthropic
    harness: opencode
    envIndex: 1
    authKind: oauth
agents:
  reviewer:
    role: reviewer
    modelChain:
      - anthropic/claude-sonnet
  reviewer2:
    role: reviewer
    after: reviewer
    modelChain:
      - google/gemini-pro
  verifier:
    role: verifier
    modelChain:
      - anthropic/claude-sonnet
"""

WORKFLOW = """\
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

SECRET = "sk-test-DO-NOT-LEAK-7f3a"
DEEPSEEK_SECRET = "LLM_PROVIDER_2_API_KEY"


def _prepared(repo: Path, config: str = ROUTE_CONFIG) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    write_config(repo, config)
    workflow = repo / ".github" / "workflows" / "mergecraft.yml"
    workflow.parent.mkdir(parents=True, exist_ok=True)
    workflow.write_text(WORKFLOW, encoding="utf-8")
    return repo


def _put(
    client: Any,
    auth: dict[str, str],
    workspace_id: str,
    provider: str,
    *,
    value: str = SECRET,
    scope: str = "github",
) -> Any:
    return client.put(
        f"/api/workspaces/{workspace_id}/credentials/{provider}",
        headers=auth,
        json={"value": value, "scope": scope},
    )


def _open(client: Any, auth: dict[str, str]) -> dict[str, Any]:
    response = client.post(
        "/api/repos/alex/sample/open",
        headers=auth,
    )
    assert response.status_code == 200, response.text
    return response.json()


class _Recorder:
    def __init__(self, *, result: bool = True) -> None:
        self.calls: list[dict[str, Any]] = []
        self.result = result

    def secret(self, **kwargs: Any) -> bool:
        self.calls.append(dict(kwargs))
        return self.result

    def env(self, *args: Any) -> bool:
        self.calls.append({"args": args})
        return self.result


def test_github_scope_calls_the_secret_setter_once_per_name(
    client_with_github: Any, github: Any, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    github.add_repo("alex/sample", files={CONFIG_PATH: ROUTE_CONFIG, WORKFLOW_PATH: WORKFLOW})
    recorder = _Recorder()
    monkeypatch.setattr("mergecraft.friend.api.credentials.set_gh_secret", recorder.secret)
    workspace = _open(client_with_github, auth)
    response = _put(client_with_github, auth, workspace["id"], "deepseek")
    assert response.status_code == 200, response.text
    assert recorder.calls == [
        {"name": DEEPSEEK_SECRET, "value": SECRET, "repo_slug": "alex/sample"}
    ]
    assert response.json()["written"] == [DEEPSEEK_SECRET]


def test_github_scope_writes_every_name_for_a_built_in_provider(
    client_with_github: Any, github: Any, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    github.add_repo("alex/sample", files={CONFIG_PATH: GOOGLE_CONFIG, WORKFLOW_PATH: WORKFLOW})
    recorder = _Recorder()
    monkeypatch.setattr("mergecraft.friend.api.credentials.set_gh_secret", recorder.secret)
    workspace = _open(client_with_github, auth)
    response = _put(client_with_github, auth, workspace["id"], "google")
    assert response.status_code == 200, response.text
    names = [call["name"] for call in recorder.calls]
    assert names == ["GEMINI_API_KEY", "GOOGLE_GENERATIVE_AI_API_KEY"]
    assert response.json()["written"] == names


def test_local_scope_writes_the_env_file(
    friend_repo: Path,
    friend_state: Any,
    client: Any,
    auth: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _prepared(friend_repo)
    recorder = _Recorder()
    monkeypatch.setattr("mergecraft.friend.api.credentials.write_env_value", recorder.env)
    response = _put(client, auth, "local", "deepseek", scope="local")
    assert response.status_code == 200, response.text
    assert recorder.calls == [{"args": (friend_repo / ".env", DEEPSEEK_SECRET, SECRET)}]
    assert response.json()["written"] == [DEEPSEEK_SECRET]


def test_local_scope_on_a_remote_workspace_is_409(
    client_with_github: Any, github: Any, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    github.add_repo("alex/sample", files={CONFIG_PATH: ROUTE_CONFIG, WORKFLOW_PATH: WORKFLOW})
    monkeypatch.setattr(
        "mergecraft.friend.api.credentials.write_env_value",
        lambda *a, **k: pytest.fail("a remote workspace has no .env"),
    )
    workspace = _open(client_with_github, auth)
    response = _put(client_with_github, auth, workspace["id"], "deepseek", scope="local")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "local-not-available"


def test_both_scopes_write_both_targets(
    friend_repo: Path, friend_state: Any, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.friend.workspaces import Workspace
    from tests.friend.conftest import build_client, build_state

    _prepared(friend_repo)
    state = build_state(friend_repo)
    state.add_workspace(
        Workspace(
            id="both",
            kind="local",
            root=friend_repo,
            repo="alex/sample",
            label="both",
            writable=True,
        )
    )
    recorder = _Recorder()
    monkeypatch.setattr("mergecraft.friend.api.credentials.set_gh_secret", recorder.secret)
    monkeypatch.setattr("mergecraft.friend.api.credentials.write_env_value", recorder.env)
    response = _put(build_client(state), auth, "both", "deepseek", scope="both")
    assert response.status_code == 200, response.text
    assert recorder.calls == [
        {"name": DEEPSEEK_SECRET, "value": SECRET, "repo_slug": "alex/sample"},
        {"args": (friend_repo / ".env", DEEPSEEK_SECRET, SECRET)},
    ]


@pytest.mark.parametrize(
    "value",
    ["line-one\nline-two", "", "x" * 8193, "  padded  "],
)
def test_a_refused_value_is_400_and_never_echoed(
    friend_repo: Path, friend_state: Any, client: Any, auth: dict[str, str], value: str
) -> None:
    _prepared(friend_repo)
    response = _put(client, auth, "local", "deepseek", scope="local", value=value)
    assert response.status_code == 400
    leaked = value.strip() or "DO-NOT-LEAK"
    assert leaked not in response.text


def test_a_non_api_key_provider_is_409_terminal_required(
    friend_repo: Path, friend_state: Any, client: Any, auth: dict[str, str]
) -> None:
    _prepared(friend_repo)
    response = _put(client, auth, "local", "anthropic", scope="local")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "terminal-required"


def test_a_writer_failure_is_502_and_names_the_secret(
    client_with_github: Any, github: Any, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    github.add_repo("alex/sample", files={CONFIG_PATH: ROUTE_CONFIG, WORKFLOW_PATH: WORKFLOW})
    recorder = _Recorder(result=False)
    monkeypatch.setattr("mergecraft.friend.api.credentials.set_gh_secret", recorder.secret)
    workspace = _open(client_with_github, auth)
    response = _put(client_with_github, auth, workspace["id"], "deepseek")
    assert response.status_code == 502
    body = response.json()["error"]
    assert body["code"] == "write-failed"
    assert DEEPSEEK_SECRET in body["message"]
    assert SECRET not in response.text


def test_no_other_file_is_written(
    friend_repo: Path,
    friend_state: Any,
    client: Any,
    auth: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _prepared(friend_repo)
    config = friend_repo / ".mergecraft" / "config.yaml"
    workflow = friend_repo / ".github" / "workflows" / "mergecraft.yml"
    before = {path: path.read_bytes() for path in (config, workflow)}
    monkeypatch.setattr("mergecraft.friend.api.credentials.write_env_value", lambda *a, **k: True)
    for target in (
        "mergecraft.cli.provider_cmd._persist_indexed_credentials",
        "mergecraft.cli.roster_seed.seed_reviewer_p0_after_auth",
        "mergecraft.cli.workflow_cmd.wire_authenticated_provider",
    ):
        monkeypatch.setattr(target, _raise_if_called)
    response = _put(client, auth, "local", "deepseek", scope="local")
    assert response.status_code == 200, response.text
    assert {path: path.read_bytes() for path in (config, workflow)} == before


def _raise_if_called(*_args: Any, **_kwargs: Any) -> None:
    raise AssertionError("the key route must not touch the roster or the workflow")


def test_an_unknown_provider_is_404(
    friend_repo: Path, friend_state: Any, client: Any, auth: dict[str, str]
) -> None:
    _prepared(friend_repo)
    response = _put(client, auth, "local", "nosuch", scope="local")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "unknown-provider"


def test_the_route_needs_the_token(friend_repo: Path, friend_state: Any, client: Any) -> None:
    _prepared(friend_repo)
    assert (
        client.put(
            "/api/workspaces/local/credentials/deepseek",
            json={"value": SECRET, "scope": "local"},
        ).status_code
        == 401
    )


def test_github_scope_resolves_a_local_checkout_origin(
    tmp_path: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.friend.conftest import build_client, build_state, git_repo_with_origin

    repo = git_repo_with_origin(tmp_path / "repo", "https://github.com/acme/widgets.git")
    _prepared(repo)
    recorder = _Recorder()
    monkeypatch.setattr("mergecraft.friend.api.credentials.set_gh_secret", recorder.secret)
    response = _put(build_client(build_state(repo)), auth, "local", "deepseek")
    assert response.status_code == 200, response.text
    assert recorder.calls[0]["repo_slug"] == "acme/widgets"


def test_github_scope_refuses_an_origin_that_is_not_github(
    tmp_path: Path, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.friend.conftest import build_client, build_state, git_repo_with_origin

    repo = git_repo_with_origin(
        tmp_path / "repo", "https://example.com/github.com/evil/widgets.git"
    )
    _prepared(repo)
    recorder = _Recorder()
    monkeypatch.setattr("mergecraft.friend.api.credentials.set_gh_secret", recorder.secret)
    response = _put(build_client(build_state(repo)), auth, "local", "deepseek")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "no-repository"
    assert recorder.calls == []
