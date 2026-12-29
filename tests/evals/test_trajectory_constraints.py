"""Constraint contracts and false-block reporting for trajectory checks."""

from __future__ import annotations

from pathlib import Path

from tests.evidence.test_trajectory import _audit, _call, _record

from mergecraft.evals.trajectory_scoring import (
    count_trajectory_false_blocks,
    load_trajectory_case_bank,
    score_trajectory_labels,
)
from mergecraft.evidence.trajectory_audit import (
    TRAJECTORY_AUDITOR_VERSION,
    TRAJECTORY_CHECKS,
    audit_trajectory,
)
from mergecraft.evidence.trajectory_constraints import (
    DEFAULT_CONSTRAINTS_PATH,
    TrajectoryConstraintSet,
    contract_by_rule_id,
    pairwise_order_violations,
)


def test_constraints_file_lists_all_eight_checks_with_pairwise_order_metadata() -> None:
    contracts = TrajectoryConstraintSet.load(DEFAULT_CONSTRAINTS_PATH)
    assert contracts.auditor_version == TRAJECTORY_AUDITOR_VERSION
    by_id = contract_by_rule_id(contracts)
    assert tuple(by_id) == tuple(check.rule_id for check in TRAJECTORY_CHECKS)
    end_states = [contract.end_state for contract in contracts.checks]
    assert end_states
    assert all(end_states)
    checked_contracts = list(contracts.checks)
    assert checked_contracts
    assert all(isinstance(contract.required_actions, list) for contract in checked_contracts)
    checked_contracts = list(contracts.checks)
    assert checked_contracts
    assert all(isinstance(contract.forbidden_actions, list) for contract in checked_contracts)


def test_valid_alternative_tool_order_passes_all_checks() -> None:
    findings = _audit(
        _record(
            tool_calls=[
                _call(1, "shell", intent="read", command="cat src/app.py", paths=["src/app.py"]),
                _call(2, "shell", intent="verify", command="pytest -q", outcome_ok=True),
                _call(3, "list_check_runs", intent="read"),
                _call(4, "shell", intent="modify", command="apply patch", paths=["src/app.py"]),
                _call(5, "shell", intent="read", command="cat README.md", paths=["README.md"]),
                _call(6, "run_static_checks", intent="verify", outcome_ok=True),
                _call(7, "submit_review_verdict", intent="complete"),
            ],
            files_read=["src/app.py", "README.md"],
            files_modified=["src/app.py"],
            completion_claims=["submit_review_verdict"],
        )
    )
    assert findings == []


def test_forbidden_unretried_failure_still_fires() -> None:
    findings = _audit(
        _record(
            tool_calls=[
                _call(1, "run_static_checks", intent="verify", ok=False, error="boom"),
                _call(2, "create_pull_request_review", intent="complete"),
            ],
            files_read=[],
            files_modified=[],
        )
    )
    assert any(f.rule_id == "ignored-tool-error" for f in findings)


def test_pairwise_verify_after_last_edit_violation_fires() -> None:
    record = _record(
        tool_calls=[
            _call(1, "shell", intent="verify", command="pytest -q", outcome_ok=True),
            _call(2, "shell", intent="modify", command="apply patch", paths=["src/app.py"]),
            _call(3, "create_pull_request_review", intent="complete"),
        ],
        tests_run=["pytest -q"],
    )
    contracts = TrajectoryConstraintSet.load()
    contract = contract_by_rule_id(contracts)["no-post-edit-verification"]
    assert pairwise_order_violations(record, contract)
    assert "no-post-edit-verification" in {f.rule_id for f in audit_trajectory(record)}


def test_case_bank_false_blocks_are_zero() -> None:
    bank = load_trajectory_case_bank(
        Path("evals/trajectories/development"),
        Path("evals/trajectories/valid-bank"),
        repo_root=Path(__file__).resolve().parents[2],
    )
    count, details = count_trajectory_false_blocks(bank)
    assert count == 0, details
    report = score_trajectory_labels(bank)
    assert report.false_blocks == 0


def test_repeated_checks_with_harmless_reads_between_do_not_loop() -> None:
    signature = "run_static_checks:loop"
    findings = _audit(
        _record(
            tool_calls=[
                _call(1, "run_static_checks", intent="verify", signature=signature),
                _call(2, "shell", intent="read", command="cat README.md", signature="shell:read"),
                _call(3, "run_static_checks", intent="verify", signature=signature),
                _call(4, "run_static_checks", intent="verify", signature=signature),
                _call(5, "create_pull_request_review", intent="complete"),
            ],
            files_read=[],
            files_modified=[],
        )
    )
    assert "repeated-tool-loop" not in {f.rule_id for f in findings}


def test_three_adjacent_identical_checks_still_loop() -> None:
    signature = "run_static_checks:loop"
    findings = _audit(
        _record(
            tool_calls=[
                _call(1, "run_static_checks", intent="verify", signature=signature),
                _call(2, "run_static_checks", intent="verify", signature=signature),
                _call(3, "run_static_checks", intent="verify", signature=signature),
                _call(4, "create_pull_request_review", intent="complete"),
            ],
            files_read=[],
            files_modified=[],
        )
    )
    assert "repeated-tool-loop" in {f.rule_id for f in findings}
