"""Stand-in for the policy step a fast path runs before it replaces the agent.

``_triage_gate`` evaluates policy on the pull request's pinned, complete file
listing before a ``skip`` or ``lite`` tier returns, and before a re-approval reuses
a prior pass; the draft ``lite`` run does the same before its capped call. Doubt
there turns the tier into a full review, declines the re-approval, or stops the
draft. Tests about what a fast path does afterwards (the lite driver, the packet,
the checks) serve neither a files listing nor a base commit, so they substitute
that step, exactly as they substitute ``load_triage_inputs`` and
``run_lite_review``. The substitute records an evaluation without rows, as the
real step does for a repository without a policy file. The policy step itself is
covered in ``tests/action/test_triage_tier_policy.py``,
``tests/action/test_reapproval_policy.py`` and
``tests/action/test_draft_lite_policy.py``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mergecraft.action import review_policy
from mergecraft.policy.review import _NO_REVIEW_DIFF, PolicyEvaluation

if TYPE_CHECKING:
    import pytest


def assume_policy_evaluated(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Let every fast path through the policy step; return the pull numbers it saw."""
    seen: list[int] = []

    async def _evaluated(ctx: Any, pull_number: int, *, gate: str) -> bool:
        del gate
        seen.append(pull_number)
        ctx.tool_state.policy_evaluation = PolicyEvaluation(diff_path=_NO_REVIEW_DIFF)
        return True

    monkeypatch.setattr(review_policy, "_policy_before_agentless_tier", _evaluated)
    return seen


__all__ = ["assume_policy_evaluated"]
