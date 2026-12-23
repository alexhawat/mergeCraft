"""Orchestrate stub or live detection replays."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from mergecraft.evals.live_detection.cost import CostEstimate, default_cost_estimate
from mergecraft.evals.live_detection.replay import (
    assert_leakage_guard,
    cleanup_workspace,
    prepare_replay_workspace,
)
from mergecraft.evals.live_detection.scoring import (
    DetectionScoringReport,
    RepeatRunMetrics,
    aggregate_repeats,
    score_detection_cases,
)
from mergecraft.evals.live_detection.split import split_cases
from mergecraft.evals.live_detection.storage import list_detection_cases
from mergecraft.evals.live_detection.stub_reviewer import load_stub_findings
from mergecraft.evals.live_detection.tracing import maybe_configure_logfire

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from mergecraft.evals.live_detection.schema import DetectionCaseRecord


@dataclass(frozen=True)
class RunConfig:
    cases_dir: Path
    stub_dir: Path
    source_repo: Path
    repeats: int = 3
    line_slack: int = 3
    holdout_seed: int = 1379
    include_holdout: bool = False
    model_pin: str = "stub/no-model"
    config_pin: str = "default/offline-stub"
    live: bool = False


class LiveRunRefused(RuntimeError):
    """Raised when a live run is requested without approval."""


def filter_cases_for_run(
    cases: Sequence[DetectionCaseRecord],
    *,
    seed: int,
    include_holdout: bool,
) -> list[DetectionCaseRecord]:
    if include_holdout:
        return list(cases)
    split = split_cases(cases, seed=seed)
    holdout = set(split.holdout_ids)
    return [case for case in cases if case.case_id not in holdout]


def estimate_cost(cases: Sequence[DetectionCaseRecord], *, repeats: int) -> CostEstimate:
    return default_cost_estimate(cases=len(cases), repeats=repeats)


def require_live_approval(*, live: bool, assume_yes: bool) -> None:
    if live and not assume_yes:
        msg = "live detection requires --yes after reviewing the printed cost estimate"
        raise LiveRunRefused(msg)


def run_stub_repeat(
    cases: Sequence[DetectionCaseRecord],
    config: RunConfig,
    *,
    repeat_index: int,
) -> RepeatRunMetrics:
    findings_by_case: dict[str, list[dict[str, Any]]] = {}
    for case in cases:
        workspace = prepare_replay_workspace(
            source_repo=config.source_repo,
            merge_sha=case.merge_sha,
            forbidden_sha=case.fix_or_revert_sha,
        )
        try:
            repo = workspace / "repo"
            if case.fix_or_revert_sha:
                assert_leakage_guard(repo, forbidden_sha=case.fix_or_revert_sha)
        finally:
            cleanup_workspace(workspace)
        findings_by_case[case.case_id] = load_stub_findings(
            config.stub_dir,
            case.case_id,
            repeat_index=repeat_index,
        )
    suite = score_detection_cases(
        cases,
        findings_by_case,
        line_slack=config.line_slack,
        mode="live" if config.live else "stub",
        pipeline_test_only=not config.live,
    )
    return RepeatRunMetrics(repeat_index=repeat_index, suite=suite)


def run_detection_eval(
    config: RunConfig,
    *,
    assume_yes: bool = False,
) -> DetectionScoringReport:
    maybe_configure_logfire()
    all_cases = list_detection_cases(config.cases_dir)
    cases = filter_cases_for_run(
        all_cases,
        seed=config.holdout_seed,
        include_holdout=config.include_holdout,
    )
    if config.live:
        require_live_approval(live=True, assume_yes=assume_yes)
        msg = "live mergecraft review integration is not enabled in this build"
        raise LiveRunRefused(msg)
    per_repeat: list[RepeatRunMetrics] = []
    for repeat in range(1, config.repeats + 1):
        per_repeat.append(run_stub_repeat(cases, config, repeat_index=repeat))
    return aggregate_repeats(
        per_repeat,
        line_slack=config.line_slack,
        mode="stub",
        model_pin=config.model_pin,
        config_pin=config.config_pin,
    )


__all__ = [
    "LiveRunRefused",
    "RunConfig",
    "estimate_cost",
    "filter_cases_for_run",
    "require_live_approval",
    "run_detection_eval",
]
