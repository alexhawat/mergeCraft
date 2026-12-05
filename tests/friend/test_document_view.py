"""``document.view``: stages, agents, edges and levels the page draws."""

from __future__ import annotations

from typing import Any

import pytest


def _document(workspace: Any) -> dict[str, Any]:
    from mergecraft.config.io import load_config_dict

    return load_config_dict(workspace.config_path)


def _view(workspace: Any, document: dict[str, Any]) -> dict[str, Any]:
    from mergecraft.friend.document import view

    return view(workspace, document)


def _agents(view: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {agent["name"]: agent for agent in view["agents"]}


def test_stage_ids_in_run_order(workspace: Any) -> None:
    view = _view(workspace, _document(workspace))
    assert [stage["id"] for stage in view["stages"]] == [
        "event",
        "trust",
        "gates",
        "analyzers",
        "context",
        "verdict",
        "publish",
    ]


def test_stages_come_from_the_stage_table(workspace: Any) -> None:
    from mergecraft.friend.stages import STAGES

    view = _view(workspace, _document(workspace))
    assert [stage["id"] for stage in view["stages"]] == [stage.id for stage in STAGES]
    assert [stage["title"] for stage in view["stages"]] == [stage.title for stage in STAGES]


def test_stage_keys_match_the_table(workspace: Any) -> None:
    from mergecraft.friend.stages import STAGES

    view = _view(workspace, _document(workspace))
    by_id = {stage["id"]: stage for stage in view["stages"]}
    mismatched = {
        stage.id: by_id[stage.id]["keys"]
        for stage in STAGES
        if by_id[stage.id]["keys"] != list(stage.keys)
    }
    assert mismatched == {}


def test_agent_levels_match_dispatch_levels(workspace: Any) -> None:
    from mergecraft.config.roster_graph import AfterEdge, dispatch_levels

    view = _view(workspace, _document(workspace))
    agents = _agents(view)
    nodes = tuple(AfterEdge(name=name, after=agent["after"]) for name, agent in agents.items())
    expected = dispatch_levels(nodes)
    assert {name: agent["level"] for name, agent in agents.items()} == expected


def test_edges_follow_after(workspace: Any) -> None:
    view = _view(workspace, _document(workspace))
    assert {"from": "reviewer", "to": "reviewer2", "kind": "after"} in view["edges"]


def test_implicit_reviewer_and_verifier_are_listed_as_not_explicit(
    workspace: Any,
) -> None:
    document = {"trust": {"selfReview": "off"}}
    agents = _agents(_view(workspace, document))
    assert agents["reviewer"]["explicit"] is False
    assert agents["verifier"]["explicit"] is False


def test_last_required_binding_is_not_deletable(workspace: Any) -> None:
    agents = _agents(_view(workspace, _document(workspace)))
    assert agents["verifier"]["deletable"] is False
    assert agents["reviewer"]["deletable"] is True
    assert agents["reviewer2"]["deletable"] is True


def test_view_of_an_invalid_document_falls_back_to_explicit_entries(
    workspace: Any,
) -> None:
    document = {
        "agents": {
            "reviewer": {
                "role": "reviewer",
                "after": "ghost",
                "modelChain": ["anthropic/claude-sonnet"],
            }
        }
    }
    view = _view(workspace, document)
    assert [agent["name"] for agent in view["agents"]] == ["reviewer"]


def test_chain_entries_carry_slot_slug_provider_and_a_credential_state(
    workspace: Any,
) -> None:
    agents = _agents(_view(workspace, _document(workspace)))
    entry = agents["reviewer2"]["modelChain"][0]
    assert entry["slot"] == "p0"
    assert entry["slug"] == "anthropic/claude-sonnet"
    assert entry["provider"] == "anthropic"
    assert entry["credential"] in {"wired", "missing", "unknown"}


def test_view_has_a_layout_key(workspace: Any) -> None:
    view = _view(workspace, _document(workspace))
    assert "layout" in view
    assert set(view) == {"stages", "agents", "edges", "layout"}
    assert {"width", "height", "nodes", "paths"} <= set(view["layout"])


def test_same_document_same_view(workspace: Any) -> None:
    document = _document(workspace)
    assert _view(workspace, document) == _view(workspace, document)


def test_view_of_a_document_with_a_bad_value_still_draws(workspace: Any) -> None:
    document = _document(workspace)
    document["agents"]["reviewer"]["timeoutS"] = "not-a-number"
    agents = _agents(_view(workspace, document))
    assert agents["reviewer"]["timeoutS"] == 600
    assert set(agents) == {"reviewer", "reviewer2", "verifier"}


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_credential_is_wired_when_the_workflow_is_wired_and_github_is_unknown(
    workspace: Any,
) -> None:
    """Spec §4.3: a wired workflow with no repository answer reads ``wired``."""
    agents = _agents(_view(workspace, _document(workspace)))
    assert agents["reviewer"]["modelChain"][0]["credential"] == "wired"


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_credential_is_missing_when_the_workflow_does_not_wire_the_provider(
    workspace: Any,
) -> None:
    document = _document(workspace)
    document["agents"]["reviewer"]["modelChain"] = ["deepseek/deepseek-chat"]
    agents = _agents(_view(workspace, document))
    assert agents["reviewer"]["modelChain"][0]["credential"] == "missing"


def test_credential_is_unknown_without_a_workflow_file(workspace: Any) -> None:
    workspace.workflow_path.unlink()
    agents = _agents(_view(workspace, _document(workspace)))
    assert agents["reviewer"]["modelChain"][0]["credential"] == "unknown"
