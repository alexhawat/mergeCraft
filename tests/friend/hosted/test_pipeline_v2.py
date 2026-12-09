"""``MyCiPipeline`` in both shapes and the reading rule of contract 2 (spec §9).

Marked RED for the wave that adds the v2 models and ``to_v2``.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest
from pydantic import ValidationError

SLOT = {"label": "Primary", "model": "openai/gpt-5", "credential": "OPENAI_API_KEY"}
SLOT_2 = {"label": "Backup", "model": "anthropic/claude-sonnet", "credential": "ANTHROPIC_API_KEY"}

SHAPE_ONE: list[list[dict[str, str]]] = [[SLOT], [SLOT_2, SLOT]]


def _reviewer(**overrides: Any) -> dict[str, Any]:
    document: dict[str, Any] = {
        "name": "reviewer",
        "label": "Primary",
        "after": None,
        "lens": None,
        "required": True,
        "timeoutSeconds": None,
        "chain": [dict(SLOT)],
    }
    document.update(overrides)
    return document


def _normalise(pipeline: Any) -> Any:
    from mergecraft.friend.hosted.models import MyCiPipeline, to_v2

    return to_v2(MyCiPipeline.model_validate(pipeline))


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_shape_one_is_accepted_and_read_as_a_sequence() -> None:
    from mergecraft.friend.hosted.models import MyCiPipeline, to_v2

    parsed = MyCiPipeline.model_validate(SHAPE_ONE)
    reviewers = to_v2(parsed)
    assert [reviewer.name for reviewer in reviewers] == ["reviewer", "reviewer-2"]
    assert [reviewer.after for reviewer in reviewers] == [None, "reviewer"]
    assert reviewers[0].chain[0].model == "openai/gpt-5"
    assert len(reviewers[1].chain) == 2


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_to_v2_is_lossless_for_every_recorded_shape_one_pipeline() -> None:
    import json

    from tests.friend.hosted.contract_cases import CONTRACT_DIR

    recorded = json.loads(
        (CONTRACT_DIR / "compute" / "view-two-my-ci-reviewers.request.json").read_text(
            encoding="utf-8"
        )
    )
    pipelines = [SHAPE_ONE, recorded["body"]["pipeline"]]
    seen = [
        [
            (
                [slot.model for slot in reviewer.chain],
                [slot.credential for slot in reviewer.chain],
                reviewer.label,
                reviewer.lens,
                reviewer.required,
                reviewer.timeoutSeconds,
            )
            for reviewer in _normalise(pipeline)
        ]
        for pipeline in pipelines
    ]
    expected = [
        [
            (
                [slot["model"] for slot in chain],
                [slot["credential"] for slot in chain],
                chain[0]["label"],
                None,
                True,
                None,
            )
            for chain in pipeline
        ]
        for pipeline in pipelines
    ]
    assert seen == expected


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_to_v2_is_idempotent() -> None:
    from mergecraft.friend.hosted.models import to_v2

    once = _normalise(SHAPE_ONE)
    twice = to_v2(once)
    assert [reviewer.model_dump() for reviewer in twice] == [
        reviewer.model_dump() for reviewer in once
    ]
    # A shape 2 pipeline is only filled in, never reordered or relabelled.
    shaped = to_v2([_reviewer()])
    assert [reviewer.model_dump() for reviewer in to_v2(shaped)] == [
        reviewer.model_dump() for reviewer in shaped
    ]


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_positional_names_match_my_ci() -> None:
    names = [reviewer.name for reviewer in _normalise([[SLOT] for _ in range(3)])]
    assert names == ["reviewer", "reviewer-2", "reviewer-3"]


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_label_comes_from_the_first_slot() -> None:
    pipeline = [[{**SLOT, "label": "First"}, {**SLOT_2, "label": "Second"}]]
    reviewers = _normalise(pipeline)
    assert reviewers[0].label == "First"


@pytest.mark.xfail(reason="green after W2", strict=True)
@pytest.mark.parametrize(
    "pipeline",
    [
        [_reviewer(name="first"), _reviewer(name="second", after="second")],
        [_reviewer(name="first"), _reviewer(name="second", after="third")],
        [_reviewer(name="first", after="first")],
        [_reviewer(name="first", after=None), _reviewer(name="second", after="first")][::-1],
    ],
    ids=["self", "unknown", "own-name", "later"],
)
def test_after_must_name_an_earlier_reviewer(pipeline: list[dict[str, Any]]) -> None:
    from mergecraft.friend.hosted.models import MyCiPipeline

    # The same two reviewers with the edge the right way round are accepted.
    assert MyCiPipeline.model_validate(
        [_reviewer(name="first"), _reviewer(name="second", after="first")]
    ).root
    with pytest.raises(ValidationError):
        MyCiPipeline.model_validate(pipeline)


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_mixed_shapes_are_refused() -> None:
    from mergecraft.friend.hosted.models import MyCiPipeline

    assert MyCiPipeline.model_validate([[dict(SLOT)]]).root
    assert MyCiPipeline.model_validate([_reviewer()]).root
    mixed = [[dict(SLOT)], _reviewer()]
    with pytest.raises(ValidationError):
        MyCiPipeline.model_validate(mixed)


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_names_are_unique() -> None:
    from mergecraft.friend.hosted.models import MyCiPipeline

    assert MyCiPipeline.model_validate([_reviewer(name="one"), _reviewer(name="two")]).root
    with pytest.raises(ValidationError):
        MyCiPipeline.model_validate([_reviewer(name="same"), _reviewer(name="same", after=None)])
    # A name the shape fills in positionally may not collide with a given one.
    with pytest.raises(ValidationError):
        MyCiPipeline.model_validate([_reviewer(name=None), _reviewer(name="reviewer")])


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_bounds() -> None:
    from mergecraft.friend.hosted.models import MyCiPipeline

    refused = [
        [_reviewer() for _ in range(17)],
        [_reviewer(chain=[dict(SLOT), dict(SLOT), dict(SLOT), dict(SLOT)])],
        [_reviewer(after=["reviewer"])],
        [_reviewer(timeoutSeconds=59)],
        [_reviewer(timeoutSeconds=901)],
        [_reviewer(label="x" * 81)],
        [_reviewer(name="x" * 33)],
        [_reviewer(extra="not a key")],
        [_reviewer(chain=[])],
    ]
    for pipeline in refused:
        with pytest.raises(ValidationError):
            MyCiPipeline.model_validate(pipeline)
    accepted = MyCiPipeline.model_validate([_reviewer(name=None) for _ in range(16)])
    assert len(accepted.root) == 16
    assert MyCiPipeline.model_validate([_reviewer(timeoutSeconds=60)]).root
    assert MyCiPipeline.model_validate([_reviewer(timeoutSeconds=900)]).root


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_a_reviewer_without_a_name_is_named_by_position() -> None:
    pipeline = [_reviewer(name=None), _reviewer(name=None)]
    reviewers = _normalise(pipeline)
    assert [reviewer.name for reviewer in reviewers] == ["reviewer", "reviewer-2"]
    assert reviewers[0].after is None


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_a_shape_two_pipeline_does_not_mutate_its_input() -> None:
    from mergecraft.friend.hosted.models import MyCiPipeline, to_v2

    pipeline = [_reviewer(name=None), _reviewer(name="second")]
    frozen = copy.deepcopy(pipeline)
    parsed = MyCiPipeline.model_validate(pipeline)
    to_v2(parsed)
    assert pipeline == frozen
