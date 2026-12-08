"""Roster operations: one ``apply`` per ``mergecraft agent`` edit (spec §5.3; D1-D7, D15)."""

from __future__ import annotations

import copy
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.friend.conftest import (
    REGISTERED_CONFIG_YAML,
    write_config,
    write_workflow,
)

SLUG = "anthropic/claude-sonnet"
SLUG2 = "anthropic/claude-haiku"
SLUG3 = "anthropic/claude-opus"

KIND_CREATE = "agent.create"
KIND_DELETE = "agent.delete"
KIND_RENAME = "agent.rename"
KIND_SET = "agent.set"
KIND_ASSIGN = "chain.assign"
KIND_ADD = "chain.add"
KIND_REMOVE = "chain.remove"
KIND_MOVE = "chain.move"


def _document() -> dict[str, Any]:
    loaded = yaml.safe_load(REGISTERED_CONFIG_YAML)
    assert isinstance(loaded, dict)
    return loaded


def _operations() -> Any:
    import importlib

    try:
        return importlib.import_module("mergecraft.friend.operations")
    except ImportError as exc:
        raise AssertionError(
            f"mergecraft.friend.operations is not implemented yet: {exc}"
        ) from None


def _apply_op(workspace: Any, document: dict[str, Any], op: dict[str, Any]) -> dict[str, Any]:
    kind = str(op["kind"])
    fields = {key: value for key, value in op.items() if key != "kind"}
    return _operations().apply(workspace, document, {"kind": kind, **fields})


def _apply(workspace: Any, document: dict[str, Any], kind: str, **fields: Any) -> dict[str, Any]:
    return _apply_op(workspace, document, {"kind": kind, **fields})


def _refusal(workspace: Any, document: dict[str, Any], kind: str, **fields: Any) -> str:
    operations = _operations()
    with pytest.raises(operations.OperationRefused) as raised:
        operations.apply(workspace, document, {"kind": kind, **fields})
    return str(raised.value)


def _agents(document: dict[str, Any]) -> dict[str, Any]:
    agents = document["agents"]
    assert isinstance(agents, dict)
    return agents


def _check_errors(workspace: Any, document: dict[str, Any]) -> list[dict[str, Any]]:
    from mergecraft.friend.document import check

    return [item for item in check(workspace, document) if item["severity"] == "error"]


def test_create_reviewer_adds_an_entry(workspace: Any) -> None:
    result = _apply(
        workspace,
        _document(),
        KIND_CREATE,
        name="reviewer4",
        role="reviewer",
        after="reviewer",
    )
    entry = _agents(result)["reviewer4"]
    assert entry["role"] == "reviewer"
    assert entry["after"] == "reviewer"


def test_create_with_null_name_picks_the_first_free_name(workspace: Any) -> None:
    document = _document()
    del _agents(document)["reviewer3"]
    before = set(_agents(document))
    result = _apply(workspace, document, KIND_CREATE, name=None, role="reviewer")
    assert set(_agents(result)) - before == {"reviewer3"}


def test_create_duplicate_is_refused(workspace: Any) -> None:
    message = _refusal(workspace, _document(), KIND_CREATE, name="reviewer2", role="reviewer")
    assert "agent 'reviewer2' already exists" in message


def test_create_bad_name_is_refused_with_the_cli_message(workspace: Any) -> None:
    from mergecraft.config.agent_roster import AgentRosterError, validate_agent_name

    with pytest.raises(AgentRosterError) as expected:
        validate_agent_name("Bad Name")
    message = _refusal(workspace, _document(), KIND_CREATE, name="Bad Name", role="reviewer")
    assert message == str(expected.value)


def test_second_orchestrator_is_refused_with_the_cli_message(workspace: Any) -> None:
    document = _document()
    _agents(document)["boss"] = {"role": "orchestrator", "modelChain": [SLUG]}
    message = _refusal(workspace, document, KIND_CREATE, name="orchestrator", role="orchestrator")
    assert "cannot create a second orchestrator" in message


def test_create_lens_agent_sets_the_lens(workspace: Any) -> None:
    result = _apply(
        workspace,
        _document(),
        KIND_CREATE,
        name="security2",
        role="reviewer",
        lens="security",
    )
    assert _agents(result)["security2"]["lens"] == "security"


def test_delete_last_reviewer_is_refused_with_the_cli_message(workspace: Any) -> None:
    document = _document()
    del _agents(document)["reviewer2"]
    del _agents(document)["reviewer3"]
    message = _refusal(workspace, document, KIND_DELETE, name="reviewer")
    assert "cannot delete the last 'reviewer' binding" in message


def test_delete_rewires_dependants(workspace: Any) -> None:
    document = _document()
    _agents(document)["reviewer3"]["after"] = "reviewer2"
    result = _apply(workspace, document, KIND_DELETE, name="reviewer2")
    assert "reviewer2" not in _agents(result)
    assert _agents(result)["reviewer3"]["after"] == "reviewer"


def test_delete_implicit_agent_is_refused(workspace: Any) -> None:
    document = {"trust": {"selfReview": "off"}}
    _refusal(workspace, document, KIND_DELETE, name="reviewer")


def test_rename_keeps_position_and_rewrites_after(workspace: Any) -> None:
    document = _document()
    _agents(document)["reviewer3"]["after"] = "reviewer2"
    result = _apply(workspace, document, KIND_RENAME, name="reviewer2", to="reviewer9")
    assert list(_agents(result)) == ["reviewer", "reviewer9", "reviewer3", "verifier"]
    assert _agents(result)["reviewer3"]["after"] == "reviewer9"
    assert _agents(result)["reviewer9"]["role"] == "reviewer"


def test_rename_primary_is_refused(workspace: Any) -> None:
    _refusal(workspace, _document(), KIND_RENAME, name="reviewer", to="primary")


def test_set_after_creating_a_cycle_is_refused_with_the_graph_message(
    workspace: Any,
) -> None:
    message = _refusal(
        workspace, _document(), KIND_SET, name="reviewer", field="after", value="reviewer2"
    )
    assert "after: cycle detected" in message


def test_set_after_null_removes_the_key(workspace: Any) -> None:
    result = _apply(workspace, _document(), KIND_SET, name="reviewer2", field="after", value=None)
    assert "after" not in _agents(result)["reviewer2"]


def test_set_after_unknown_agent_is_refused(workspace: Any) -> None:
    message = _refusal(
        workspace, _document(), KIND_SET, name="reviewer3", field="after", value="ghost"
    )
    assert "unknown after agent 'ghost'" in message


@pytest.mark.parametrize("timeout", [0, -1, 901])
def test_set_timeout_out_of_range_is_refused(workspace: Any, timeout: int) -> None:
    _refusal(workspace, _document(), KIND_SET, name="reviewer", field="timeoutS", value=timeout)


def test_set_timeout_in_range(workspace: Any) -> None:
    result = _apply(workspace, _document(), KIND_SET, name="reviewer", field="timeoutS", value=300)
    assert _agents(result)["reviewer"]["timeoutS"] == 300


def test_set_required(workspace: Any) -> None:
    result = _apply(workspace, _document(), KIND_SET, name="reviewer", field="required", value=True)
    assert _agents(result)["reviewer"]["required"] is True


def test_set_unknown_lens_is_refused(workspace: Any) -> None:
    _refusal(
        workspace,
        _document(),
        KIND_SET,
        name="reviewer",
        field="lens",
        value="no-such-lens",
    )


def test_assign_p0_replaces_the_primary(workspace: Any) -> None:
    result = _apply(
        workspace,
        _document(),
        KIND_ASSIGN,
        name="reviewer2",
        slot="p0",
        slug=SLUG3,
    )
    assert _agents(result)["reviewer2"]["modelChain"] == [SLUG3, SLUG2]


def test_assign_past_the_end_is_refused_naming_the_next_slot(workspace: Any) -> None:
    message = _refusal(
        workspace,
        _document(),
        KIND_ASSIGN,
        name="reviewer2",
        slot="p5",
        slug=SLUG3,
    )
    assert "next assignable slot is p2" in message


def test_add_duplicate_is_a_no_op(workspace: Any) -> None:
    document = _document()
    result = _apply(workspace, document, KIND_ADD, name="reviewer2", slug=SLUG)
    assert result == document


@pytest.mark.xfail(
    reason="green after W2: credentialEnv length is validated on an edit",
    strict=True,
)
def test_chain_add_on_a_bound_entry_is_refused_with_the_length_message(
    workspace: Any,
) -> None:
    """Adding a model to a chain without a name would split the two lists (D13)."""
    document = _document()
    _agents(document)["reviewer2"]["credentialEnv"] = ["REVIEW_KEY_0", "REVIEW_KEY_1"]
    message = _refusal(workspace, document, KIND_ADD, name="reviewer2", slug=SLUG3)
    assert "credentialEnv" in message
    assert "2" in message
    assert "3" in message


def test_remove_compacts_the_chain(workspace: Any) -> None:
    result = _apply(workspace, _document(), KIND_REMOVE, name="reviewer2", slot="p0")
    assert _agents(result)["reviewer2"]["modelChain"] == [SLUG2]


def test_move_reorders_and_stays_dense(workspace: Any) -> None:
    result = _apply(
        workspace, _document(), KIND_MOVE, name="reviewer2", **{"from": "p0", "to": "p1"}
    )
    assert _agents(result)["reviewer2"]["modelChain"] == [SLUG2, SLUG]


def test_unregistered_slug_is_refused(workspace: Any) -> None:
    message = _refusal(workspace, _document(), KIND_ADD, name="reviewer3", slug="acme/mystery")
    assert "unknown provider" in message


def test_operation_on_an_implicit_agent_materialises_its_entry_first(
    workspace: Any,
) -> None:
    document = _document()
    del document["agents"]
    result = _apply(workspace, document, KIND_SET, name="reviewer", field="timeoutS", value=300)
    reviewer = _agents(result)["reviewer"]
    assert reviewer["role"] == "reviewer"
    assert reviewer["modelChain"]
    assert reviewer["timeoutS"] == 300
    assert "verifier" not in _agents(result)


def _view_agents(workspace: Any, document: dict[str, Any]) -> dict[str, dict[str, Any]]:
    from mergecraft.friend.document import view

    return {str(agent["name"]): agent for agent in view(workspace, document)["agents"]}


def test_implicit_reviewer_keeps_its_own_chain_beside_a_custom_reviewer(workspace: Any) -> None:
    """A custom reviewer must not lend its chain or ``after`` to the implicit one."""
    document = _document()
    del document["agents"]
    before = _view_agents(workspace, document)["reviewer"]
    assert before["modelChain"]

    added = _apply(workspace, document, KIND_CREATE, name="reviewer2", role="reviewer")
    agents = _view_agents(workspace, added)
    assert agents["reviewer"]["explicit"] is False
    assert agents["reviewer"]["modelChain"] == before["modelChain"]
    assert agents["reviewer"]["after"] is None
    assert agents["reviewer2"]["modelChain"] == []


def test_running_after_the_implicit_reviewer_writes_its_real_chain(workspace: Any) -> None:
    document = _document()
    del document["agents"]
    expected = [
        entry["slug"] for entry in _view_agents(workspace, document)["reviewer"]["modelChain"]
    ]
    assert expected

    added = _apply(workspace, document, KIND_CREATE, name="reviewer2", role="reviewer")
    result = _apply(workspace, added, KIND_SET, name="reviewer2", field="after", value="reviewer")

    assert _agents(result)["reviewer"]["modelChain"] == expected
    assert _agents(result)["reviewer2"]["after"] == "reviewer"
    agents = _view_agents(workspace, result)
    assert agents["reviewer"]["level"] == 0
    assert agents["reviewer2"]["level"] == 1
    roster_errors = [
        item
        for item in _check_errors(workspace, result)
        if item["code"] in {"roster", "graph", "settings"}
    ]
    assert roster_errors == []


def test_input_document_is_not_mutated(workspace: Any) -> None:
    document = _document()
    snapshot = copy.deepcopy(document)
    _apply(workspace, document, KIND_CREATE, name="reviewer4", role="reviewer")
    assert document == snapshot


ACCEPTED_CASES: tuple[tuple[str, dict[str, Any]], ...] = (
    (KIND_CREATE, {"name": "reviewer4", "role": "reviewer", "after": "reviewer"}),
    (KIND_DELETE, {"name": "reviewer3"}),
    (KIND_RENAME, {"name": "reviewer3", "to": "reviewer9"}),
    (KIND_SET, {"name": "reviewer2", "field": "after", "value": None}),
    (KIND_SET, {"name": "reviewer", "field": "required", "value": True}),
    (KIND_SET, {"name": "reviewer", "field": "timeoutS", "value": 300}),
    (KIND_ASSIGN, {"name": "reviewer2", "slot": "p0", "slug": SLUG3}),
    (KIND_ADD, {"name": "reviewer3", "slug": SLUG3}),
    (KIND_REMOVE, {"name": "reviewer2", "slot": "p1"}),
    (KIND_MOVE, {"name": "reviewer2", "from": "p0", "to": "p1"}),
)


@pytest.mark.parametrize(("kind", "fields"), ACCEPTED_CASES)
def test_result_passes_check_without_errors(
    workspace: Any, kind: str, fields: dict[str, Any]
) -> None:
    # Start from the same document on disk, so the writer check compares like
    # with like and only an error the operation really introduces shows up.
    write_config(workspace.root, REGISTERED_CONFIG_YAML)
    result = _apply(workspace, _document(), kind, **fields)
    assert _check_errors(workspace, result) == []


def _write_repo(root: Path, *, workflow: bool) -> Path:
    root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    write_config(root, REGISTERED_CONFIG_YAML)
    if workflow:
        write_workflow(root)
    return root


EQUIVALENCE_CASES: tuple[tuple[list[str], dict[str, Any]], ...] = (
    (
        ["agent", "create", "reviewer4", "--role", "reviewer", "--after", "reviewer"],
        {"kind": KIND_CREATE, "name": "reviewer4", "role": "reviewer", "after": "reviewer"},
    ),
    (
        ["agent", "delete", "reviewer3"],
        {"kind": KIND_DELETE, "name": "reviewer3"},
    ),
    (
        ["agent", "assign-model", "reviewer2", "p0", SLUG3],
        {"kind": KIND_ASSIGN, "name": "reviewer2", "slot": "p0", "slug": SLUG3},
    ),
    (
        ["agent", "add-model", "reviewer3", SLUG3],
        {"kind": KIND_ADD, "name": "reviewer3", "slug": SLUG3},
    ),
    (
        ["agent", "remove-model", "reviewer2", "p1"],
        {"kind": KIND_REMOVE, "name": "reviewer2", "slot": "p1"},
    ),
    (
        ["agent", "set-after", "reviewer3", "reviewer"],
        {"kind": KIND_SET, "name": "reviewer3", "field": "after", "value": "reviewer"},
    ),
)


@pytest.mark.parametrize(("argv", "op"), EQUIVALENCE_CASES)
def test_operation_matches_the_cli_config(
    tmp_path: Path, argv: list[str], op: dict[str, Any]
) -> None:
    from typer.testing import CliRunner

    from mergecraft.cli.app import app
    from mergecraft.config.io import load_config_dict
    from mergecraft.friend.document import file_hashes, save
    from mergecraft.friend.workspaces import local_workspace

    cli_repo = _write_repo(tmp_path / "cli-repo", workflow=True)
    op_repo = _write_repo(tmp_path / "op-repo", workflow=False)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [*argv, "--cwd", str(cli_repo)],
        env={"TERM": "dumb", "NO_COLOR": "1"},
    )
    assert result.exit_code == 0, result.stdout + result.stderr

    workspace = local_workspace(op_repo)
    assert workspace is not None
    document = load_config_dict(workspace.config_path)
    updated = _apply_op(workspace, document, op)
    save(workspace, updated, file_hashes(workspace))

    assert load_config_dict(workspace.config_path) == load_config_dict(
        cli_repo / ".mergecraft" / "config.yaml"
    )
