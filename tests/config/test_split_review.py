"""Contract for repository-pinned split settings."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from mergecraft.analyzers.settings_pin import repo_settings_from_text
from mergecraft.config.settings import RepoSettings


def test_split_review_defaults_do_not_authorize_splits() -> None:
    review = RepoSettings().review
    assert "splitReview" in review.model_dump(by_alias=True)
    split = review.split_review
    assert split.mode == "off"
    assert split.threshold.hunks == 400
    assert split.max_parts == 20
    assert split.concurrency == 2
    assert split.max_runs == 24
    assert split.carry == "off"
    assert split.sizing == ".mergecraft/split-sizing.json"


@pytest.mark.parametrize("mode", ["off", "manual", "shadow", "auto"])
@pytest.mark.parametrize("carry", ["off", "unchangedFiles"])
def test_split_review_pinned_settings_round_trip(mode: str, carry: str) -> None:
    policy = {
        "mode": mode,
        "carry": carry,
        "threshold": {"hunks": 47},
        "maxParts": 4,
        "concurrency": 3,
        "maxRuns": 8,
        "sizing": ".mergecraft/other.json",
    }
    settings = repo_settings_from_text(json.dumps({"review": {"splitReview": policy}}))
    assert settings.review.model_dump(by_alias=True)["splitReview"] == policy


@pytest.mark.parametrize(
    "invalid",
    [
        {"enabled": True},
        {"mode": "automatic"},
        {"carry": "unchanged"},
        {"threshold": {"hunk": 1}},
        {"threshold": {"hunks": 0}},
        {"threshold": {"hunks": 50_001}},
        {"threshold": {"hunks": True}},
        {"maxParts": 1},
        {"maxParts": 21},
        {"concurrency": 0},
        {"concurrency": 21},
        {"concurrency": True},
        {"maxRuns": 0},
        {"maxRuns": 42},
        {"maxRuns": False},
        {"sizing": ""},
        {"sizing": " "},
        {"sizing": "./sizing.json"},
        {"sizing": "config//sizing.json"},
        {"sizing": "name\nsizing.json"},
        {"sizing": "../outside.json"},
        {"sizing": "/tmp/outside.json"},
        {"sizing": "sub/../../outside.json"},
        {"sizing": r"C:\outside.json"},
    ],
)
def test_split_review_refuses_invalid_settings(invalid: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        RepoSettings.model_validate({"review": {"splitReview": invalid}})


def test_yaml_off_stays_disabled() -> None:
    policy = repo_settings_from_text(
        "review:\n  splitReview:\n    mode: off\n    carry: off\n"
    ).review.split_review
    assert policy.mode == "off"
    assert policy.carry == "off"
