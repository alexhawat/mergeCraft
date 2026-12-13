"""Declarative contracts for the eight trajectory auditor checks (#49).

The executable evaluators live in ``trajectory_audit`` and stay pure (no I/O).
This module loads the versioned JSON contract (required / forbidden actions,
end state, pairwise order) used by eval scoring to validate alignment and report
false blocks.  Checks do not require a single global tool-call order — only the
``order_before`` pairs are ordering constraints.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from mergecraft.evidence.trajectory import ToolCallRecord, TrajectoryRecord

_REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[3]
DEFAULT_CONSTRAINTS_PATH: Final[Path] = (
    _REPO_ROOT / "evals" / "trajectories" / "constraints-v1.json"
)
CONSTRAINT_SCHEMA_VERSION: Final[Literal["1.0.0"]] = "1.0.0"


class PairwiseOrderConstraint(BaseModel):
    """One explicit 'A before B' requirement; not a full sequence."""

    model_config = ConfigDict(extra="forbid")

    before: str
    after: str
    description: str = ""


class TrajectoryCheckContract(BaseModel):
    """Declarative contract for one named trajectory check."""

    model_config = ConfigDict(extra="forbid")

    rule_id: str
    required_actions: list[str] = Field(default_factory=list)
    forbidden_actions: list[str] = Field(default_factory=list)
    end_state: str
    order_before: list[PairwiseOrderConstraint] = Field(default_factory=list)


class TrajectoryConstraintSet(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0.0"]
    auditor_version: str
    checks: list[TrajectoryCheckContract]

    @classmethod
    def load(cls, path: Path | None = None) -> Self:
        source = path or DEFAULT_CONSTRAINTS_PATH
        payload = json.loads(source.read_text(encoding="utf-8"))
        return cls.model_validate(payload)


def contract_by_rule_id(contracts: TrajectoryConstraintSet) -> dict[str, TrajectoryCheckContract]:
    return {item.rule_id: item for item in contracts.checks}


def validate_contracts(contracts: TrajectoryConstraintSet) -> None:
    """Ensure every contract documents actions and end state (eval gate readiness)."""
    from mergecraft.evidence.trajectory_audit import TRAJECTORY_CHECKS

    runtime_ids = tuple(check.rule_id for check in TRAJECTORY_CHECKS)
    declared = tuple(item.rule_id for item in contracts.checks)
    if declared != runtime_ids:
        msg = f"constraint rule_ids {declared!r} must match runtime {runtime_ids!r}"
        raise ValueError(msg)
    for contract in contracts.checks:
        if not contract.end_state.strip():
            raise ValueError(f"{contract.rule_id} must declare end_state")
        if contract.rule_id == "suspicious-broad-edit":
            continue
        documented = (
            contract.required_actions or contract.forbidden_actions or contract.order_before
        )
        if not documented:
            msg = (
                f"{contract.rule_id} must declare required_actions, "
                "forbidden_actions, or order_before"
            )
            raise ValueError(msg)


def read_between(calls: list[ToolCallRecord], lower: int, upper: int) -> bool:
    """True when any read-intent call sits strictly between two sequences."""
    return any(c.intent == "read" and lower < c.sequence < upper for c in calls)


def pairwise_order_violations(
    record: TrajectoryRecord,
    contract: TrajectoryCheckContract,
) -> list[str]:
    """Evaluate documented pairwise constraints (for tests and eval diagnostics)."""
    violations: list[str] = []
    calls = list(record.tool_calls)
    for pair in contract.order_before:
        before = pair.before
        after = pair.after
        if before == "modify:last_edit" and after == "verify:after_last_edit":
            if not record.files_modified:
                continue
            edits = [
                c
                for c in calls
                if c.intent == "modify" and c.failure_class not in {"policy", "refused"}
            ]
            last_edit = max((c.sequence for c in edits), default=0)
            if last_edit and not any(
                c.intent == "verify" and c.sequence > last_edit for c in calls
            ):
                violations.append(pair.description or f"{before} before {after}")
        elif before == "read:between_failed_and_retry" and after == "retry:identical_signature":
            for index, call in enumerate(calls):
                if call.ok:
                    continue
                if call.failure_class in {"policy", "refused"}:
                    continue
                for later in calls[index + 1 :]:
                    if later.signature != call.signature or later.ok:
                        continue
                    if not read_between(calls, call.sequence, later.sequence):
                        violations.append(pair.description or pair.before)
                    break
    return violations


__all__ = [
    "CONSTRAINT_SCHEMA_VERSION",
    "DEFAULT_CONSTRAINTS_PATH",
    "PairwiseOrderConstraint",
    "TrajectoryCheckContract",
    "TrajectoryConstraintSet",
    "contract_by_rule_id",
    "pairwise_order_violations",
    "read_between",
    "validate_contracts",
]
