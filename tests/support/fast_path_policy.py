"""Stand-in for the policy step a fast-path tier runs before it replaces the agent.

``_triage_gate`` evaluates policy on the pull request's pinned, complete file
listing before a ``skip`` or ``lite`` tier returns; doubt there turns the tier into a
full review. Tests about what a tier does afterwards (the lite driver, the packet,
the checks) serve neither a files listing nor a base commit, so they substitute that
step, exactly as they substitute ``load_triage_inputs`` and ``run_lite_review``. The
policy step itself is covered in ``tests/action/test_triage_tier_policy.py``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mergecraft.action import review_policy

if TYPE_CHECKING:
    import pytest


def assume_policy_evaluated(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Let every fast-path tier through the policy step; return the pull numbers it saw."""
    seen: list[int] = []

    async def _evaluated(_ctx: Any, pull_number: int, *, gate: str) -> bool:
        del gate
        seen.append(pull_number)
        return True

    monkeypatch.setattr(review_policy, "_policy_before_agentless_tier", _evaluated)
    return seen


__all__ = ["assume_policy_evaluated"]
