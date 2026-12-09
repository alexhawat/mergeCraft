"""Unit tests for labeled PR accuracy scoring (deterministic, no reviewer)."""

from __future__ import annotations

from evals.labeled_pr_accuracy.schema import (
    GroundTruthFinding,
    LabeledCase,
    load_corpus,
    validate_corpus_anchors,
)
from evals.labeled_pr_accuracy.scoring import aggregate_suite, score_labeled_case

from mergecraft.evals.scoring import ReportedFinding


def _case(*, clean: bool = False) -> LabeledCase:
    findings: list[GroundTruthFinding] = []
    if not clean:
        findings.append(
            GroundTruthFinding(
                id="gt-1",
                path="src/a.py",
                start_line=10,
                end_line=12,
                severity="Major",
                category="Functional Correctness",
                title="bug",
            )
        )
    return LabeledCase(
        id="case-1",
        title="synthetic",
        clean=clean,
        diff="diff --git a/src/a.py\n",
        expected_findings=findings,
    )


def test_no_findings_misses_all_issues() -> None:
    report = score_labeled_case(_case(), [], slack=0)
    assert report.found == 0
    assert report.recall == 0.0
    assert report.missed_issue_ids == ["gt-1"]


def test_overlapping_finding_matches_despite_wording() -> None:
    finding = ReportedFinding(
        path="src/a.py",
        start_line=11,
        end_line=11,
        severity="Minor",
        category="Maintainability & Code Quality",
        message="different words",
    )
    report = score_labeled_case(_case(), [finding], slack=3)
    assert report.found == 1
    assert report.recall == 1.0
    assert report.matches[0].severity_agrees is False


def test_wrong_file_does_not_match() -> None:
    finding = ReportedFinding(
        path="src/other.py",
        start_line=11,
        end_line=11,
        severity="Major",
        category="Functional Correctness",
        message="x",
    )
    report = score_labeled_case(_case(), [finding], slack=3)
    assert report.found == 0
    assert report.unmatched_finding_indexes == [0]


def test_duplicate_findings_flagged() -> None:
    first = ReportedFinding(
        path="src/a.py",
        start_line=10,
        end_line=10,
        severity="Major",
        category="Functional Correctness",
        message="a",
    )
    second = ReportedFinding(
        path="src/a.py",
        start_line=11,
        end_line=11,
        severity="Major",
        category="Functional Correctness",
        message="b",
    )
    report = score_labeled_case(_case(), [first, second], slack=3)
    assert report.found == 1
    assert report.duplicate_finding_indexes == [1]


def test_bug_case_extra_finding_does_not_inflate_clean_fp_rate() -> None:
    bug = _case()
    clean = LabeledCase(
        id="clean-1",
        title="clean",
        clean=True,
        diff="diff --git a/src/a.py\n",
        expected_findings=[],
    )
    extra = ReportedFinding(
        path="src/a.py",
        start_line=99,
        end_line=99,
        severity="Minor",
        category="Maintainability & Code Quality",
        message="noise on bug case",
    )
    nit = ReportedFinding(
        path="src/x.py",
        start_line=1,
        end_line=1,
        severity="Minor",
        category="Maintainability & Code Quality",
        message="nit",
    )
    metrics = aggregate_suite(
        [
            (bug.id, score_labeled_case(bug, [extra], slack=0)),
            (clean.id, score_labeled_case(clean, [nit], slack=0)),
        ],
        mode="test",
        pipeline_test_only=True,
    )
    assert metrics.clean_case_fp_rate == 1.0
    assert metrics.false_positives_on_clean == 1


def test_corpus_expected_findings_touch_added_diff_lines() -> None:
    corpus = load_corpus()
    validate_corpus_anchors(corpus)


def test_clean_case_counts_false_positive() -> None:
    finding = ReportedFinding(
        path="src/a.py",
        start_line=1,
        end_line=1,
        severity="Minor",
        category="Maintainability & Code Quality",
        message="nit",
    )
    report = score_labeled_case(_case(clean=True), [finding], slack=0)
    assert report.total_issues == 0
    assert report.false_positives == 1
    assert report.recall == 1.0
