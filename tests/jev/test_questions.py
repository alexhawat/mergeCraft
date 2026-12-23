"""J1.4 — versioned question packs (D1, D16). No instruction-substring asserts."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from tests.jev.support import (
    ALIGN_QUESTION_NAMES,
    CLAIM_QUESTION_NAMES,
    EVIDENCE_QUESTION_NAMES,
    FORBIDDEN_COUNT_NAMES,
    PACK_IDS,
    UNIT_QUESTION_NAMES,
    import_jev,
    load_transport_body,
)


def _questions() -> Any:
    return import_jev("questions")


def _types() -> Any:
    return import_jev("types")


def test_unit_pack_v1_names_and_types() -> None:
    pack = _questions().unit_pack()
    assert pack.pack_id == "unit/v1"
    assert tuple(pack.question_names) == UNIT_QUESTION_NAMES
    assert pack.question_type("triage") == "choice"
    assert pack.question_type("severity") == "score"
    for name in (
        "security",
        "error_discard",
        "contract_break",
        "untrusted_input",
        "missing_tests",
        "style_nit",
    ):
        assert pack.question_type(name) == "noul"


def test_evidence_pack_v1_names_and_types() -> None:
    pack = _questions().evidence_pack()
    assert pack.pack_id == "evidence/v1"
    assert tuple(pack.question_names) == EVIDENCE_QUESTION_NAMES
    assert pack.question_type("relation") == "choice"
    assert pack.question_type("falsifiable") == "noul"
    assert pack.question_type("located") == "noul"


def test_claim_pack_v1_names_and_types() -> None:
    pack = _questions().claim_pack()
    assert pack.pack_id == "claim/v1"
    assert tuple(pack.question_names) == CLAIM_QUESTION_NAMES
    assert CLAIM_QUESTION_NAMES
    for name in CLAIM_QUESTION_NAMES:
        assert pack.question_type(name) == "noul"


def test_align_pack_v1_names_and_types() -> None:
    pack = _questions().align_pack()
    assert pack.pack_id == "align/v1"
    assert tuple(pack.question_names) == ALIGN_QUESTION_NAMES
    assert pack.question_type("same_defect") == "choice"
    assert pack.question_type("is_withdrawn_reraise") == "noul"


def test_get_pack_returns_every_versioned_id() -> None:
    questions = _questions()
    assert PACK_IDS
    for pack_id in PACK_IDS:
        pack = questions.get_pack(pack_id)
        assert pack.pack_id == pack_id


def test_packs_do_not_include_counting_or_arithmetic_questions() -> None:
    questions = _questions()
    assert PACK_IDS
    for pack_id in PACK_IDS:
        names = set(questions.get_pack(pack_id).question_names)
        assert names.isdisjoint(FORBIDDEN_COUNT_NAMES)


def test_parse_choice_score_and_noul_from_recorded_unit_body() -> None:
    types = _types()
    body = load_transport_body("unit_happy.json")
    response = types.parse_system_one_response(body)
    triage = response.answers["triage"]
    severity = response.answers["severity"]
    security = response.answers["security"]
    assert triage.choice == "defective"
    assert triage.confidence == 0.92
    assert triage.probabilities["defective"] == 0.92
    assert severity.score == 3.0
    assert severity.legend[3] == "Critical"
    assert security.noul == 0.81
    assert getattr(security, "confidence", None) is None


class _RecordingClient:
    """Capture the kwargs ``select_lenses`` hands to ``AsyncJevClient.call``."""

    def __init__(self) -> None:
        self.kwargs: dict[str, Any] = {}

    async def call(self, **kwargs: Any) -> Any:
        self.kwargs = kwargs
        return SimpleNamespace(skipped=True, response=None, confidence=None, reason=None)


async def test_select_lenses_forwards_the_untrusted_tier() -> None:
    """The PR diff is attacker controlled; the tier must reach the fence decision."""
    questions_mod = import_jev("questions")
    client = _RecordingClient()

    await questions_mod.select_lenses(state={"diff": "x"}, client=client, trust_tier="untrusted")

    assert client.kwargs.get("trust_tier") == "untrusted"


async def test_select_lenses_defaults_to_untrusted() -> None:
    """Omitting the tier must keep the fence rather than silently dropping it."""
    questions_mod = import_jev("questions")
    client = _RecordingClient()

    await questions_mod.select_lenses(state={"diff": "x"}, client=client)

    assert client.kwargs.get("trust_tier") == "untrusted"


async def test_select_lenses_passes_a_trusted_tier_through() -> None:
    questions_mod = import_jev("questions")
    client = _RecordingClient()

    await questions_mod.select_lenses(state={"diff": "x"}, client=client, trust_tier="trusted")

    assert client.kwargs.get("trust_tier") == "trusted"


def test_score_question_renders_ordered_criteria() -> None:
    """Score questions must carry ``criteria`` — the SDK rejects ``legend`` client-side.

    The SDK validates question dicts before any network call and raises a
    status-less ``TypeSafeError`` for a score question without ``criteria``,
    which the client folds into ``transport_error``. The wire rubric is an
    ordered list with one description per score from zero.
    """
    severity = next(q for q in _questions().unit_pack().questions if q.name == "severity")
    wire = severity.as_system_one()
    assert wire["type"] == "score"
    assert "legend" not in wire
    assert wire["criteria"] == [severity.legend[score] for score in sorted(severity.legend)]
    assert wire["criteria"][0].startswith("Trivial")
    assert wire["criteria"][-1].startswith("Critical")


def test_built_in_packs_pass_sdk_client_side_validation() -> None:
    """Every built-in pack must survive the real SDK's pre-flight validation.

    ``RecordedTransport`` bypasses ``typesafe_sdk`` entirely, so the pack
    suite never exercised the live SDK's client-side checks — the gap that
    let a ``legend``-shaped score question ship. Feeding each pack through
    ``normalize_questions`` pins the contract the live transport depends on.
    """
    from typesafe_sdk._core.questions import normalize_questions

    questions_mod = _questions()
    packs = (
        questions_mod.unit_pack(),
        questions_mod.evidence_pack(),
        questions_mod.claim_pack(),
        questions_mod.align_pack(),
        questions_mod.lens_pack(),
    )
    expected = {pack.pack_id: set(pack.question_names) for pack in packs}
    validated = {pack.pack_id: set(normalize_questions(pack.as_system_one())) for pack in packs}
    assert validated == expected
