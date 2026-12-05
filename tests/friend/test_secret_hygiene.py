"""K-LOCAL 5: the pasted key has one way in and no way out."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.friend.conftest import write_config
from tests.friend.support_github import CONFIG_PATH, WORKFLOW_PATH

SECRET = "sk-test-DO-NOT-LEAK-7f3a"
MARK = "DO-NOT-LEAK"

CONFIG = """\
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


def _local_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    write_config(repo, CONFIG)
    workflow = repo / ".github" / "workflows" / "mergecraft.yml"
    workflow.parent.mkdir(parents=True, exist_ok=True)
    workflow.write_text(WORKFLOW, encoding="utf-8")
    return repo


def _open(client: Any, auth: dict[str, str]) -> dict[str, Any]:
    response = client.post("/api/repos/alex/sample/open", headers=auth)
    assert response.status_code == 200, response.text
    return response.json()


def _put(
    client: Any,
    auth: dict[str, str],
    workspace_id: str,
    *,
    value: str = SECRET,
    scope: str = "github",
) -> Any:
    return client.put(
        f"/api/workspaces/{workspace_id}/credentials/deepseek",
        headers=auth,
        json={"value": value, "scope": scope},
    )


def _github_repo(github: Any) -> None:
    github.add_repo("alex/sample", files={CONFIG_PATH: CONFIG, WORKFLOW_PATH: WORKFLOW})


def _records() -> tuple[list[str], int]:
    from loguru import logger

    records: list[str] = []
    handler = logger.add(lambda message: records.append(str(message)), level=0, colorize=False)
    return records, handler


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_the_value_is_in_no_response_body(
    client_with_github: Any, github: Any, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _github_repo(github)
    monkeypatch.setattr("mergecraft.friend.api.credentials.set_gh_secret", lambda **kwargs: True)
    workspace = _open(client_with_github, auth)
    success = _put(client_with_github, auth, workspace["id"])
    assert success.status_code == 200
    assert MARK not in success.text
    for bad in ("line-one\n" + SECRET, "", "x" * 8193, "  " + SECRET + "  "):
        refused = _put(client_with_github, auth, workspace["id"], value=bad)
        assert refused.status_code == 400
        assert MARK not in refused.text
    status = client_with_github.get(f"/api/workspaces/{workspace['id']}/credentials", headers=auth)
    assert status.status_code == 200
    assert MARK not in status.text


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_the_value_is_in_no_log_record(
    client_with_github: Any, github: Any, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from loguru import logger

    _github_repo(github)
    monkeypatch.setattr("mergecraft.friend.api.credentials.set_gh_secret", lambda **kwargs: True)
    records, handler = _records()
    from loguru import logger as capture_logger

    capture_logger.info("hygiene-capture-control")
    try:
        workspace = _open(client_with_github, auth)
        _put(client_with_github, auth, workspace["id"])
        monkeypatch.setattr(
            "mergecraft.friend.api.credentials.set_gh_secret", lambda **kwargs: False
        )
        _put(client_with_github, auth, workspace["id"])
        monkeypatch.setattr(
            "mergecraft.friend.api.credentials.set_gh_secret",
            _raiser(RuntimeError(f"writer saw {SECRET}")),
        )
        _put(client_with_github, auth, workspace["id"])
    finally:
        logger.remove(handler)
    joined = "\n".join(records)
    assert any("hygiene-capture-control" in record for record in records)
    assert MARK not in joined


def _raiser(exc: Exception) -> Any:
    def _raise(**_kwargs: Any) -> bool:
        raise exc

    return _raise


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_the_value_is_only_in_subprocess_input(
    client_with_github: Any, github: Any, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.cli import auth_cmd

    _github_repo(github)
    seen: list[dict[str, Any]] = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.append({"argv": argv, **kwargs})
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(auth_cmd.subprocess, "run", run)
    workspace = _open(client_with_github, auth)
    response = _put(client_with_github, auth, workspace["id"])
    assert response.status_code == 200, response.text
    writes = [call for call in seen if call["argv"][:3] == ["gh", "secret", "set"]]
    assert len(writes) == 1
    assert writes[0]["input"] == SECRET
    assert all(SECRET not in argument for argument in writes[0]["argv"])
    environment = writes[0].get("env") or {}
    assert all(SECRET not in str(value) for value in environment.values())


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_the_value_is_in_no_exception_text(
    client_with_github: Any, github: Any, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from loguru import logger

    _github_repo(github)
    monkeypatch.setattr(
        "mergecraft.friend.api.credentials.set_gh_secret",
        _raiser(RuntimeError(f"writer saw {SECRET}")),
    )
    records, handler = _records()
    from loguru import logger as capture_logger

    capture_logger.info("hygiene-capture-control")
    try:
        workspace = _open(client_with_github, auth)
        response = _put(client_with_github, auth, workspace["id"])
    finally:
        logger.remove(handler)
    assert response.status_code == 502
    assert MARK not in response.text
    assert MARK not in "\n".join(records)


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_the_request_model_repr_hides_the_value() -> None:
    from mergecraft.friend.api.credentials import CredentialRequest

    model = CredentialRequest(value=SECRET, scope="local")
    assert MARK not in repr(model)
    assert "SecretStr" in repr(model) or "**" in repr(model)


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_no_file_written_by_the_editor_holds_the_value(
    friend_repo: Path,
    friend_state: Any,
    client: Any,
    auth: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _local_repo(friend_repo)
    monkeypatch.setattr("mergecraft.friend.api.credentials.write_env_value", lambda *a, **k: True)
    response = _put(client, auth, "local", scope="local")
    assert response.status_code == 200, response.text
    roots = [friend_repo]
    remote_root = getattr(friend_state, "remote_root", None)
    if remote_root is not None:
        roots.append(remote_root())
    offenders = [
        str(path)
        for root in roots
        for path in root.rglob("*")
        if path.is_file()
        and path.suffix not in {".pyc"}
        and MARK in path.read_text(encoding="utf-8", errors="ignore")
    ]
    assert offenders == []
