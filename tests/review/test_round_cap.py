"""Review round cap (#1166)."""

from __future__ import annotations

from mergecraft.agents.gates import blocking_findings, decide_approval
from mergecraft.analyzers.finding import Finding, make_finding
from mergecraft.config.settings import RepoSettings, ReviewSettings
from mergecraft.review.round_cap import (
    max_review_rounds,
    review_round_cap_exceeded,
    round_cap_findings_for_run,
)


def test_under_at_over_cap_boundaries() -> None:
    cap = 3
    assert not review_round_cap_exceeded(round_index=2, cap=cap)
    assert not review_round_cap_exceeded(round_index=3, cap=cap)
    assert review_round_cap_exceeded(round_index=4, cap=cap)


def test_cap_finding_only_once() -> None:
    settings = RepoSettings(review=ReviewSettings(max_review_rounds=3))
    first = round_cap_findings_for_run(round_index=4, settings=settings, already_posted=False)
    second = round_cap_findings_for_run(round_index=4, settings=settings, already_posted=True)
    assert len(first) == 1
    assert second == []


def _blocker() -> Finding:
    return make_finding(
        tool="reviewer",
        rule_id="null-dereference",
        category="Functional Correctness",
        severity="Major",
        confidence="certain",
        message="`user` is None on the anonymous path and is dereferenced.",
        path="src/app.py",
        start_line=10,
        end_line=10,
        source="agent",
        scope="change",
    )


def _cap_finding(round_index: int = 5) -> Finding:
    settings = RepoSettings(review=ReviewSettings(max_review_rounds=3))
    return round_cap_findings_for_run(
        round_index=round_index, settings=settings, already_posted=False
    )[0]


def test_cap_finding_is_advisory() -> None:
    finding = _cap_finding()
    assert finding.introduced_by_pr == "true"
    assert finding.severity == "Minor"
    assert blocking_findings([finding]) == []


def test_cap_never_changes_the_approval() -> None:
    """Past the cap the verdict is the one the code alone would get."""
    cap = _cap_finding()
    blocker = _blocker()
    for findings in ([], [blocker]):
        for run_succeeded in (True, False):
            for tier in ("trusted", "untrusted"):
                without = decide_approval(findings, run_succeeded=run_succeeded, tier=tier)
                with_cap = decide_approval([*findings, cap], run_succeeded=run_succeeded, tier=tier)
                assert with_cap == without, (findings, run_succeeded, tier)


def test_cap_does_not_fail_a_run_with_only_minor_code_findings() -> None:
    minor = _blocker().model_copy(update={"severity": "Minor"})
    assert decide_approval([minor], run_succeeded=True, tier="trusted") == "success"
    assert decide_approval([minor, _cap_finding()], run_succeeded=True, tier="trusted") == "success"


def test_cap_alone_is_not_evidence_that_a_review_ran() -> None:
    """An empty findings list is neutral here; the cap row must not make it success."""
    assert decide_approval([], run_succeeded=True, tier="trusted") == "neutral"
    assert decide_approval([_cap_finding()], run_succeeded=True, tier="trusted") == "neutral"


def test_cap_does_not_lift_a_blocker_or_an_untrusted_run() -> None:
    cap = _cap_finding()
    assert decide_approval([_blocker(), cap], run_succeeded=True, tier="trusted") == "failure"
    assert decide_approval([cap], run_succeeded=True, tier="untrusted") != "success"
    assert decide_approval([cap], run_succeeded=False, tier="trusted") != "success"


def test_zero_cap_disables() -> None:
    settings = RepoSettings(review=ReviewSettings(max_review_rounds=0))
    assert max_review_rounds(settings) == 0
    assert round_cap_findings_for_run(round_index=99, settings=settings, already_posted=False) == []
