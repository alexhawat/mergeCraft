"""``document.check``: typed settings, roster, graph, wiring and writer limits."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from tests.friend.conftest import CONFIG_YAML, write_config


def _document(workspace: object) -> dict[str, Any]:
    from mergecraft.config.io import load_config_dict

    return load_config_dict(workspace.config_path)


def _check(workspace: object, document: dict[str, Any]) -> list[dict[str, Any]]:
    from mergecraft.friend.document import check

    return check(workspace, document)


def _messages(issues: list[dict[str, Any]]) -> str:
    return "\n".join(str(issue.get("message", "")) for issue in issues)


def _errors(issues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [issue for issue in issues if issue["severity"] == "error"]


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_valid_document_has_no_errors(workspace: object) -> None:
    issues = _check(workspace, _document(workspace))
    assert _errors(issues) == []


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_unknown_top_level_key_is_a_settings_error(workspace: object) -> None:
    document = _document(workspace)
    document["nonsense"] = True
    issues = _check(workspace, document)
    errors = [issue for issue in issues if issue["code"] == "settings"]
    assert errors
    assert any(issue["path"] == "nonsense" for issue in errors)


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_after_cycle_reports_the_graph_message(workspace: object) -> None:
    document = _document(workspace)
    document["agents"]["reviewer"]["after"] = "reviewer2"
    issues = _check(workspace, document)
    assert "after: cycle detected" in _messages(issues)


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_unknown_after_target(workspace: object) -> None:
    document = _document(workspace)
    document["agents"]["reviewer2"]["after"] = "ghost"
    issues = _check(workspace, document)
    assert "after: unknown agent" in _messages(issues)


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_bad_agent_name(workspace: object) -> None:
    document = _document(workspace)
    document["agents"]["Bad Name"] = {"role": "reviewer"}
    issues = _check(workspace, document)
    assert "invalid agent name" in _messages(issues)


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_second_orchestrator(workspace: object) -> None:
    document = _document(workspace)
    document["agents"]["orchestrator"] = {"role": "orchestrator"}
    document["agents"]["orchestrator2"] = {"role": "orchestrator"}
    issues = _check(workspace, document)
    assert "orchestrator may not be duplicated" in _messages(issues)


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_trust_change_on_commented_file_is_an_error(workspace: object) -> None:
    document = _document(workspace)
    document["trust"] = {"selfReview": "full", "agentSandbox": "dispatch"}
    issues = _check(workspace, document)
    assert "refusing to rewrite" in _messages(issues)


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_trust_change_on_plain_file_is_allowed(workspace: object, friend_repo: Path) -> None:
    plain = "\n".join(line for line in CONFIG_YAML.splitlines() if not line.strip().startswith("#"))
    config_path = write_config(friend_repo, plain + "\n")
    from mergecraft.friend.workspaces import local_workspace

    plain_workspace = local_workspace(config_path.parent.parent)
    assert plain_workspace is not None
    document = _document(plain_workspace)
    document["trust"] = {"selfReview": "full", "agentSandbox": "dispatch"}
    issues = _check(plain_workspace, document)
    assert "refusing to rewrite" not in _messages(issues)


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_changed_block_with_comments_warns_with_the_count(workspace: object) -> None:
    document = _document(workspace)
    document["agents"]["reviewer"]["budget"] = 3
    issues = _check(workspace, document)
    warnings = [issue for issue in issues if issue["code"] == "comments-removed"]
    assert warnings
    assert warnings[0]["severity"] == "warning"
    assert "1" in warnings[0]["message"]


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_unwired_model_is_a_warning_without_a_fix(workspace: object) -> None:
    document = _document(workspace)
    document["agents"]["reviewer"]["modelChain"] = ["openai/gpt-5"]
    issues = _check(workspace, document)
    warnings = [issue for issue in issues if issue["code"] == "unwired-model"]
    assert warnings
    assert warnings[0]["severity"] == "warning"
    assert warnings[0]["fix"] is None


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_issues_are_collected_not_first_only(workspace: object) -> None:
    document = _document(workspace)
    document["nonsense"] = True
    document["agents"]["reviewer"]["after"] = "reviewer2"
    issues = _check(workspace, document)
    assert any(item["path"] == "nonsense" for item in issues)
    assert "after: cycle detected" in _messages(issues)


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_messages_are_the_underlying_text(workspace: object) -> None:
    from mergecraft.config.roster_graph import AfterEdge, RosterGraphError, validate_after_graph

    document = _document(workspace)
    document["agents"]["reviewer"]["after"] = "reviewer2"
    issues = _check(workspace, document)

    nodes = tuple(
        AfterEdge(name=name, after=(entry or {}).get("after"))
        for name, entry in document["agents"].items()
    )
    with pytest.raises(RosterGraphError) as raised:
        validate_after_graph(nodes)
    assert str(raised.value) in _messages(issues)


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_check_does_not_mutate_the_document(workspace: object) -> None:
    document = _document(workspace)
    snapshot = copy.deepcopy(document)
    _check(workspace, document)
    assert document == snapshot
