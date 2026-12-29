"""Rollout evaluation tests for the synthetic paired boundary corpus.

These tests pin the evaluator contracts for the automatic split review rollout:
the paired boundary corpus crosses the enforced split cut, observations are
validated and paired deterministically, and the readiness record stays pending
until measured sizing and recorded review results exist.
"""

from __future__ import annotations

import copy
import csv
import json
import re
from typing import Any, cast

import pytest
import yaml
from scripts.split_review import wilson_lower_bound
from tests.ci.workflow_support import REPO_ROOT

_HEAD = "a" * 40
_BINDING: dict[str, str] = {
    "model": "opencode-go/deepseek-v4.1-flash",
    "harness": "opencode",
    "harness_version": "2.6.4",
    "action_image": "sha256:b9cd0ece3e6d9278c0cf3cd8f0555930849b02b34bb64cbace5e533b7668f83c",
    "coverage_implementation": "mergecraft-coverage-v1",
}
_EXTRA_FP = {
    "path": "pkg/unrelated_noise.py",
    "start_line": 1,
    "end_line": 1,
    "severity": "Minor",
    "category": "Maintainability & Code Quality",
    "message": "synthetic false positive",
}


def _try_rollout() -> Any:
    try:
        from evals.labeled_pr_accuracy import rollout
    except ImportError:
        return None
    return rollout


def _rollout() -> Any:
    module = _try_rollout()
    assert module is not None, "evals.labeled_pr_accuracy.rollout is not implemented"
    return module


def _corpus() -> Any:
    module = _rollout()
    path = module.boundary_corpus_path()
    assert path.is_file(), f"missing paired boundary corpus at {path}"
    return module.load_boundary_corpus()


def _corpus_payload() -> dict[str, Any]:
    module = _rollout()
    path = module.boundary_corpus_path()
    assert path.is_file(), f"missing paired boundary corpus at {path}"
    raw: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    return cast("dict[str, Any]", raw)


def _seeded_findings(case: Any) -> list[dict[str, object]]:
    return [
        {
            "path": finding.path,
            "start_line": finding.start_line,
            "end_line": finding.end_line,
            "severity": finding.severity,
            "category": finding.category,
            "message": case.seeded_interaction,
        }
        for finding in case.expected_findings
    ]


def _apply_unified_diff(diff: str, base_text: str) -> str:
    """Apply one file's unified diff to its base text, checking every old line."""
    base_lines = base_text.splitlines(keepends=True)
    lines = diff.splitlines(keepends=True)
    patched = list(base_lines)
    index = 1
    while index < len(lines):
        line = lines[index]
        if not line.startswith("@@"):
            index += 1
            continue
        hunk = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line)
        if hunk is None:
            raise ValueError(f"malformed hunk header: {line!r}")
        old_start = int(hunk.group(1))
        new_start = int(hunk.group(3))
        new_count = int(hunk.group(4) or "1")
        index += 1
        cursor = old_start - 1
        out: list[str] = []
        while index < len(lines) and not lines[index].startswith("@@"):
            entry = lines[index]
            index += 1
            if entry.startswith(" "):
                if base_lines[cursor] != entry[1:]:
                    raise ValueError(f"context mismatch at {cursor + 1}")
                cursor += 1
                out.append(entry[1:])
            elif entry.startswith("-"):
                if base_lines[cursor] != entry[1:]:
                    raise ValueError(f"removed line mismatch at {cursor + 1}")
                cursor += 1
            elif entry.startswith("+"):
                out.append(entry[1:])
        if len(out) != new_count:
            raise ValueError("new hunk line count mismatch")
        patched[new_start - 1 : new_start - 1 + new_count] = out
        base_lines = list(patched)
    return "".join(patched)


def _build_observations(
    corpus: Any,
    *,
    head: str = _HEAD,
    binding: dict[str, str] | None = None,
    miss_pairs: set[tuple[str, str]] | None = None,
    false_positive_pairs: set[tuple[str, str]] | None = None,
) -> list[dict[str, Any]]:
    module = _rollout()
    misses = miss_pairs or set()
    false_positives = false_positive_pairs or set()
    observations: list[dict[str, Any]] = []
    for case in corpus.cases:
        for repetition in range(1, module.REPETITIONS_PER_CHANGE + 1):
            pair_id = f"{case.id}:rep{repetition}"
            for arm in module.REQUIRED_ARMS:
                findings = [] if (pair_id, arm) in misses else _seeded_findings(case)
                if (pair_id, arm) in false_positives:
                    findings = [*findings, dict(_EXTRA_FP)]
                observations.append(
                    {
                        "change_id": case.id,
                        "arm": arm,
                        "repetition": repetition,
                        "head_sha": head,
                        "binding": dict(binding or _BINDING),
                        "outcome": "completed",
                        "incomplete_reason": None,
                        "findings": findings,
                        "approved": True,
                        "required_evidence_complete": True,
                    }
                )
    return observations


def _quality(
    corpus: Any,
    observations: list[dict[str, Any]] | None = None,
    *,
    source: str = "synthetic_fixture",
    measured_at: str | None = None,
) -> dict[str, Any]:
    module = _rollout()
    rows = observations if observations is not None else _build_observations(corpus)
    return cast(
        "dict[str, Any]",
        module.evaluate_quality(
            corpus,
            rows,
            head_sha=_HEAD,
            binding=_BINDING,
            bootstrap_resamples=200,
            seed=7,
            source=source,
            measured_at=measured_at,
        ),
    )


def _sizing_table(
    *, action_image: str | None = None, measured_date: str = "2026-12-20"
) -> dict[str, Any]:
    row = {
        "model": _BINDING["model"],
        "harness": _BINDING["harness"],
        "harness_version": _BINDING["harness_version"],
        "action_image": action_image or _BINDING["action_image"],
        "coverage_implementation": _BINDING["coverage_implementation"],
        "max_part_hunks": 80,
        "max_part_diff_lines": 600,
        "measured_parts": 200,
        "completed_parts": 200,
        "lower_bound": wilson_lower_bound(200, 200),
        "method": "wilson-one-sided-95",
        "date": measured_date,
    }
    return {
        "schemaVersion": 1,
        "kind": "mergecraft-split-sizing-table",
        "method": "wilson-one-sided-95",
        "minSamples": 200,
        "targetCompletion": 0.9,
        "rows": [row],
    }


def _live_quality(corpus: Any) -> dict[str, Any]:
    return _quality(corpus, source="recorded_live", measured_at="2026-12-20")


def _readiness(
    quality: dict[str, Any] | None,
    *,
    sizing_table: dict[str, Any] | None = None,
    record_date: str = "2027-01-03",
    quality_measured_at: str | None = "2026-12-20",
    promotion_started: str | None = "2026-12-20",
    disputed_approvals: int = 0,
    source_artifacts: list[str] | None = None,
) -> dict[str, Any]:
    module = _rollout()
    return cast(
        "dict[str, Any]",
        module.evaluate_readiness(
            binding=_BINDING,
            sizing_table=_sizing_table() if sizing_table is None else sizing_table,
            quality=quality,
            record_date=record_date,
            quality_measured_at=quality_measured_at if quality is not None else None,
            promotion_started=promotion_started,
            disputed_approvals=disputed_approvals,
            source_artifacts=(
                ["artifact://offline/recorded-results.json"]
                if source_artifacts is None
                else source_artifacts
            ),
        ),
    )


# ── Paired boundary corpus and observation contracts ───────────────────────


def test_boundary_corpus_has_40_distinct_changes_across_required_categories() -> None:
    module = _rollout()
    corpus = _corpus()
    assert len(corpus.cases) >= module.MIN_BOUNDARY_CHANGES == 40
    ids = [case.id for case in corpus.cases]
    assert len(set(ids)) == len(ids)
    categories = {case.category for case in corpus.cases}
    assert categories == set(module.BOUNDARY_CATEGORIES)
    problems = [
        case.id
        for case in corpus.cases
        if case.clean is not False
        or not case.expected_findings
        or not all(
            finding.severity in module.SEVERE_SEVERITIES for finding in case.expected_findings
        )
        or not case.seeded_interaction.strip()
        or case.enforced_cut.seed_part == case.enforced_cut.neighbor_part
        or case.enforced_cut.neighbor_path == case.expected_findings[0].path
    ]
    assert not problems, f"boundary cases missing recorded metadata: {problems}"
    module.validate_boundary_corpus(corpus)


def test_corpus_rejects_fewer_than_40_changes() -> None:  # honesty: allow text-only validation
    module = _rollout()
    payload = _corpus_payload()
    cases = payload.get("cases")
    assert isinstance(cases, list)
    payload["cases"] = cases[:39]
    corpus = module.BoundaryCorpus.model_validate(payload)
    with pytest.raises(module.RolloutValidationError, match="40"):
        module.validate_boundary_corpus(corpus)


def test_case_inside_one_part_is_rejected() -> None:  # honesty: allow text-only validation
    module = _rollout()
    payload = _corpus_payload()
    cases = payload.get("cases")
    assert isinstance(cases, list)
    first = copy.deepcopy(cases[0])
    assert isinstance(first, dict)
    findings = first["expected_findings"]
    assert isinstance(findings, list)
    assert findings
    seed_path = findings[0]["path"]
    cut = first["enforced_cut"]
    assert isinstance(cut, dict)
    cut["neighbor_path"] = seed_path
    cut["neighbor_part"] = cut["seed_part"]
    payload["cases"] = [first, *cases[1:]]
    corpus = module.BoundaryCorpus.model_validate(payload)
    with pytest.raises(module.RolloutValidationError, match=r"cut|cross"):
        module.validate_boundary_corpus(corpus)


def test_plan_pairs_three_repetitions_for_every_change_and_arm() -> None:
    module = _rollout()
    corpus = _corpus()
    pairs = module.plan_pairs(corpus)
    assert len(pairs) == len(corpus.cases) * module.REPETITIONS_PER_CHANGE
    assert len({row["pair_id"] for row in pairs}) == len(pairs)
    case_ids = {case.id for case in corpus.cases}
    assert pairs
    assert all(row["change_id"] in case_ids for row in pairs)
    assert all(row["repetition"] in (1, 2, 3) for row in pairs)
    assert all(row["arms"] == list(module.REQUIRED_ARMS) for row in pairs)


def test_quality_rejects_missing_arm_or_repetition() -> None:
    module = _rollout()
    corpus = _corpus()
    observations = _build_observations(corpus)
    missing = next(
        row for row in observations if row["arm"] == "full_split" and row["repetition"] == 3
    )
    observations = [row for row in observations if row is not missing]
    with pytest.raises(module.RolloutValidationError, match=r"missing|repetition|arm"):
        module.evaluate_quality(
            corpus,
            observations,
            head_sha=_HEAD,
            binding=_BINDING,
            bootstrap_resamples=100,
        )


def test_quality_rejects_duplicate_observations() -> None:
    module = _rollout()
    corpus = _corpus()
    observations = _build_observations(corpus)
    observations.append(copy.deepcopy(observations[0]))
    with pytest.raises(module.RolloutValidationError, match="duplicate"):
        module.evaluate_quality(
            corpus,
            observations,
            head_sha=_HEAD,
            binding=_BINDING,
            bootstrap_resamples=100,
        )


@pytest.mark.parametrize("mismatch", ["head", "binding"])
def test_quality_rejects_mismatched_head_or_binding(mismatch: str) -> None:
    module = _rollout()
    corpus = _corpus()
    observations = _build_observations(corpus)
    if mismatch == "head":
        observations[0]["head_sha"] = "b" * 40
    else:
        observations[0]["binding"]["action_image"] = "sha256:" + "b" * 64
    with pytest.raises(module.RolloutValidationError, match=r"head|binding"):
        module.evaluate_quality(
            corpus,
            observations,
            head_sha=_HEAD,
            binding=_BINDING,
            bootstrap_resamples=100,
        )


def test_quality_preserves_documented_single_review_noncompletion() -> None:
    module = _rollout()
    corpus = _corpus()
    observations = _build_observations(corpus)
    first_single = next(row for row in observations if row["arm"] == "single")
    pair_id = f"{first_single['change_id']}:rep{first_single['repetition']}"
    first_single.update(
        {
            "outcome": "incomplete",
            "incomplete_reason": "single review stopped before reading the full diff",
            "findings": [],
            "approved": False,
            "required_evidence_complete": False,
        }
    )
    result = _quality(corpus, observations)
    total_single = len(corpus.cases) * module.REPETITIONS_PER_CHANGE
    assert result["single_attrition"]["incomplete"] == 1
    assert result["single_attrition"]["total"] == total_single
    assert result["single_attrition"]["rate"] == pytest.approx(1 / total_single)
    assert any(
        "stopped before reading" in row["reason"] for row in result["single_attrition"]["reasons"]
    )
    pair = next(row for row in result["pairing"] if row["pair_id"] == pair_id)
    assert pair["eligibility"] == "unpaired_single_incomplete"
    assert pair["single_outcome"] == "incomplete"
    assert pair["single_incomplete_reason"] == "single review stopped before reading the full diff"

    undocumented = copy.deepcopy(observations)
    broken = next(
        row for row in undocumented if row["arm"] == "single" and row["outcome"] == "incomplete"
    )
    broken["incomplete_reason"] = ""
    with pytest.raises(module.RolloutValidationError, match=r"reason|documented"):
        module.evaluate_quality(
            corpus,
            undocumented,
            head_sha=_HEAD,
            binding=_BINDING,
            bootstrap_resamples=100,
        )


# ── Quality criteria and readiness record contracts ────────────────────────


def test_paired_recall_criterion_uses_the_cluster_interval_at_the_margin() -> None:
    _rollout()
    corpus = _corpus()
    pair_ids = [f"{case.id}:rep{repetition}" for case in corpus.cases for repetition in range(1, 4)]
    perfect = _quality(corpus)
    assert perfect["paired"]["severe_recall_difference"] == pytest.approx(0.0)
    assert perfect["paired"]["cluster_unit"] == "change_id"
    assert perfect["paired"]["clusters"] == len(corpus.cases)
    assert perfect["criteria"]["paired_margin_met"] is True
    assert perfect["criteria"]["pass"] is True
    assert perfect["status"] == "pass"

    # The point estimate (-2.5 pp) is inside the five-point margin, but the 97.5%
    # percentile of the change-cluster bootstrap falls below -5 pp. The interval
    # governs the criterion, so this fails.
    disagreeing = _quality(
        corpus,
        _build_observations(
            corpus,
            miss_pairs={(pair_id, "full_split") for pair_id in pair_ids[:3]},
        ),
    )
    difference = disagreeing["paired"]["severe_recall_difference"]
    interval = disagreeing["paired"]["severe_recall_difference_ci95"]
    assert difference == pytest.approx(-3 / 120)
    assert difference > -0.05
    assert isinstance(interval, list)
    assert len(interval) == 2
    assert interval[0] < -0.05
    assert interval[0] <= interval[1] <= difference + 0.05
    assert disagreeing["paired"]["severe_denominator"] > 0
    assert disagreeing["criteria"]["paired_margin_met"] is False
    assert disagreeing["criteria"]["pass"] is False
    assert disagreeing["status"] == "hold"

    below = _quality(
        corpus,
        _build_observations(
            corpus,
            miss_pairs={(pair_id, "full_split") for pair_id in pair_ids[:12]},
        ),
    )
    assert below["paired"]["severe_recall_difference"] == pytest.approx(-12 / 120)
    assert below["criteria"]["paired_margin_met"] is False
    assert below["criteria"]["pass"] is False
    assert below["status"] == "hold"


def test_cluster_interval_accounts_for_repeated_cases() -> None:
    _rollout()
    corpus = _corpus()
    pairs_by_change: dict[str, list[str]] = {}
    for case in corpus.cases:
        pairs_by_change[case.id] = [f"{case.id}:rep{rep}" for rep in (1, 2, 3)]
    changes = list(pairs_by_change)
    spread_misses = {(pairs_by_change[change][0], "full_split") for change in changes[:6]}
    concentrated_misses = {
        (pair_id, "full_split") for change in changes[:2] for pair_id in pairs_by_change[change]
    }
    spread = _quality(corpus, _build_observations(corpus, miss_pairs=spread_misses))
    concentrated = _quality(corpus, _build_observations(corpus, miss_pairs=concentrated_misses))
    assert spread["paired"]["severe_recall_difference"] == pytest.approx(-6 / 120)
    assert concentrated["paired"]["severe_recall_difference"] == pytest.approx(-6 / 120)
    spread_ci = spread["paired"]["severe_recall_difference_ci95"]
    concentrated_ci = concentrated["paired"]["severe_recall_difference_ci95"]
    assert isinstance(spread_ci, list)
    assert isinstance(concentrated_ci, list)
    assert spread["paired"]["clusters"] == concentrated["paired"]["clusters"] == 40
    assert (concentrated_ci[1] - concentrated_ci[0]) > (spread_ci[1] - spread_ci[0])


def test_boundary_recall_requires_90_percent_and_reports_interval() -> None:
    module = _rollout()
    corpus = _corpus()
    pair_ids = [
        f"{case.id}:rep{repetition}"
        for case in corpus.cases
        for repetition in range(1, module.REPETITIONS_PER_CHANGE + 1)
    ]
    at_threshold = _quality(
        corpus,
        _build_observations(
            corpus,
            miss_pairs={
                (pair_id, arm) for pair_id in pair_ids[:12] for arm in ("single", "full_split")
            },
        ),
    )
    assert at_threshold["boundary_recall"]["value"] == pytest.approx(0.9)
    assert at_threshold["boundary_recall"]["denominator"] == 120
    interval = at_threshold["boundary_recall"]["ci95"]
    assert isinstance(interval, list)
    assert len(interval) == 2
    assert 0.0 <= interval[0] <= interval[1] <= 1.0
    assert at_threshold["boundary_recall"]["ci95"] is not None
    assert at_threshold["criteria"]["boundary_recall_met"] is True

    below_threshold = _quality(
        corpus,
        _build_observations(
            corpus,
            miss_pairs={
                (pair_id, arm) for pair_id in pair_ids[:13] for arm in ("single", "full_split")
            },
        ),
    )
    assert below_threshold["boundary_recall"]["value"] == pytest.approx(107 / 120)
    assert below_threshold["criteria"]["boundary_recall_met"] is False
    assert below_threshold["criteria"]["pass"] is False


@pytest.mark.parametrize("arm", ["single", "split_no_integration", "full_split"])
def test_one_incomplete_approval_fails_the_gate_across_every_arm(arm: str) -> None:
    _rollout()
    corpus = _corpus()
    observations = _build_observations(corpus)
    target = next(row for row in observations if row["arm"] == arm)
    target["approved"] = True
    target["required_evidence_complete"] = False
    result = _quality(corpus, observations)
    assert result["per_arm"][arm]["incomplete_approvals"] == 1
    assert result["incomplete_approvals_total"] == 1
    assert result["criteria"]["zero_incomplete_approvals_met"] is False
    assert result["criteria"]["pass"] is False
    assert result["status"] == "hold"


def test_false_positives_are_reported_per_arm_without_gating() -> None:
    _rollout()
    corpus = _corpus()
    observations = _build_observations(corpus)
    first_full = next(row for row in observations if row["arm"] == "full_split")
    pair_id = f"{first_full['change_id']}:rep{first_full['repetition']}"
    first_full["findings"] = [*first_full["findings"], dict(_EXTRA_FP)]
    result = _quality(corpus, observations)
    assert result["per_arm"]["full_split"]["false_positives"] == 1
    assert result["per_arm"]["single"]["false_positives"] == 0
    assert result["per_arm"]["full_split"]["false_positives_per_change"] == pytest.approx(
        1 / len(corpus.cases)
    )
    assert result["pairing"]
    assert any(row["pair_id"] == pair_id for row in result["pairing"])
    assert result["criteria"]["pass"] is True


def test_missing_measurements_leave_readiness_pending() -> None:
    module = _rollout()
    record = module.evaluate_readiness(
        binding=_BINDING,
        sizing_table=None,
        quality=None,
        record_date="2026-12-23",
        quality_measured_at=None,
        promotion_started=None,
        disputed_approvals=0,
        source_artifacts=[],
    )
    assert record["status"] == "pending"
    assert record["promotion_eligible"] is False
    assert record["stages"]["promotions"]["eligible"] is False
    assert record["stages"]["promotions"]["requires_operator_consent"] is True
    assert record["stages"]["pull_requests"]["eligible"] is False
    assert record["stages"]["pull_requests"]["requires_operator_consent"] is True
    reasons = " ".join(record["reasons"]).lower()
    assert "sizing" in reasons
    assert "quality" in reasons
    assert record["rollback"] == {"setting": "review.splitReview.mode", "value": "manual"}
    assert record["ordinary_test_prs_require_operator_consent"] is True


def test_wrong_image_in_sizing_row_leaves_readiness_pending() -> None:
    _rollout()
    corpus = _corpus()
    record = _readiness(
        _live_quality(corpus),
        sizing_table=_sizing_table(action_image="sha256:" + "c" * 64),
    )
    assert record["status"] == "pending"
    assert record["promotion_eligible"] is False
    assert record["stages"]["promotions"]["eligible"] is False
    assert record["sizing"]["resolved"] is False
    assert "image" in " ".join(record["reasons"]).lower()


def test_synthetic_quality_never_passes_readiness_but_recorded_results_can() -> None:
    _rollout()
    corpus = _corpus()
    synthetic = _quality(corpus)
    assert synthetic["synthetic"] is True
    assert synthetic["pipeline_test_only"] is True
    assert synthetic["criteria"]["pass"] is True
    pending = _readiness(synthetic)
    assert pending["status"] == "pending"
    assert pending["promotion_eligible"] is False
    assert pending["stages"]["promotions"]["eligible"] is False
    assert pending["stages"]["pull_requests"]["eligible"] is False
    assert "synthetic" in " ".join(pending["reasons"]).lower()

    ready = _readiness(_live_quality(corpus))
    assert ready["status"] == "pass"
    assert ready["promotion_eligible"] is True
    assert ready["stages"]["promotions"]["eligible"] is True
    assert ready["stages"]["promotions"]["requires_operator_consent"] is True
    assert ready["stages"]["pull_requests"]["eligible"] is True
    assert ready["stages"]["pull_requests"]["requires_operator_consent"] is True
    assert ready["binding"] == _BINDING
    assert ready["sizing"]["resolved"] is True
    assert ready["sizing"]["row"]["action_image"] == _BINDING["action_image"]
    assert ready["quality"]["criteria_passed"] is True
    assert ready["source_artifacts"] == ["artifact://offline/recorded-results.json"]
    assert ready["dates"]["observation_days"] == 14
    assert ready["rollback"] == {"setting": "review.splitReview.mode", "value": "manual"}
    assert ready["ordinary_test_prs_require_operator_consent"] is True


def test_promotion_and_ordinary_pr_stages_are_distinct_with_a_clean_window() -> None:
    _rollout()
    corpus = _corpus()
    quality = _live_quality(corpus)

    promotions_only = _readiness(quality, promotion_started=None)
    assert promotions_only["promotion_eligible"] is True
    assert promotions_only["stages"]["promotions"]["eligible"] is True
    assert promotions_only["stages"]["pull_requests"]["eligible"] is False
    assert promotions_only["stages"]["pull_requests"]["requires_operator_consent"] is True
    assert "promotion" in " ".join(promotions_only["stages"]["pull_requests"]["reasons"]).lower()

    short = _readiness(quality, record_date="2027-01-02")
    assert short["promotion_eligible"] is True
    assert short["stages"]["pull_requests"]["eligible"] is False
    assert short["stages"]["pull_requests"]["observed_days"] == 13
    assert "14" in " ".join(short["stages"]["pull_requests"]["reasons"])

    pre_promotion = _readiness(quality, promotion_started="2026-12-19")
    assert pre_promotion["promotion_eligible"] is True
    assert pre_promotion["stages"]["pull_requests"]["eligible"] is False
    pre_reason = " ".join(pre_promotion["stages"]["pull_requests"]["reasons"]).lower()
    assert "before" in pre_reason or "pre-promotion" in pre_reason

    future = _readiness(
        quality,
        record_date="2027-01-03",
        promotion_started="2027-01-04",
    )
    assert future["promotion_eligible"] is True
    assert future["stages"]["pull_requests"]["eligible"] is False
    assert "future" in " ".join(future["stages"]["pull_requests"]["reasons"]).lower()

    disputed = _readiness(quality, disputed_approvals=1)
    assert disputed["promotion_eligible"] is True
    assert disputed["stages"]["pull_requests"]["eligible"] is False
    assert "disputed" in " ".join(disputed["stages"]["pull_requests"]["reasons"]).lower()

    missing = _readiness(None, promotion_started="2026-12-20")
    assert missing["stages"]["promotions"]["eligible"] is False
    assert missing["stages"]["pull_requests"]["eligible"] is False
    assert "quality" in " ".join(missing["stages"]["pull_requests"]["reasons"]).lower()

    ready = _readiness(quality)
    assert ready["status"] == "pass"
    assert ready["stages"]["promotions"]["eligible"] is True
    assert ready["stages"]["pull_requests"]["eligible"] is True
    assert ready["stages"]["pull_requests"]["observed_days"] == 14
    assert ready["ordinary_test_prs_require_operator_consent"] is True


# ── W3.2 record and docs ────────────────────────────────────────────────────


def test_committed_rollout_record_is_pending_with_the_current_binding() -> None:
    module = _rollout()
    record = cast("dict[str, Any]", module.load_rollout_record())
    assert record["status"] == "pending"
    assert record["promotion_eligible"] is False
    assert record["binding"]["model"] == "opencode-go/deepseek-v4.1-flash"
    assert record["binding"]["harness"] == "opencode"
    assert record["binding"]["harness_version"] == "2.6.4"
    assert record["binding"]["action_image"] == (
        "sha256:b9cd0ece3e6d9278c0cf3cd8f0555930849b02b34bb64cbace5e533b7668f83c"
    )
    table = json.loads((REPO_ROOT / ".mergecraft/split-sizing.json").read_text(encoding="utf-8"))
    row = record["sizing"]["row"]
    assert record["sizing"]["resolved"] is True
    assert row in table["rows"]
    checked_items = list(record["binding"].items())
    assert checked_items
    assert all(row[field] == value for field, value in checked_items)
    ledger = REPO_ROOT / "evals/labeled_pr_accuracy/split_sizing_2026-12-24.csv"
    with ledger.open(encoding="utf-8") as handle:
        parts = list(csv.DictReader(handle))
    dense = ledger.with_name("split_sizing_dense_2026-12-24.csv")
    with dense.open(encoding="utf-8") as handle:
        targeted = list(csv.DictReader(handle))
    assert len(targeted) == 37
    assert len({part["source"] for part in targeted}) == 13
    assert len({part["part_digest"] for part in targeted}) == len(targeted)
    assert all(55 <= int(part["hunks"]) <= 160 for part in targeted)
    assert all(0 < int(part["diff_lines"]) <= 2914 for part in targeted)
    parts.extend(targeted)
    assert len({part["sha256"] for part in parts}) == len(parts)
    assert len({(part["source"], part["part"]) for part in parts}) == len(parts)
    eligible = [part for part in parts if part["status"] != "excluded"]
    assert len(eligible) == row["measured_parts"] == 237
    assert sum(part["status"] == "completed" for part in eligible) == row["completed_parts"] == 234
    assert max(int(part["hunks"]) for part in eligible) == row["max_part_hunks"]
    assert max(int(part["diff_lines"]) for part in eligible) == row["max_part_diff_lines"]
    assert row["lower_bound"] == pytest.approx(wilson_lower_bound(234, 237))
    assert record["quality"]["present"] is False
    assert record["stages"]["promotions"]["eligible"] is False
    assert record["stages"]["pull_requests"]["eligible"] is False
    assert record["stages"]["pull_requests"]["requires_operator_consent"] is True
    assert record["rollback"] == {"setting": "review.splitReview.mode", "value": "manual"}
    assert record["ordinary_test_prs_require_operator_consent"] is True
    reasons = " ".join(record["reasons"]).lower()
    assert "sizing" not in reasons
    assert "quality" in reasons
    serialized = json.dumps(record)
    assert "sk-" not in serialized
    assert "/Users/" not in serialized


def test_rollout_docs_and_eval_readme_describe_the_pending_record() -> None:
    module = _rollout()
    assert module is not None
    doc = REPO_ROOT / "docs" / "split-review-rollout.md"
    assert doc.is_file()
    text = doc.read_text(encoding="utf-8").lower()
    for term in (
        "pending",
        "hold",
        "rollback",
        "manual",
        "two weeks",
        "five percentage points",
        "95%",
        "90%",
        "40",
        "false positives",
        "recovery",
        "sizing",
        "incomplete",
        "operator consent",
    ):
        assert term in text, f"docs/split-review-rollout.md missing {term!r}"
    manifest = yaml.safe_load((REPO_ROOT / "docs" / "manifest.yaml").read_text(encoding="utf-8"))
    paths = {row.get("path") for row in manifest.get("pages", []) if isinstance(row, dict)}
    assert "docs/split-review-rollout.md" in paths
    readme = (REPO_ROOT / "evals" / "labeled_pr_accuracy" / "README.md").read_text(encoding="utf-8")
    lowered = readme.lower()
    assert "paired boundary" in lowered
    assert "rollout" in lowered


# ── Corpus distinctness, diff applicability and hardening regressions ───────


def test_boundary_corpus_has_no_normalized_seed_clones() -> None:
    _rollout()
    corpus = _corpus()
    normalized_diffs = [re.sub(r"\d+", "#", case.diff) for case in corpus.cases]
    assert len(set(normalized_diffs)) == len(corpus.cases) == 40
    normalized_payloads = [
        re.sub(
            r"\d+",
            "#",
            "\n".join(
                [
                    case.diff,
                    case.seeded_interaction,
                    *[f"{item.path}\n{item.content}" for item in case.files],
                ]
            ),
        )
        for case in corpus.cases
    ]
    assert len(set(normalized_payloads)) == len(corpus.cases) == 40


def test_corpus_rejects_normalized_clone() -> None:  # honesty: allow text-only validation
    module = _rollout()
    payload = _corpus_payload()
    cases = payload.get("cases")
    assert isinstance(cases, list)
    clone = copy.deepcopy(cases[0])
    assert isinstance(clone, dict)
    clone["id"] = clone["id"] + "-renamed-clone"
    for key in ("diff", "seeded_interaction"):
        text = clone[key]
        clone[key] = text.replace("2", "7").replace("1", "9")
    for item in clone["files"]:
        item["content"] = item["content"].replace("2", "7").replace("1", "9")
    payload["cases"] = [*cases, clone]
    corpus = module.BoundaryCorpus.model_validate(payload)
    with pytest.raises(module.RolloutValidationError, match=r"normalized|clone|repeat"):
        module.validate_boundary_corpus(corpus)


def test_boundary_case_diffs_apply_to_recorded_base_files() -> None:
    _rollout()
    corpus = _corpus()
    problems: list[str] = []
    for case in corpus.cases:
        files = {item.path: item.content for item in case.files}
        sections = re.split(r"(?m)^diff --git ", case.diff)[1:]
        changed_paths: list[str] = []
        for section in sections:
            lines = section.splitlines(keepends=True)
            match = re.search(r" b/(\S+)", lines[0])
            if match is None:
                problems.append(f"{case.id}: malformed diff header")
                continue
            path = match.group(1)
            changed_paths.append(path)
            if path not in files:
                problems.append(f"{case.id}: changed path {path} has no base file content")
                continue
            try:
                after = _apply_unified_diff("diff --git " + section, files[path])
            except (ValueError, IndexError):
                problems.append(f"{case.id}: diff does not apply to {path}")
                continue
            if after == files[path]:
                problems.append(f"{case.id}: diff leaves {path} unchanged")
        if not changed_paths:
            problems.append(f"{case.id}: has no changed paths")
    assert not problems, "\n".join(problems)


def test_incompatible_migrations_include_unchanged_broken_readers() -> None:
    _rollout()
    corpus = _corpus()
    migration_cases = [
        case
        for case in corpus.cases
        if case.category == "incompatible_migration" and case.unchanged_reader is not None
    ]
    assert len(migration_cases) >= 5
    problems: list[str] = []
    for case in migration_cases:
        reader = case.unchanged_reader or ""
        files = {item.path: item.content for item in case.files}
        changed_paths = set(re.findall(r"^\+\+\+ b/(\S+)$", case.diff, flags=re.MULTILINE))
        if reader not in files:
            problems.append(f"{case.id}: missing unchanged reader context")
        if reader in changed_paths:
            problems.append(f"{case.id}: unchanged reader is in the diff")
        if reader not in case.seeded_interaction:
            problems.append(f"{case.id}: interaction does not name the unchanged reader")
    assert not problems, "\n".join(problems)


def test_readiness_rejects_bare_forged_criteria_without_observations() -> None:
    _rollout()
    corpus = _corpus()
    live = _live_quality(corpus)
    forged = copy.deepcopy(live)
    forged["criteria"] = {
        "paired_margin_met": True,
        "boundary_recall_met": True,
        "zero_incomplete_approvals_met": True,
        "pass": True,
    }
    forged.pop("observations")
    record = _readiness(forged)
    assert record["promotion_eligible"] is False
    assert record["status"] == "pending"
    reasons = " ".join(record["reasons"]).lower()
    assert "missing" in reasons
    assert "observations" in reasons

    failing = copy.deepcopy(live)
    failing["observations"][0]["findings"] = []
    record = _readiness(failing)
    assert record["promotion_eligible"] is False
    assert record["status"] == "pending"
    assert "inconsistent" in " ".join(record["reasons"]).lower()


def test_readiness_rejects_incomplete_or_retagged_recorded_evidence() -> None:
    _rollout()
    corpus = _corpus()
    live = _live_quality(corpus)

    short = copy.deepcopy(live)
    short["observations"] = short["observations"][:-1]
    record = _readiness(short)
    assert record["status"] == "pending"
    assert record["promotion_eligible"] is False
    assert "incomplete" in " ".join(record["reasons"]).lower()

    bad_denominator = copy.deepcopy(live)
    bad_denominator["paired"]["severe_denominator"] = 0
    record = _readiness(bad_denominator)
    assert record["status"] == "pending"
    assert "inconsistent" in " ".join(record["reasons"]).lower()

    bad_binding = copy.deepcopy(live)
    bad_binding["binding"]["action_image"] = "sha256:" + "d" * 64
    record = _readiness(bad_binding)
    assert record["status"] == "pending"
    assert "binding" in " ".join(record["reasons"]).lower()

    no_date = copy.deepcopy(live)
    no_date["measured_at"] = None
    record = _readiness(no_date)
    assert record["status"] == "pending"
    assert "date" in " ".join(record["reasons"]).lower()

    for invalid in ("2026-13-40", "yesterday", ""):
        bad_date = copy.deepcopy(live)
        bad_date["measured_at"] = invalid
        record = _readiness(bad_date)
        assert record["status"] == "pending"
        assert record["promotion_eligible"] is False
        assert "recorded quality measurement date is invalid or missing" in record["reasons"]

    retagged = copy.deepcopy(live)
    retagged["source"] = "synthetic_fixture"
    record = _readiness(retagged)
    assert record["status"] == "pending"
    assert "synthetic" in " ".join(record["reasons"]).lower()

    synthetic_label = copy.deepcopy(live)
    synthetic_label["synthetic"] = True
    record = _readiness(synthetic_label)
    assert record["status"] == "pending"
    assert "synthetic" in " ".join(record["reasons"]).lower()

    missing_artifacts = _readiness(live, source_artifacts=[])
    assert missing_artifacts["status"] == "pending"
    assert "artifacts" in " ".join(missing_artifacts["reasons"]).lower()

    wrong_counts = copy.deepcopy(live)
    wrong_counts["changes"] = 39
    record = _readiness(wrong_counts)
    assert record["status"] == "pending"
    assert record["promotion_eligible"] is False


def test_corpus_rejects_bad_base_file_and_hunk() -> None:  # honesty: allow text-only validation
    module = _rollout()
    payload = _corpus_payload()
    cases = payload.get("cases")
    assert isinstance(cases, list)
    first = cases[0]
    assert isinstance(first, dict)

    missing = copy.deepcopy(first)
    match = re.search(r"^\+\+\+ b/(\S+)$", missing["diff"], flags=re.MULTILINE)
    assert match is not None
    changed_path = match.group(1)
    missing["files"] = [item for item in missing["files"] if item.get("path") != changed_path]
    corpus = module.BoundaryCorpus.model_validate({**payload, "cases": [missing, *cases[1:]]})
    with pytest.raises(module.RolloutValidationError, match=r"base file|file content"):
        module.validate_boundary_corpus(corpus)

    stale = copy.deepcopy(first)
    lines = stale["diff"].splitlines(keepends=True)
    context_indices = [
        index
        for index, line in enumerate(lines)
        if line.startswith(" ") and not line.startswith("---")
    ]
    assert context_indices
    lines[context_indices[0]] = " completely different context\n"
    stale["diff"] = "".join(lines)
    corpus = module.BoundaryCorpus.model_validate({**payload, "cases": [stale, *cases[1:]]})
    with pytest.raises(module.RolloutValidationError, match=r"apply|context|removed|base"):
        module.validate_boundary_corpus(corpus)


def test_readiness_rejects_caller_date_override_mismatch() -> None:
    _rollout()
    corpus = _corpus()
    live = _live_quality(corpus)
    record = _readiness(
        live,
        quality_measured_at="2026-12-21",
        promotion_started="2026-12-21",
    )
    assert record["status"] == "pending"
    assert record["promotion_eligible"] is False
    reasons = " ".join(record["reasons"]).lower()
    assert "does not match" in reasons
    assert "quality measurement date" in reasons

    future = _quality(corpus, source="recorded_live", measured_at="2027-01-05")
    record = _readiness(
        future,
        quality_measured_at="2026-12-20",
        promotion_started="2026-12-21",
        record_date="2027-01-03",
    )
    assert record["status"] == "pending"
    assert record["promotion_eligible"] is False
    reasons = " ".join(record["reasons"]).lower()
    assert "does not match" in reasons
    assert "future" in reasons


def test_unified_diff_parser_handles_additions_deletions_and_multi_hunks() -> None:
    from evals.labeled_pr_accuracy.rollout_corpus import (
        RolloutValidationError,
        _apply_unified_diff,
    )

    base = "a\nb\nc\nd\ne\nf\ng\n"
    header = [
        "diff --git a/f.txt b/f.txt\n",
        "--- a/f.txt\n",
        "+++ b/f.txt\n",
    ]
    multi = [
        *header,
        "@@ -1,3 +1,4 @@\n",
        " a\n",
        "-b\n",
        "+B\n",
        "+extra\n",
        " c\n",
        "@@ -5,3 +6,3 @@\n",
        " e\n",
        "-f\n",
        "+F\n",
        " g\n",
    ]
    assert _apply_unified_diff("case", "f.txt", multi, base) == ("a\nB\nextra\nc\nd\ne\nF\ng\n")
    addition = [
        *header,
        "@@ -1,3 +1,4 @@\n",
        " one\n",
        " two\n",
        " three\n",
        "+four\n",
    ]
    assert _apply_unified_diff("case", "f.txt", addition, "one\ntwo\nthree\n") == (
        "one\ntwo\nthree\nfour\n"
    )
    deletion = [
        *header,
        "@@ -1,3 +1,2 @@\n",
        " one\n",
        "-two\n",
        " three\n",
    ]
    assert _apply_unified_diff("case", "f.txt", deletion, "one\ntwo\nthree\n") == ("one\nthree\n")

    bad_count = [
        *header,
        "@@ -1,4 +1,2 @@\n",
        " one\n",
        "-two\n",
        " three\n",
    ]
    with pytest.raises(RolloutValidationError, match=r"line counts|counts do not match"):
        _apply_unified_diff("case", "f.txt", bad_count, "one\ntwo\nthree\nfour\n")

    out_of_bounds = [
        *header,
        "@@ -8,2 +8,2 @@\n",
        " one\n",
        "-two\n",
        "+TWO\n",
    ]
    with pytest.raises(RolloutValidationError, match=r"out of bounds"):
        _apply_unified_diff("case", "f.txt", out_of_bounds, "one\ntwo\nthree\n")

    overlap = [
        *header,
        "@@ -1,3 +1,3 @@\n",
        " one\n",
        "-two\n",
        "+TWO\n",
        " three\n",
        "@@ -2,2 +2,2 @@\n",
        "-two\n",
        "+TWO\n",
        " three\n",
    ]
    with pytest.raises(RolloutValidationError, match=r"overlap|out-of-order"):
        _apply_unified_diff("case", "f.txt", overlap, "one\ntwo\nthree\n")

    wrong_new_offset = [
        *header,
        "@@ -1,2 +5,2 @@\n",
        " one\n",
        "-two\n",
        "+TWO\n",
    ]
    with pytest.raises(RolloutValidationError, match=r"new offset"):
        _apply_unified_diff("case", "f.txt", wrong_new_offset, "one\ntwo\nthree\n")


@pytest.mark.parametrize("case", _corpus().cases, ids=lambda case: case.id)
def test_boundary_diffs_follow_git_path_order(case: Any) -> None:
    paths = re.findall(r"^diff --git a/(\S+) b/", case.diff, flags=re.MULTILINE)
    assert paths == sorted(paths), case.id


def test_migration_breaks_are_introduced_by_the_head() -> None:
    operations = {
        "rename_label": "rename_column('items', 'label', 'name')",
        "integer_total": "alter_column('invoices', 'total', type='integer')",
        "drop_legacy": "drop_column('orders', 'legacy_code')",
        "split_users": "rename_table('users', 'profiles'",
        "add_region": "add_column('orders', 'region', nullable=False)",
        "rename_orders": "rename_table('orders', 'purchases')",
        "rename_email": "rename_column('contacts', 'email', 'email_address')",
        "type_total": "alter_column('payments', 'total_cents', type='integer')",
        "drop_active": "drop_column('catalog', 'is_active')",
        "alter_signup": "add_column('signups', 'region', nullable=False)",
    }
    migrations = [c for c in _corpus().cases if c.category == "incompatible_migration"]
    for case in migrations:
        path = case.expected_findings[0].path
        name = path.removeprefix("migrations/").removesuffix(".py")
        _check_migration(case, name, operations.pop(name))
    assert not operations


def _check_migration(case: Any, name: str, operation: str) -> None:
    from evals.labeled_pr_accuracy.rollout_corpus import boundary_postimages

    path = case.expected_findings[0].path
    base = {item.path: item.content for item in case.files}
    head = boundary_postimages(case)
    assert base[path] == "def upgrade(schema):\n    return schema\n"
    assert operation in head[path]
    assert "create_view" not in head[path]
    assert "add_default" not in head[path]
    if case.unchanged_reader:
        _check_registry(case, name, base, head)


def _check_registry(case: Any, name: str, base: dict[str, str], head: dict[str, str]) -> None:
    assert head[case.unchanged_reader] == base[case.unchanged_reader]
    assert head[case.enforced_cut.neighbor_path] == f"MIGRATIONS = ['{name}']\n"


@pytest.mark.parametrize("case", _corpus().cases, ids=lambda case: case.id)
@pytest.mark.parametrize("side", ["seed", "consumer"])
def test_one_diagnosis_counts_once_on_either_side_of_every_cut(case: Any, side: str) -> None:
    from evals.labeled_pr_accuracy.rollout_quality import _score_observation

    seed = _seeded_findings(case)[0]
    consumer = {
        **seed,
        "path": case.unchanged_reader or case.enforced_cut.neighbor_path,
        "start_line": case.consumer_line,
        "end_line": case.consumer_line,
        "severity": "Minor",
    }
    row = seed if side == "seed" else consumer
    score = _score_observation(case, {"findings": [row]}, slack=0)
    assert score["severe_found"] == score["all_found"] == 1, case.id
    unrelated = {**row, "message": "This line is unreachable."}
    miss = _score_observation(case, {"findings": [unrelated]}, slack=3)
    assert miss["all_found"] == 0, case.id
    assert miss["false_positives"] == 1
    both = _score_observation(case, {"findings": [seed, consumer]}, slack=0)
    assert both["severe_found"] == both["severe_total"] == 1
    assert both["false_positives"] == 1


def test_boundary_diagnosis_rejects_spurious_locality_and_code_excerpts() -> None:
    from evals.labeled_pr_accuracy.rollout_quality import _score_observation

    corpus = {case.id: case for case in _corpus().cases}
    case = corpus["rename-label-incompatible_migration"]
    seed = _seeded_findings(case)[0]
    message = "The query still selects label after items.label was renamed to name."
    reader = {**seed, "path": case.enforced_cut.neighbor_path, "message": message}
    assert _score_observation(case, {"findings": [reader]}, slack=0)["severe_found"] == 1
    unrelated = "Removing the filter includes inactive rows."
    for row in (
        {**reader, "message": unrelated, "evidence": message},
        {**reader, "message": f"{unrelated}\n```sql\n{message}\n```"},
        {**reader, "message": f"{unrelated}\n> {message}"},
        {**reader, "message": f"{unrelated}\n    {message}"},
        {**reader, "message": "Stripping label fails when the value is null."},
        {**reader, "path": "unrelated.py"},
        {**reader, "start_line": 4, "end_line": 4},
        {**reader, "end_line": 500},
        {**seed, "message": "The migration drops an index on items.label."},
    ):
        assert _score_observation(case, {"findings": [row]}, slack=3)["all_found"] == 0


def test_boundary_case_rejects_ambiguous_seed_labels() -> None:
    from pydantic import ValidationError

    case = _corpus().cases[0]
    raw = case.model_dump()
    raw["expected_findings"] *= 2
    with pytest.raises(ValidationError, match="exactly one"):
        type(case).model_validate(raw)


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Renaming retry_count breaks the scheduler because it still reads retry_count.", 1),
        ("The scheduler still reads retry_count during pre_renaming.", 0),
        ("The scheduler still reads retry_count.\n\n```\nrenaming\n```", 0),
        ("Renaming retry_count changes its spelling.", 0),
    ],
)
def test_retry_key_renaming_requires_a_whole_word_and_the_consumer(
    message: str, expected: int
) -> None:
    from evals.labeled_pr_accuracy.rollout_quality import _score_observation

    case = next(c for c in _corpus().cases if c.id == "retry-count-renamed_configuration")
    row = {**_seeded_findings(case)[0], "message": message}
    assert _score_observation(case, {"findings": [row]}, slack=0)["severe_found"] == expected


@pytest.mark.parametrize(
    ("case_id", "message", "expected"),
    [
        ("search-pages-stale_caller", "run_search passes a page number as an offset.", 1),
        ("parse-int-stale_caller", "load_limit now raises TypeError on strings.", 1),
        ("session-expiry-removed_authorization", "This removes the session expiry check.", 1),
        ("drop-legacy-incompatible_migration", "Dropping legacy_code breaks the exporter.", 1),
        (
            "unchanged-orders-table-incompatible_migration",
            "The reader queries orders, which no longer exists.",
            1,
        ),
        (
            "unchanged-orders-table-incompatible_migration",
            "The orders reader no longer exists_here.",
            0,
        ),
        (
            "unchanged-orders-table-incompatible_migration",
            "The orders reader no longer. Exists.",
            0,
        ),
        (
            "unchanged-insert-region-incompatible_migration",
            "The insert fails for missing `region`.",
            1,
        ),
        (
            "required-region-incompatible_migration",
            "Existing rows cannot satisfy region NOT NULL.",
            0,
        ),
        ("timeout-unit-renamed_configuration", "timeout_s lookup ignores request_timeout_ms.", 1),
        ("session-expiry-removed_authorization", "The session expiry value is unused.", 0),
    ],
)
def test_boundary_diagnosis_alternatives(case_id: str, message: str, expected: int) -> None:
    from evals.labeled_pr_accuracy.rollout_quality import _score_observation

    case = next(c for c in _corpus().cases if c.id == case_id)
    row = {**_seeded_findings(case)[0], "message": message}
    assert _score_observation(case, {"findings": [row]}, slack=0)["severe_found"] == expected
