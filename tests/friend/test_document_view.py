"""``document.view``: stages, agents, edges and levels the page draws."""

from __future__ import annotations

from typing import Any

import pytest


def _document(workspace: object) -> dict[str, Any]:
    from mergecraft.config.io import load_config_dict

    return load_config_dict(workspace.config_path)


def _view(workspace: object, document: dict[str, Any]) -> dict[str, Any]:
    from mergecraft.friend.document import view

    return view(workspace, document)


def _agents(view: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {agent["name"]: agent for agent in view["agents"]}


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_stage_ids_in_run_order(workspace: object) -> None:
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


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_agent_levels_match_dispatch_levels(workspace: object) -> None:
    from mergecraft.config.roster_graph import AfterEdge, dispatch_levels

    view = _view(workspace, _document(workspace))
    agents = _agents(view)
    nodes = tuple(AfterEdge(name=name, after=agent["after"]) for name, agent in agents.items())
    expected = dispatch_levels(nodes)
    assert {name: agent["level"] for name, agent in agents.items()} == expected


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_edges_follow_after(workspace: object) -> None:
    view = _view(workspace, _document(workspace))
    assert {"from": "reviewer", "to": "reviewer2", "kind": "after"} in view["edges"]


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_implicit_reviewer_and_verifier_are_listed_as_not_explicit(
    workspace: object,
) -> None:
    document = {"trust": {"selfReview": "off"}}
    agents = _agents(_view(workspace, document))
    assert agents["reviewer"]["explicit"] is False
    assert agents["verifier"]["explicit"] is False


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_last_required_binding_is_not_deletable(workspace: object) -> None:
    agents = _agents(_view(workspace, _document(workspace)))
    assert agents["verifier"]["deletable"] is False
    assert agents["reviewer"]["deletable"] is True
    assert agents["reviewer2"]["deletable"] is True


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_view_of_an_invalid_document_falls_back_to_explicit_entries(
    workspace: object,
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


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_chain_entries_carry_slot_slug_provider_and_unknown_credential(
    workspace: object,
) -> None:
    agents = _agents(_view(workspace, _document(workspace)))
    assert agents["reviewer2"]["modelChain"] == [
        {
            "slot": "p0",
            "slug": "anthropic/claude-sonnet",
            "provider": "anthropic",
            "credential": "unknown",
        }
    ]


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_view_has_no_layout_key(workspace: object) -> None:
    view = _view(workspace, _document(workspace))
    assert "layout" not in view
    assert set(view) == {"stages", "agents", "edges"}


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_same_document_same_view(workspace: object) -> None:
    document = _document(workspace)
    assert _view(workspace, document) == _view(workspace, document)
