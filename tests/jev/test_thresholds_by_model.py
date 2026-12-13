"""Per decision-model Jev confidence floors (issue #1645)."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from mergecraft.config.settings import JevSettings, RepoSettings, default_settings
from mergecraft.jev.architecture import confidence_floor, route_choice
from mergecraft.jev.pack_registry import DEFAULT_THRESHOLDS
from mergecraft.jev.policy import bucket_confidence, iter_thresholds

PINNED = default_settings().jev.model
OTHER = "decider-flash-2.1"


def _settings(by_model: dict[str, dict[str, float]], **jev: Any) -> RepoSettings:
    return RepoSettings.model_validate({"jev": {"thresholdsByModel": by_model, **jev}})


def _escalates(settings: RepoSettings, *, model: str, confidence: float) -> bool:
    floor = settings.jev.threshold("unit/v1.certain", model=model)
    assert floor is not None
    return route_choice(
        choice="defective",
        confidence=confidence,
        act_on=frozenset({"defective"}),
        floor=floor,
    )


def test_no_model_has_an_override_by_default() -> None:
    jev = default_settings().jev
    shared = {key: DEFAULT_THRESHOLDS[key] for key in jev.thresholds}
    assert jev.thresholds_by_model == {}
    assert jev.thresholds == shared
    assert {key: jev.threshold(key) for key in shared} == shared
    assert {key: jev.threshold(key, model=OTHER) for key in shared} == shared


@pytest.mark.parametrize("score", [0.0, 0.59, 0.6, 0.75, 0.89, 0.9, 0.92, 1.0])
def test_an_empty_map_leaves_every_decision_where_it_was(score: float) -> None:
    configured = _settings({})
    assert bucket_confidence(score, settings=configured) == bucket_confidence(
        score, settings=default_settings()
    )
    assert list(iter_thresholds(configured)) == list(iter_thresholds(default_settings()))


def test_two_models_can_disagree_on_the_same_score() -> None:
    settings = _settings(
        {
            PINNED: {"unit/v1.certain": 0.95},
            OTHER: {"unit/v1.certain": 0.8},
        }
    )
    assert _escalates(settings, model=PINNED, confidence=0.85) is False
    assert _escalates(settings, model=OTHER, confidence=0.85) is True


def test_a_model_without_an_entry_reads_the_shared_value() -> None:
    settings = _settings({OTHER: {"unit/v1.certain": 0.7}})
    assert settings.jev.threshold("unit/v1.certain", model="never-configured-1.0") == 0.9
    assert _escalates(settings, model="never-configured-1.0", confidence=0.85) is False
    assert _escalates(settings, model="never-configured-1.0", confidence=0.9) is True


def test_an_entry_overrides_only_the_floors_it_names() -> None:
    settings = _settings(
        {PINNED: {"unit/v1.certain": 0.95}},
        thresholds={"unit/v1.likely": 0.7, "lens/v1.likely": 0.65},
    )
    jev = settings.jev
    assert jev.threshold("unit/v1.certain") == 0.95
    assert jev.threshold("unit/v1.likely") == 0.7
    assert jev.threshold("lens/v1.likely") == 0.65
    assert jev.threshold("evidence/v1.relation") is None


def test_the_running_model_s_entry_moves_the_unit_buckets() -> None:
    settings = _settings({PINNED: {"unit/v1.certain": 0.95, "unit/v1.likely": 0.75}})
    assert bucket_confidence(0.92, settings=settings) == "likely"
    assert bucket_confidence(0.95, settings=settings) == "certain"
    assert bucket_confidence(0.74, settings=settings) == "possible"
    values = {(item.pack_id, item.name): item.value for item in iter_thresholds(settings)}
    assert values[("unit/v1", "certain")] == 0.95
    assert values[("unit/v1", "likely")] == 0.75


def test_the_running_model_s_entry_moves_the_lens_and_evidence_floors() -> None:
    from mergecraft.jev.questions import _lens_confidence_floor

    settings = _settings({PINNED: {"lens/v1.likely": 0.8, "evidence/v1.relation": 0.7}})
    assert _lens_confidence_floor(settings) == 0.8
    values = {(item.pack_id, item.name): item.value for item in iter_thresholds(settings)}
    assert values[("lens/v1", "likely")] == 0.8
    assert (
        confidence_floor(
            stakes="read_only", settings=settings, threshold_key="evidence/v1.relation"
        )
        == 0.7
    )


def test_another_model_s_entry_does_not_move_the_running_model() -> None:
    settings = _settings(
        {
            OTHER: {
                "unit/v1.certain": 0.99,
                "unit/v1.likely": 0.98,
                "lens/v1.likely": 0.97,
                "evidence/v1.relation": 0.96,
            }
        }
    )
    assert settings.jev.model == PINNED
    assert bucket_confidence(0.92, settings=settings) == "certain"
    assert list(iter_thresholds(settings)) == list(iter_thresholds(default_settings()))
    assert (
        confidence_floor(
            stakes="read_only", settings=settings, threshold_key="evidence/v1.relation"
        )
        == DEFAULT_THRESHOLDS["evidence/v1.relation"]
    )


@pytest.mark.parametrize(
    "by_model",
    [
        pytest.param({PINNED: {"unit/v1.certain": 1.5}}, id="above-one"),
        pytest.param({PINNED: {"unit/v1.certain": -0.1}}, id="negative"),
        pytest.param({PINNED: {"unit/v1.certain": float("nan")}}, id="nan"),
        pytest.param({PINNED: {"unit/v1.certain": "high"}}, id="not-a-number"),
        pytest.param({PINNED: {"unit/v1.certian": 0.9}}, id="threshold-typo"),
        pytest.param({PINNED: {"align/v1.same_defect": 0.2}}, id="retired-floor"),
        pytest.param({PINNED: 0.9}, id="bare-number"),
        pytest.param({"jev-latest": {"unit/v1.certain": 0.9}}, id="floating-alias"),
        pytest.param({"": {"unit/v1.certain": 0.9}}, id="empty-model"),
        pytest.param({" jev-1.13.0": {"unit/v1.certain": 0.9}}, id="padded-model"),
        pytest.param({PINNED: {"unit/v1.certain": 0.5}}, id="certain-below-shared-likely"),
        pytest.param({OTHER: {"unit/v1.likely": 0.95}}, id="likely-above-shared-certain"),
    ],
)
def test_an_invalid_override_is_refused(by_model: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _settings(by_model)


def test_floor_order_is_checked_against_built_in_defaults_too() -> None:
    """A shared map that names neither unit floor still has the built-in ones."""
    with pytest.raises(ValidationError):
        _settings({PINNED: {"unit/v1.certain": 0.5}}, thresholds={"lens/v1.likely": 0.7})
    lowered = _settings(
        {PINNED: {"unit/v1.certain": 0.5, "unit/v1.likely": 0.4}},
        thresholds={"lens/v1.likely": 0.7},
    )
    assert bucket_confidence(0.45, settings=lowered) == "likely"

    assert JevSettings().model == "jev-1.13.0"
    assert _settings({OTHER: {"unit/v1.certain": 0.8}}).jev.model == "jev-1.13.0"
    with pytest.raises(ValidationError):
        _settings({OTHER: {"unit/v1.certain": 0.8}}, model=OTHER)


def test_the_python_field_name_is_accepted_too() -> None:
    settings = RepoSettings.model_validate(
        {"jev": {"thresholds_by_model": {PINNED: {"unit/v1.likely": 0.5}}}}
    )
    assert settings.jev.threshold("unit/v1.likely") == 0.5
