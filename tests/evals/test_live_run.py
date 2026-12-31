"""Join corpus case -> review findings -> score_findings -> DetectionMetrics.

(#140, B3, RED wave — "the centre of the plan", N5)

``evals/benchmark.py`` (structural decision replay) and ``evals/scoring.py`` (finding-location
precision/recall/F1) are two disconnected halves today; ``run_structural_replay()``'s own
docstring says live provider finding-location metrics are "not populated." B3 is the join:
corpus case -> ``review --json`` -> findings -> ``score_findings()`` -> ``AggregateScoreReport``
-> a new optional ``detection`` section on ``BenchmarkResultSet``.

None of ``mergecraft.evals.live_run``'s symbols exist yet -- this whole file fails at **collection
time** via ``ImportError`` today, which is the correct RED signature for this PR specifically
(unlike B1/B2, where every referenced symbol already existed and RED came from ``AttributeError``/
``ValidationError`` at call time -- see ``https://github.com/alexhawat/mergeCraft/blob/3ef7745a803f4737d3093944cab5f20823e1ba51/docs/test-plans/eval-benchmark-b1-metrics.md`` and
``eval-benchmark-b2-gate.md``). Every other imported symbol below (``BenchmarkResultSet``,
``run_structural_replay``, ``has_credentials_for_slug``, ``Case``, ``add_case``,
``AggregateScoreReport``) already exists and resolves cleanly -- confirm a red run shows exactly one
failure reason (the missing module), not a typo against something that already exists.

See ``https://github.com/alexhawat/mergeCraft/blob/3ef7745a803f4737d3093944cab5f20823e1ba51/docs/test-plans/eval-benchmark-b3-live.md`` for the full design-gate resolution this file
pins: why the join needs a dependency-injection seam (``review_fn``) to stay keyless and
deterministic, the on-disk detection-corpus format this pass invents for B4 to follow, and the two
distinct skip reasons (no credential vs. no patch-bearing cases) and their precedence.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from mergecraft.evals.benchmark import (
    DEFAULT_BENCHMARK_PROVIDERS,
    RESULT_SET_SCHEMA_VERSION,
    BenchmarkResultSet,
    run_structural_replay,
)
from mergecraft.evals.live_run import (
    BASELINE_FILENAME,
    PATCH_CANDIDATES,
    SKIP_REASON_NO_CASES,
    SKIP_REASON_NO_CREDENTIAL,
    DetectionCase,
    DetectionCaseResult,
    DetectionMetrics,
    ReviewRunFailed,
    discover_detection_cases,
    run_detection,
    run_full_benchmark,
    run_live_detection,
)
from mergecraft.evals.scoring import AggregateScoreReport
from mergecraft.evals.store import Case, add_case
from mergecraft.utils.learnings import LearningProvenance

_WHEN = datetime(2026, 8, 15, 12, 0, 0, tzinfo=UTC)

# The patch filenames a detection case may use, in the order the loader prefers them.
_PATCH_FILENAMES = ("task.patch", "changes.patch", "diff.patch", "review.patch")


# ── bank-case fixtures (structural replay side, unchanged B1/B2 machinery) ──


def _provenance() -> LearningProvenance:
    return LearningProvenance(
        run_id="synthetic",
        pr_number=1,
        source_field="eval_bank",
        author_login="synthetic",
        author_association="OWNER",
        trust_tier="trusted",
        timestamp=_WHEN,
    )


def _bank_case(case_id: str) -> Case:
    """A trivially-replayable bank case -- exercises the structural (B1/B2) half only."""
    return Case(
        id=case_id,
        title=f"live-run fixture {case_id}",
        category="missed_finding",
        submitted_at=_WHEN,
        run_id="synthetic",
        pr_number=1,
        failure_mode="wrong_decision",
        expected_finding="synthetic",
        expected_decision="neutral",
        replay_command=f"mergecraft eval replay {case_id}",
        provenance=_provenance(),
        body="",
        recorded_findings=[],
        run_succeeded=True,
        trust_tier="trusted",
    )


# ── detection-corpus fixtures (the new B3 on-disk shape, see test-plan doc) ──


def _write_detection_case(
    corpus_dir: Path,
    case_id: str,
    *,
    issues: list[dict[str, Any]],
    closed_world: bool,
    patch_name: str = "task.patch",
) -> None:
    case_dir = corpus_dir / case_id
    case_dir.mkdir(parents=True, exist_ok=True)
    (case_dir / patch_name).write_text(
        "--- a/src/a.py\n+++ b/src/a.py\n@@ -1,1 +1,1 @@\n-old\n+new\n",
        encoding="utf-8",
    )
    (case_dir / BASELINE_FILENAME).write_text(
        json.dumps({"closed_world": closed_world, "issues": issues}),
        encoding="utf-8",
    )


def _stub_review_fn(
    responses: dict[str, list[dict[str, Any]]],
) -> tuple[Any, list[str]]:
    """Return a ``review_fn`` and the list of case ids it was actually invoked for.

    Standing in for a real ``mergecraft review --json`` subprocess call (design-gate
    finding 4) -- this is the dependency-injection seam that keeps the RED suite keyless and
    deterministic. A production ``review_fn`` shells out and reads back the ``{"findings": [...]}``
    file ``write_findings_json`` produces; this stub returns canned rows of the same shape.
    """
    calls: list[str] = []

    def _fn(case: DetectionCase) -> list[dict[str, Any]]:
        calls.append(case.case_id)
        return responses.get(case.case_id, [])

    return _fn, calls


# ── B3.1 bullet 1: end-to-end on a fixture corpus, hand-computed P/R/F1 ──


def test_end_to_end_fixture_corpus_produces_correct_prf1(tmp_path: Path) -> None:
    """Two-case fixture corpus, hand-computed against ``score_findings``'s own rules.

    Case A (open-world): 2 baseline issues, one located, one extra unmatched finding elsewhere.
    recall = 1/2 = 0.5, corpus_confirmed_precision = 1/2 = 0.5, f1 = 0.5.

    Case B (closed-world / clean): 0 baseline issues, 0 findings.
    ``strict_precision`` denominator is 0 -> 1.0 (``ScoreReport.strict_precision``'s own rule,
    scoring.py:225-228) -- the B3.1 "zero findings on a clean case" scenario.

    Folded aggregate: total_issues=2, total_reported=2, found=1, recall=0.5,
    corpus_confirmed_precision=0.5, f1=0.5 (``fold_score_reports`` is pure summation, already
    covered by B1's own suite -- this test is pinning that ``live_run.py`` calls it correctly, not
    re-deriving its arithmetic).
    """
    corpus = tmp_path / "detect-corpus"
    _write_detection_case(
        corpus,
        "bench-detect-open-001",
        closed_world=False,
        issues=[
            {"id": "issue-1", "path": "src/a.py", "start_line": 10, "end_line": 12},
            {"id": "issue-2", "path": "src/b.py", "start_line": 20, "end_line": 22},
        ],
    )
    _write_detection_case(
        corpus,
        "bench-detect-clean-001",
        closed_world=True,
        issues=[],
    )

    review_fn, calls = _stub_review_fn(
        {
            "bench-detect-open-001": [
                {"path": "src/a.py", "start_line": 10, "end_line": 12, "message": "m1"},
                {"path": "src/c.py", "start_line": 5, "end_line": 5, "message": "extra"},
            ],
            "bench-detect-clean-001": [],
        }
    )

    cases = discover_detection_cases(corpus)
    assert {c.case_id for c in cases} == {"bench-detect-open-001", "bench-detect-clean-001"}

    results_dir = tmp_path / "results"
    metrics = run_live_detection(
        cases,
        provider="claude",
        model="claude-sonnet-5",
        review_fn=review_fn,
        results_dir=results_dir,
    )

    assert isinstance(metrics, DetectionMetrics)
    assert sorted(calls) == ["bench-detect-clean-001", "bench-detect-open-001"]
    assert metrics.cases_run == 2
    assert metrics.provider == "claude"
    assert metrics.model == "claude-sonnet-5"

    agg = metrics.aggregate
    assert isinstance(agg, AggregateScoreReport)
    assert agg.total_issues == 2
    assert agg.total_reported == 2
    assert agg.found == 1
    assert agg.recall == pytest.approx(0.5)
    assert agg.corpus_confirmed_precision == pytest.approx(0.5)
    assert agg.f1 == pytest.approx(0.5)

    by_case = {r.case_id: r for r in metrics.case_results}
    open_result = by_case["bench-detect-open-001"]
    assert open_result.closed_world is False
    assert open_result.recall == pytest.approx(0.5)
    assert open_result.strict_precision is None

    clean_result = by_case["bench-detect-clean-001"]
    assert clean_result.closed_world is True
    assert clean_result.total_issues == 0
    assert clean_result.total_reported == 0
    # The B3.1 checklist's exact scenario: zero findings on a clean case.
    assert clean_result.strict_precision == pytest.approx(1.0)

    # Raw findings persisted per case (B3.2 checklist: `evals/results/<stamp>/raw-findings/`).
    raw_dir = Path(metrics.raw_findings_dir)
    assert raw_dir.is_dir()
    assert (raw_dir / "bench-detect-open-001.json").is_file()
    assert (raw_dir / "bench-detect-clean-001.json").is_file()
    receipt = open_result.execution_receipt
    assert receipt is not None
    assert receipt.patch_sha256 == hashlib.sha256(cases[1].patch_path.read_bytes()).hexdigest()
    assert (
        receipt.baseline_sha256 == hashlib.sha256(cases[1].baseline_path.read_bytes()).hexdigest()
    )
    assert (
        receipt.raw_findings_sha256
        == hashlib.sha256(Path(receipt.raw_findings_path).read_bytes()).hexdigest()
    )
    assert receipt.elapsed_seconds >= 0
    assert receipt.cost_known is False
    assert receipt.cost_usd is None
    assert metrics.execution_identity is not None
    assert metrics.execution_identity.immutable_model_pin is None
    assert metrics.execution_identity.pin_provenance is None
    assert metrics.execution_identity.fully_pinned is False


def test_detection_case_result_omits_strict_precision_for_open_world_case() -> None:
    """Unit-level pin, independent of the fixture-corpus plumbing above: an open-world
    ``DetectionCaseResult`` carries ``strict_precision=None``, never a raised exception bubbling
    out of ``ScoreReport.strict_precision`` (D4) and never a fabricated number."""
    result = DetectionCaseResult(
        case_id="c",
        closed_world=False,
        total_issues=1,
        total_reported=1,
        found=1,
        recall=1.0,
        corpus_confirmed_precision=1.0,
        f1=1.0,
    )
    assert result.strict_precision is None
    assert result.execution_receipt is None


def test_review_mutating_the_frozen_inputs_cannot_receive_a_receipt(tmp_path: Path) -> None:
    corpus = tmp_path / "detect-corpus"
    _write_detection_case(corpus, "mutated", closed_world=False, issues=[])
    case = discover_detection_cases(corpus)[0]

    def mutating_review(reviewed: DetectionCase) -> list[dict[str, Any]]:
        reviewed.patch_path.write_text("changed during review", encoding="utf-8")
        return []

    metrics = run_live_detection(
        [case],
        provider="test",
        model="test/model",
        review_fn=mutating_review,
        results_dir=tmp_path / "results",
    )

    assert metrics.cases_run == 0
    assert metrics.cases_failed == 1
    assert metrics.failed_case_ids == ["mutated"]
    assert metrics.case_results == []


# ── B3.1 bullet 2: no credentials -> detection omitted, skipped recorded ──


def test_run_detection_reports_no_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    corpus = tmp_path / "detect-corpus"
    _write_detection_case(corpus, "bench-detect-open-001", closed_world=False, issues=[])
    review_fn, calls = _stub_review_fn({})

    monkeypatch.setattr(
        "mergecraft.evals.live_run.has_credentials_for_slug",
        lambda _model: False,
    )

    metrics, skipped_reason = run_detection(
        provider="claude",
        model="claude-sonnet-5",
        corpus_dir=corpus,
        results_dir=tmp_path / "results",
        review_fn=review_fn,
    )

    assert metrics is None
    assert skipped_reason == SKIP_REASON_NO_CREDENTIAL
    assert skipped_reason == "no live credential"  # evals/README.md's exact promised string
    # Metrics omitted, never fabricated -- the review path must not even run.
    assert calls == []


def test_run_detection_reports_no_cases_even_with_valid_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B4 has not landed: ``evals/bench/mergecraft/`` carries zero patch-bearing cases today.
    Distinct from the missing-credential path -- pinned with credentials mocked *present* so the
    two skip reasons cannot be silently conflated."""
    monkeypatch.setattr(
        "mergecraft.evals.live_run.has_credentials_for_slug",
        lambda _model: True,
    )
    empty_corpus = tmp_path / "empty-detect-corpus"

    metrics, skipped_reason = run_detection(
        provider="claude",
        model="claude-sonnet-5",
        corpus_dir=empty_corpus,
        results_dir=tmp_path / "results",
        review_fn=_stub_review_fn({})[0],
    )

    assert metrics is None
    assert skipped_reason == SKIP_REASON_NO_CASES
    assert skipped_reason == "no patch-bearing cases"


def test_run_detection_prefers_no_cases_over_no_credential_when_both_are_true(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Locked precedence (B3.0 finding 3): case discovery is checked before the credential
    check, so an empty corpus reports ``SKIP_REASON_NO_CASES`` even when credentials are also
    absent -- there being nothing to detect on is the more specific, more useful diagnosis."""
    monkeypatch.setattr(
        "mergecraft.evals.live_run.has_credentials_for_slug",
        lambda _model: False,
    )
    empty_corpus = tmp_path / "empty-detect-corpus"

    _, skipped_reason = run_detection(
        provider="claude",
        model="claude-sonnet-5",
        corpus_dir=empty_corpus,
        results_dir=tmp_path / "results",
        review_fn=_stub_review_fn({})[0],
    )

    assert skipped_reason == SKIP_REASON_NO_CASES


# ── discover_detection_cases: D7 two-corpora separation ──


def test_discover_detection_cases_ignores_a_directory_without_baseline_or_patch(
    tmp_path: Path,
) -> None:
    """D7 -- ``evals/cases/`` bank entries (decision-only, no patch) must never surface as
    detection cases even if a stray directory of the same shape ends up under the detection
    corpus root. A directory with neither a recognized patch filename nor ``baseline.json`` is
    silently skipped, mirroring ``list_cases()``'s tolerant-skip behaviour in ``store.py``."""
    corpus = tmp_path / "detect-corpus"
    bank_like = corpus / "bench-correctness-off-by-one"
    bank_like.mkdir(parents=True)
    (bank_like / "notes.md").write_text("not a patch, not a baseline", encoding="utf-8")

    _write_detection_case(corpus, "bench-detect-real-001", closed_world=False, issues=[])

    cases = discover_detection_cases(corpus)

    assert [c.case_id for c in cases] == ["bench-detect-real-001"]


def test_discover_detection_cases_on_a_missing_dir_returns_empty(tmp_path: Path) -> None:
    missing = tmp_path / "does-not-exist"
    assert discover_detection_cases(missing) == []


# ── B3.0 finding 1: patch-filename contract, not extended ──


@pytest.mark.parametrize("position", range(len(_PATCH_FILENAMES)), ids=_PATCH_FILENAMES)
def test_detection_case_uses_the_first_known_patch_filename(tmp_path: Path, position: int) -> None:
    assert PATCH_CANDIDATES == _PATCH_FILENAMES
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    (case_dir / "baseline.json").write_text("{}", encoding="utf-8")
    for name in _PATCH_FILENAMES[position:]:
        (case_dir / name).write_text("diff", encoding="utf-8")

    cases = discover_detection_cases(tmp_path)

    assert [case.patch_path.name for case in cases] == [_PATCH_FILENAMES[position]]


# ── B3.1 bullet 4: BenchmarkResultSet forward-compat (D3) ──


def test_benchmark_result_set_without_a_detection_section_still_parses(tmp_path: Path) -> None:
    """A result set shaped exactly like the ones B1/B2 already write (no ``detection`` or
    ``skipped_reason`` key at all -- what every ``evals/results/*.json`` committed before B3
    looks like) must still validate once those two optional fields exist.

    Built from a real ``run_structural_replay()`` call so everything *but* the two new keys is
    byte-faithful to production output, then those two keys are explicitly popped to simulate a
    pre-B3 committed file -- a dump taken *after* the fields exist always includes them (at their
    default), so popping is the only way to reconstruct what an old file on disk actually looked
    like; asserting the keys are absent first documents that this is deliberate, not a fixture
    bug.
    """
    bank = tmp_path / "bank"
    add_case(bank, _bank_case("synthetic-001"))
    old_style_dump = run_structural_replay(bank, providers=DEFAULT_BENCHMARK_PROVIDERS).model_dump(
        mode="json"
    )
    old_style_dump.pop("detection", None)
    old_style_dump.pop("skipped_reason", None)
    assert "detection" not in old_style_dump
    assert "skipped_reason" not in old_style_dump

    restored = BenchmarkResultSet.model_validate(old_style_dump)

    assert restored.detection is None
    assert restored.skipped_reason is None
    # Structural section is untouched by the field addition.
    assert restored.metrics.cases_total == 1


def test_benchmark_result_set_still_forbids_unknown_fields() -> None:
    """D3 regression guard: adding ``detection``/``skipped_reason`` must not loosen
    ``extra='forbid'`` for genuinely unrecognized keys."""
    bank_result = run_structural_replay(Path("does-not-exist"))
    payload = bank_result.model_dump(mode="json")
    payload["not_a_real_field"] = "nope"
    with pytest.raises(ValidationError):
        BenchmarkResultSet.model_validate(payload)


# ── run_full_benchmark: the join itself ──


def test_full_benchmark_structural_section_matches_a_bare_structural_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The join must not perturb B1/B2's existing behaviour (B3.1 bullet 2's other half): the
    ``metrics``/``pins``/``case_results`` a bare ``run_structural_replay()`` call produces are
    identical whether or not detection ran alongside it."""
    bank = tmp_path / "bank"
    add_case(bank, _bank_case("synthetic-001"))
    add_case(bank, _bank_case("synthetic-002"))

    corpus = tmp_path / "detect-corpus"
    _write_detection_case(corpus, "bench-detect-open-001", closed_world=False, issues=[])
    monkeypatch.setattr(
        "mergecraft.evals.live_run.has_credentials_for_slug",
        lambda _model: True,
    )

    direct = run_structural_replay(bank, providers=DEFAULT_BENCHMARK_PROVIDERS)
    joined = run_full_benchmark(
        bank,
        detection_corpus_dir=corpus,
        results_dir=tmp_path / "results",
        providers=DEFAULT_BENCHMARK_PROVIDERS,
        detection_provider="claude",
        detection_model="anthropic/claude-sonnet",
        review_fn=_stub_review_fn({})[0],
    )

    assert joined.metrics == direct.metrics
    assert joined.case_results == direct.case_results
    assert joined.detection is not None
    assert joined.skipped_reason is None


def test_full_benchmark_omits_detection_when_no_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No credentials -> ``detection`` omitted and ``skipped`` recorded; the structural section
    still populates normally -- the join must not break B1/B2's existing behaviour when it
    cannot run (B3.1 bullet 2, full sentence)."""
    bank = tmp_path / "bank"
    add_case(bank, _bank_case("synthetic-001"))

    corpus = tmp_path / "detect-corpus"
    _write_detection_case(corpus, "bench-detect-open-001", closed_world=False, issues=[])
    monkeypatch.setattr(
        "mergecraft.evals.live_run.has_credentials_for_slug",
        lambda _model: False,
    )

    result = run_full_benchmark(
        bank,
        detection_corpus_dir=corpus,
        results_dir=tmp_path / "results",
        providers=DEFAULT_BENCHMARK_PROVIDERS,
        detection_provider="claude",
        detection_model="anthropic/claude-sonnet",
        review_fn=_stub_review_fn({})[0],
    )

    assert result.detection is None
    assert result.skipped_reason == SKIP_REASON_NO_CREDENTIAL
    # Structural section still populates -- the join is additive, not a gate on the rest.
    assert result.metrics.cases_total == 1
    assert result.metrics.cases_replayable == 1
    assert result.pins.corpus_commit  # unchanged VersionPins machinery still runs


def test_result_set_schema_version_is_at_least_1_2_0() -> None:
    """B3.2 checklist: bump schema -> 1.2.0 for the detection join. Pins the
    floor B3 actually needs, not an exact string a later fix's own version
    bump would otherwise break (same pattern as B3's floor check on B2's
    schema bump). See
    test_pre_fix_1_2_0_reviewing_model_shape_no_longer_silently_parses in
    test_benchmark_gate_metrics.py for why it was bumped again, to 1.3.0."""
    major, minor, _ = (int(part) for part in RESULT_SET_SCHEMA_VERSION.split("."))
    assert (major, minor) >= (1, 2)


# ── review-failure handling (mergeCraft self-review, PR #216) ──────────


def test_review_run_failed_excludes_case_from_scoring_not_a_zero_finding_pass(
    tmp_path: Path,
) -> None:
    """A case whose ``review_fn`` raises ``ReviewRunFailed`` is excluded from
    ``cases_run``/the aggregate and reported via ``cases_failed``/
    ``failed_case_ids`` instead -- never silently scored as "reviewed, found
    nothing" (which would depress recall/F1 for the wrong reason)."""
    corpus = tmp_path / "detect-corpus"
    _write_detection_case(corpus, "bench-detect-ok-001", closed_world=False, issues=[])
    _write_detection_case(corpus, "bench-detect-fails-001", closed_world=False, issues=[])
    cases = discover_detection_cases(corpus)

    from mergecraft.evals.live_run import ReviewOutcome

    def review_fn(case: DetectionCase) -> ReviewOutcome:
        if case.case_id == "bench-detect-fails-001":
            raise ReviewRunFailed("simulated provider rate-limit error")
        return ReviewOutcome(findings=[], cost_usd=0.01)

    metrics = run_live_detection(
        cases,
        provider="claude",
        model="claude-sonnet-5",
        review_fn=review_fn,
        results_dir=tmp_path / "results",
    )

    assert metrics.cases_run == 1
    assert metrics.cases_failed == 1
    assert metrics.failed_case_ids == ["bench-detect-fails-001"]
    assert metrics.total_cost_usd is None
    assert {r.case_id for r in metrics.case_results} == {"bench-detect-ok-001"}
    # The failed case's aggregate isn't polluted with a fabricated zero-finding pass.
    assert metrics.aggregate.total_cases == 1


def test_raw_findings_dir_is_scoped_per_run_second_run_does_not_overwrite_first(
    tmp_path: Path,
) -> None:
    """A fixed shared `raw-findings/` path would let a later run silently
    overwrite an earlier publication's evidence. Two `run_live_detection`
    calls for the **same provider/model within the same second** — the
    actual collision scenario (a timestamp alone is not collision-resistant;
    mergeCraft self-review, PR #216, flagged that a differing-provider test
    doesn't exercise it) — must still write to different directories, via
    the run-id's random suffix, and the first run's raw findings must still
    be readable after the second."""
    corpus = tmp_path / "detect-corpus"
    _write_detection_case(corpus, "bench-detect-open-001", closed_world=False, issues=[])
    cases = discover_detection_cases(corpus)
    results_dir = tmp_path / "results"

    review_fn, _ = _stub_review_fn({"bench-detect-open-001": []})
    first = run_live_detection(
        cases,
        provider="claude",
        model="claude-sonnet-5",
        review_fn=review_fn,
        results_dir=results_dir,
    )
    second = run_live_detection(
        cases,
        provider="claude",
        model="claude-sonnet-5",
        review_fn=review_fn,
        results_dir=results_dir,
    )

    assert first.raw_findings_dir != second.raw_findings_dir
    assert Path(first.raw_findings_dir).is_dir()
    assert (Path(first.raw_findings_dir) / "bench-detect-open-001.json").is_file()
    assert Path(second.raw_findings_dir).is_dir()
    assert (Path(second.raw_findings_dir) / "bench-detect-open-001.json").is_file()


def test_detection_case_forbids_unknown_fields() -> None:
    """Unit-level pin, independent of any orchestration: `extra='forbid'` on the new models."""
    with pytest.raises(ValidationError):
        DetectionCase(
            case_id="c",
            patch_path=Path("p"),
            baseline_path=Path("b"),
            unknown="nope",  # type: ignore[call-arg]
        )


# ── coverage metric: failed_case_rate is computed, not serialised (EV1 → EV2) ──


def _detection_metrics(*, cases_run: int, cases_failed: int) -> DetectionMetrics:
    """A minimal ``DetectionMetrics`` with an explicit attempted/failed split."""
    return DetectionMetrics(
        provider="claude",
        model="claude-sonnet-5",
        cases_run=cases_run,
        cases_failed=cases_failed,
        failed_case_ids=[f"failed-{index:03d}" for index in range(cases_failed)],
        aggregate=AggregateScoreReport(
            total_cases=cases_run,
            total_issues=0,
            total_reported=0,
            found=0,
            false_negatives=0,
            unadjudicated=0,
            false_positives=0,
            false_positives_per_case=0.0,
            clean_case_fp_rate=0.0,
        ),
        case_results=[],
        raw_findings_dir="",
    )


def test_failed_case_rate_is_zero_with_no_failures() -> None:
    """``failed_case_rate = cases_failed / (cases_run + cases_failed)`` — no
    failures is ``0.0``, the best value (lower is better)."""
    metrics = _detection_metrics(cases_run=3, cases_failed=0)

    assert metrics.failed_case_rate == 0.0


def test_failed_case_rate_is_one_when_every_case_failed() -> None:
    """An all-failed run is ``1.0`` — the perfect-empty-fold case the gate must
    catch instead of reading the aggregate's vacuous recall/precision/F1 of 1.0."""
    metrics = _detection_metrics(cases_run=0, cases_failed=4)

    assert metrics.failed_case_rate == 1.0


@pytest.mark.parametrize(
    ("cases_run", "cases_failed", "expected"),
    [
        (1, 1, 0.5),
        (3, 1, 0.25),
        (0, 0, 0.0),
    ],
)
def test_failed_case_rate_is_the_share_of_attempts_that_failed(
    cases_run: int, cases_failed: int, expected: float
) -> None:
    metrics = _detection_metrics(cases_run=cases_run, cases_failed=cases_failed)

    assert metrics.failed_case_rate == pytest.approx(expected)


def test_failed_case_rate_is_computed_not_a_serialised_field() -> None:
    """EV-D2: the rate is a computed property, so it never enters the wire shape
    and old artifacts (which default ``cases_failed`` to ``0``) still load."""
    metrics = _detection_metrics(cases_run=2, cases_failed=1)

    assert "failed_case_rate" not in metrics.model_dump()
    assert "failed_case_rate" not in metrics.model_dump(mode="json")

    # ``cases_failed`` defaults to 0, so a pre-EV2 artifact without the key loads.
    legacy = DetectionMetrics(
        provider="claude",
        model="claude-sonnet-5",
        cases_run=2,
        aggregate=metrics.aggregate,
        case_results=[],
        raw_findings_dir="",
    )
    assert legacy.cases_failed == 0
    assert legacy.failed_case_rate == 0.0


# ── W3.3-5: per-case isolation, budgets, cost, metric set ──


def _three_cases(tmp_path: Path) -> list[DetectionCase]:
    corpus = tmp_path / "detect-corpus"
    for case_id in ("bench-a-001", "bench-b-002", "bench-c-003"):
        _write_detection_case(corpus, case_id, closed_world=False, issues=[])
    return discover_detection_cases(corpus)


def test_a_timing_out_case_is_recorded_and_the_campaign_continues(tmp_path: Path) -> None:
    def review_fn(case: DetectionCase) -> list[dict[str, Any]]:
        if case.case_id == "bench-b-002":
            raise TimeoutError("review timed out")
        return []

    metrics = run_live_detection(
        _three_cases(tmp_path),
        provider="claude",
        model="claude-sonnet-5",
        review_fn=review_fn,
        results_dir=tmp_path / "results",
    )

    assert metrics.cases_run == 2
    assert metrics.failed_case_ids == ["bench-b-002"]
    assert metrics.failed_case_errors == {"bench-b-002": "TimeoutError: review timed out"}
    # The cases around the failure still wrote their raw findings and a journal row.
    raw_dir = Path(metrics.raw_findings_dir)
    assert (raw_dir / "bench-a-001.json").is_file()
    assert (raw_dir / "bench-c-003.json").is_file()
    journal = [json.loads(line) for line in (raw_dir / "journal.jsonl").read_text().splitlines()]
    assert [(row["case_id"], row["status"]) for row in journal] == [
        ("bench-a-001", "scored"),
        ("bench-b-002", "failed"),
        ("bench-c-003", "scored"),
    ]


def test_malformed_output_error_is_isolated_per_case(tmp_path: Path) -> None:
    def review_fn(case: DetectionCase) -> list[dict[str, Any]]:
        if case.case_id == "bench-a-001":
            json.loads("{not json")
        return []

    metrics = run_live_detection(
        _three_cases(tmp_path),
        provider="claude",
        model="claude-sonnet-5",
        review_fn=review_fn,
        results_dir=tmp_path / "results",
    )

    assert metrics.cases_run == 2
    assert metrics.failed_case_errors["bench-a-001"].startswith("JSONDecodeError")


def test_reported_cost_is_recorded_on_receipts_and_totalled(tmp_path: Path) -> None:
    from mergecraft.evals.live_run import ReviewOutcome

    def review_fn(case: DetectionCase) -> ReviewOutcome:
        return ReviewOutcome(findings=[], cost_usd=0.25, total_tokens=1000)

    metrics = run_live_detection(
        _three_cases(tmp_path),
        provider="claude",
        model="claude-sonnet-5",
        review_fn=review_fn,
        results_dir=tmp_path / "results",
    )

    receipts = [row.execution_receipt for row in metrics.case_results]
    assert receipts
    assert all(r is not None and r.cost_known and r.cost_usd == 0.25 for r in receipts)
    assert metrics.total_cost_usd == 0.75
    assert metrics.latency is not None
    checked_rows = list(metrics.case_results)
    assert checked_rows
    assert all(
        row.quality is not None and row.quality.cost_per_review == 0.25 for row in checked_rows
    )


def test_unreported_cost_stays_unknown_not_zero(tmp_path: Path) -> None:
    stub, _ = _stub_review_fn({})

    metrics = run_live_detection(
        _three_cases(tmp_path),
        provider="claude",
        model="claude-sonnet-5",
        review_fn=stub,
        results_dir=tmp_path / "results",
    )

    assert metrics.total_cost_usd is None
    checked_items = list(metrics.case_results)
    assert checked_items
    assert all(
        r.execution_receipt is not None and not r.execution_receipt.cost_known
        for r in checked_items
    )


def test_per_review_cost_is_enforced_but_token_overruns_are_advisory(tmp_path: Path) -> None:
    from mergecraft.evals.live_run import ReviewBudget, ReviewOutcome

    def review_fn(case: DetectionCase) -> ReviewOutcome:
        if case.case_id == "bench-a-001":
            return ReviewOutcome(findings=[], cost_usd=5.0)
        if case.case_id == "bench-b-002":
            return ReviewOutcome(findings=[], cost_usd=0.1, total_tokens=999_999)
        return ReviewOutcome(findings=[], cost_usd=0.1, total_tokens=10)

    metrics = run_live_detection(
        _three_cases(tmp_path),
        provider="claude",
        model="claude-sonnet-5",
        review_fn=review_fn,
        results_dir=tmp_path / "results",
        budget=ReviewBudget(per_review_cost_budget_usd=1.0, per_review_token_limit=1000),
    )

    assert metrics.failed_case_ids == ["bench-a-001"]
    assert "cost" in metrics.failed_case_errors["bench-a-001"]
    assert metrics.cases_run == 2
    assert metrics.total_cost_usd == pytest.approx(5.2)
    journal = [
        json.loads(line)
        for line in (Path(metrics.raw_findings_dir) / "journal.jsonl").read_text().splitlines()
    ]
    over_target = next(row for row in journal if row["case_id"] == "bench-b-002")
    assert over_target["status"] == "scored"
    assert over_target["total_tokens"] == 999_999
    assert over_target["token_target"] == 1000


def test_campaign_cost_ceiling_stops_spending(tmp_path: Path) -> None:
    from mergecraft.evals.live_run import ReviewBudget, ReviewOutcome

    calls: list[str] = []

    def review_fn(case: DetectionCase) -> ReviewOutcome:
        calls.append(case.case_id)
        return ReviewOutcome(findings=[], cost_usd=0.6)

    metrics = run_live_detection(
        _three_cases(tmp_path),
        provider="claude",
        model="claude-sonnet-5",
        review_fn=review_fn,
        results_dir=tmp_path / "results",
        budget=ReviewBudget(campaign_cost_ceiling_usd=1.0),
    )

    assert calls == ["bench-a-001", "bench-b-002"]
    assert metrics.failed_case_ids == ["bench-c-003"]
    assert "ceiling" in metrics.failed_case_errors["bench-c-003"]


def test_a_review_over_its_wall_clock_bound_is_recorded_as_a_timeout(tmp_path: Path) -> None:
    import time as time_module

    from mergecraft.evals.live_run import ReviewBudget

    def review_fn(case: DetectionCase) -> list[dict[str, Any]]:
        time_module.sleep(0.05)
        return []

    metrics = run_live_detection(
        _three_cases(tmp_path)[:1],
        provider="claude",
        model="claude-sonnet-5",
        review_fn=review_fn,
        results_dir=tmp_path / "results",
        budget=ReviewBudget(per_review_timeout_seconds=0.001),
    )

    assert metrics.cases_run == 0
    assert metrics.failed_case_errors["bench-a-001"].startswith("TimeoutError")


def test_exhausted_review_charges_campaign_before_the_next_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.evals.live_run import ReviewBudget, _default_review_fn
    from mergecraft.review.offline_result import OfflineReviewResult

    attempts: list[Path] = []

    async def exhausted_review(*, diff_file: Path, **_kwargs: Any) -> OfflineReviewResult:
        attempts.append(diff_file)
        return OfflineReviewResult(success=False, error="cost budget exhausted", cost_usd=0.012)

    monkeypatch.setattr("mergecraft.offline_review.run_offline_diff_review", exhausted_review)
    cases = _three_cases(tmp_path)[:2]
    budget = ReviewBudget(per_review_cost_budget_usd=0.011, campaign_cost_ceiling_usd=0.012)
    model = "paperinstruments/ultramarine-1-flash"
    metrics = run_live_detection(
        cases,
        provider="paperinstruments",
        model=model,
        review_fn=_default_review_fn(model, budget),
        results_dir=tmp_path / "results",
        budget=budget,
    )

    assert attempts == [cases[0].patch_path]
    assert metrics.cases_run == 0
    assert metrics.cases_failed == 2
    assert "cost budget exhausted" in metrics.failed_case_errors[cases[0].case_id]
    assert "campaign cost ceiling reached" in metrics.failed_case_errors[cases[1].case_id]
    assert metrics.total_cost_usd == pytest.approx(0.012)


def test_default_review_enforces_the_timeout_and_scopes_the_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The production review fn cancels a hung review and exports the token/cost
    bounds only for the duration of the review."""
    import asyncio
    import os

    from mergecraft.evals import live_run
    from mergecraft.evals.live_run import ReviewBudget

    seen: dict[str, str | None] = {}

    async def hung_review(**_kwargs: Any) -> Any:
        seen["token"] = os.environ.get("MERGECRAFT_TOKEN_BUDGET")
        seen["cost"] = os.environ.get("MERGECRAFT_COST_BUDGET_USD")
        await asyncio.Event().wait()

    monkeypatch.delenv("MERGECRAFT_TOKEN_BUDGET", raising=False)
    monkeypatch.delenv("MERGECRAFT_COST_BUDGET_USD", raising=False)
    monkeypatch.setattr("mergecraft.offline_review.run_offline_diff_review", hung_review)
    review_fn = live_run._default_review_fn(
        "claude/claude-sonnet-5",
        ReviewBudget(
            per_review_timeout_seconds=0.05,
            per_review_token_limit=1234,
            per_review_cost_budget_usd=0.5,
        ),
    )

    metrics = run_live_detection(
        _three_cases(tmp_path)[:1],
        provider="claude",
        model="claude/claude-sonnet-5",
        review_fn=review_fn,
        results_dir=tmp_path / "results",
    )

    assert metrics.failed_case_errors["bench-a-001"].startswith("TimeoutError")
    assert seen == {"token": "1234", "cost": "0.5"}
    assert "MERGECRAFT_TOKEN_BUDGET" not in os.environ
    assert "MERGECRAFT_COST_BUDGET_USD" not in os.environ


def test_bench_command_exposes_failures_latency_cost_and_budget_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``eval bench`` prints the recorded failures, latency and cost, and takes the bounds."""
    from typer.testing import CliRunner

    from mergecraft.cli.app import app
    from mergecraft.evals import live_run
    from mergecraft.evals.live_run import ReviewOutcome

    corpus = tmp_path / "corpus"
    _write_detection_case(corpus, "bench-a-001", closed_world=False, issues=[])
    _write_detection_case(corpus, "bench-b-002", closed_world=False, issues=[])

    def fake_default(model: str, budget: Any = None) -> Any:
        assert budget is not None
        assert budget.per_review_timeout_seconds == 7.0
        assert budget.campaign_cost_ceiling_usd == 3.0

        def _fn(case: DetectionCase) -> ReviewOutcome:
            if case.case_id == "bench-b-002":
                raise TimeoutError("hung")
            return ReviewOutcome(findings=[], cost_usd=0.5)

        return _fn

    monkeypatch.setattr(live_run, "has_credentials_for_slug", lambda _model: True)
    monkeypatch.setattr(live_run, "_default_review_fn", fake_default)

    result = CliRunner().invoke(
        app,
        [
            "eval",
            "bench",
            "--bank",
            str(tmp_path / "bank"),
            "--detection-corpus",
            str(corpus),
            "--results-dir",
            str(tmp_path / "results"),
            "--model",
            "claude/claude-sonnet-5",
            "--per-review-timeout-seconds",
            "7",
            "--campaign-cost-ceiling-usd",
            "3",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "failed cases    : 1" in result.output
    assert "bench-b-002: TimeoutError: hung" in result.output
    # The timed-out attempt reported no cost, so the campaign total is unknown.
    assert "cost            : unknown" in result.output
    assert "latency" in result.output


def test_total_cost_includes_reviews_that_breached_a_bound(tmp_path: Path) -> None:
    from mergecraft.evals.live_run import ReviewBudget, ReviewOutcome

    def review_fn(case: DetectionCase) -> ReviewOutcome:
        return ReviewOutcome(findings=[], cost_usd=5.0 if case.case_id == "bench-b-002" else 0.25)

    metrics = run_live_detection(
        _three_cases(tmp_path),
        provider="claude",
        model="claude-sonnet-5",
        review_fn=review_fn,
        results_dir=tmp_path / "results",
        budget=ReviewBudget(per_review_cost_budget_usd=1.0),
    )

    assert metrics.failed_case_ids == ["bench-b-002"]
    assert metrics.cases_run == 2
    assert metrics.total_cost_usd == 5.5
