"""The stage table and the summaries the server sends (spec §4.3, §6.3)."""

from __future__ import annotations

from typing import Any

import pytest

STAGE_IDS = ["event", "trust", "gates", "analyzers", "context", "verdict", "publish"]


def _stages() -> tuple[Any, ...]:
    from mergecraft.friend.stages import STAGES

    return STAGES


def _by_id() -> dict[str, Any]:
    return {stage.id: stage for stage in _stages()}


def _resolve(schema: dict[str, Any], path: str) -> dict[str, Any]:
    defs = schema.get("$defs", {})
    node = schema
    for part in path.split("."):
        if "$ref" in node:
            node = defs[node["$ref"].rsplit("/", 1)[-1]]
        node = node["properties"][part]
    if "$ref" in node:
        node = defs[node["$ref"].rsplit("/", 1)[-1]]
    return node


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_stage_ids_and_order_unchanged() -> None:
    assert [stage.id for stage in _stages()] == STAGE_IDS


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_every_key_is_a_settings_field_or_nested_field() -> None:
    from mergecraft.config.settings import RepoSettings

    schema = RepoSettings.model_json_schema(by_alias=True)
    unresolved = [
        (stage.id, key)
        for stage in _stages()
        for key in stage.keys
        if not isinstance(_resolve(schema, key), dict)
    ]
    assert unresolved == []


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_event_and_context_are_not_editable() -> None:
    stages = _by_id()
    for stage_id in ("event", "context"):
        assert stages[stage_id].editable is False
        assert stages[stage_id].keys == ()


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_trust_summary() -> None:
    from mergecraft.friend.stages import trust_summary

    assert (
        trust_summary({"trust": {"agentSandbox": "full", "selfReview": "analyzers"}})
        == "full: analyzers"
    )
    assert trust_summary({}) == "dispatch: off"


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_gates_summary_follows_fast_path() -> None:
    from mergecraft.friend.stages import gates_summary

    assert gates_summary({"review": {"fastPath": {"enabled": True}}}) == "fast path on"
    assert gates_summary({"review": {"fastPath": {"enabled": False}}}) == "fast path off"
    assert gates_summary({}) == "fast path off"


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_analyzers_summary_counts() -> None:
    from mergecraft.friend.stages import analyzers_summary

    from mergecraft.analyzers.registry import load_catalog

    total = len(load_catalog())
    disabled = analyzers_summary({"analyzers": {"enabled": False}})
    assert disabled == f"0 of {total} on"
    base = analyzers_summary({})
    assert base.endswith(f"of {total} on")
    default_on = next(
        manifest.id for manifest in load_catalog() if manifest.default_enabled is True
    )
    without_one = analyzers_summary({"analyzers": {"overrides": {default_on: {"enabled": False}}}})
    assert without_one == f"{int(base.split()[0]) - 1} of {total} on"


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_verdict_summary() -> None:
    from mergecraft.friend.stages import verdict_summary

    assert verdict_summary({"gates": {"terminal_verdict": "shadow"}}) == "block at shadow"
    assert verdict_summary({}) == "block at enforce"


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_publish_summary_mentions_approve_when_enabled() -> None:
    from mergecraft.friend.stages import publish_summary

    assert publish_summary({}) == "comments + check"
    assert publish_summary({"prApproveEnabled": True}) == "comments + check + approve"


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_summaries_are_at_most_28_characters() -> None:
    from mergecraft.friend.stages import summaries

    values = summaries(
        {
            "trust": {"agentSandbox": "danger-full-access", "selfReview": "analyzers"},
            "review": {"fastPath": {"enabled": True}},
            "analyzers": {"enabled": True},
            "gates": {"terminal_verdict": "shadow"},
            "prApproveEnabled": True,
        }
    )
    assert set(values) == set(STAGE_IDS)
    assert {stage_id: len(value) for stage_id, value in values.items() if len(value) > 28} == {}


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_summary_of_an_invalid_document_does_not_raise() -> None:
    from mergecraft.friend.stages import summaries

    values = summaries(
        {"trust": 3, "review": "nope", "analyzers": "x", "gates": [], "prApproveEnabled": "yes"}
    )
    assert set(values) == set(STAGE_IDS)
    assert all(isinstance(value, str) for value in values.values())
