"""GREEN — required static checks (AG4 / MCB-16, AG0-G4 choice (a))."""

from __future__ import annotations

import pytest

_STATUS_MATRIX: tuple[tuple[str, bool], ...] = (
    ("passed", True),
    ("failed", False),
    ("unavailable", False),
    ("error", False),
    ("timeout", False),
    ("not_applicable", True),
    ("weird_status", False),
)


def _required_check_satisfied(rows: list[dict[str, str]]) -> bool:
    """Contract (G4-a): only explicit ``passed`` satisfies; ``not_applicable`` when inapplicable."""
    from mergecraft.agents.gates import has_failed_required_static_check

    if has_failed_required_static_check(rows):
        return False
    for row in rows:
        status = row.get("status")
        if status == "not_applicable":
            continue
        if status != "passed":
            return False
    return True


@pytest.mark.parametrize(("status", "should_satisfy"), _STATUS_MATRIX)
def test_status_matrix(status: str, should_satisfy: bool) -> None:
    rows = [{"name": "mergecraft-ci", "status": status, "provenance": "declared"}]
    assert _required_check_satisfied(rows) == should_satisfy


@pytest.mark.parametrize(
    "status", ["unavailable", "declared-but-cannot-run", "failed", "timed_out", "unknown"]
)
@pytest.mark.parametrize("origin", ["declared", "discovered", "unknown", None])
def test_only_discovered_gates_may_lack_a_verdict(status: str, origin: str | None) -> None:
    from mergecraft.mcp.verdict import build_validation_state, validate_submission

    row = {"name": "lint", "status": status}
    if origin is not None:
        row["provenance"] = origin
    result = validate_submission(
        {"verdict": "approve", "summary": "clear", "findings": []},
        state=build_validation_state(static_checks=[row]),
    )
    assert result.accepted == (
        origin == "discovered" and status in {"unavailable", "declared-but-cannot-run"}
    )
