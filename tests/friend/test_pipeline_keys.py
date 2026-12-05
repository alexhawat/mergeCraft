"""A pipeline carries a roster and nothing else (spec §10.2).

All product imports are deferred to the test body so the suite collects before
the library module exists (K-RED 3).
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

DOCUMENT: dict[str, Any] = {
    "trust": {"selfReview": "full", "agentSandbox": "same-repo"},
    "setupScript": "make setup",
    "runBounds": {"maxSeconds": 900},
    "agents": {
        "reviewer": {
            "role": "reviewer",
            "modelChain": ["anthropic/claude-sonnet"],
        },
        "verifier": {"role": "verifier", "modelChain": ["anthropic/claude-sonnet"]},
    },
    "models": ["anthropic/claude-sonnet"],
    "modelFallbacks": {"reviewer": ["anthropic/claude-haiku"]},
    "allowFallback": False,
    "modelPin": True,
    "review": {"rosterRequired": "marked", "fastPath": True, "maxReviewRounds": 2},
    "providers": [
        {
            "label": "anthropic",
            "harness": "opencode",
            "url": "https://example.invalid/v1",
            "envIndex": 3,
            "authKind": "api_key",
            "region": "us-east-1",
            "models": [{"id": "claude-sonnet", "modelIndex": 1}],
        }
    ],
}


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_pipeline_keys_keeps_only_the_roster_keys() -> None:
    from mergecraft.friend.library import pipeline_keys

    keys = pipeline_keys(DOCUMENT)
    assert set(keys) == {
        "agents",
        "models",
        "modelFallbacks",
        "allowFallback",
        "modelPin",
        "review",
        "providers",
    }
    assert keys["agents"] == DOCUMENT["agents"]
    assert keys["models"] == ["anthropic/claude-sonnet"]
    assert keys["modelFallbacks"] == {"reviewer": ["anthropic/claude-haiku"]}
    assert keys["allowFallback"] is False
    assert keys["modelPin"] is True
    assert keys["review"] == {"rosterRequired": "marked"}
    assert keys["providers"] == [{"label": "anthropic", "harness": "opencode"}]
    for forbidden in ("trust", "setupScript", "runBounds"):
        assert forbidden not in keys


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_pipeline_keys_does_not_mutate_the_input() -> None:
    from mergecraft.friend.library import pipeline_keys

    before = copy.deepcopy(DOCUMENT)
    keys = pipeline_keys(DOCUMENT)
    keys["agents"]["reviewer"]["modelChain"].append("anthropic/claude-opus")
    keys["providers"][0]["label"] = "changed"
    assert before == DOCUMENT


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_absent_keys_stay_absent() -> None:
    from mergecraft.friend.library import pipeline_keys

    assert pipeline_keys({"agents": {}}) == {"agents": {}}
    assert pipeline_keys({}) == {}
    assert pipeline_keys({"trust": {"selfReview": "off"}}) == {}


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_pipeline_keys_is_idempotent() -> None:
    from mergecraft.friend.library import pipeline_keys

    once = pipeline_keys(DOCUMENT)
    assert pipeline_keys(once) == once
