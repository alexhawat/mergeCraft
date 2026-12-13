"""Skip agent dispatch when this exact head SHA already has requested changes (#1490).

The skip reuses only a blocking verdict. A pass on the same head is reviewed again:
the authenticated review history proves who reviewed the head, but not that the
review still applies (the base can move without the head changing), so it cannot
grant approval. Carrying a pass over needs the re-approval proof instead
(:mod:`mergecraft.reapproval`: a trusted App's check and the review-policy stamp).
Reusing requested changes can only keep a merge blocked, never unblock one.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from mergecraft.action.review_policy import _is_completed_review
from mergecraft.classify.triage import TriageDecision
from mergecraft.utils.github import _default_server_url

if TYPE_CHECKING:
    from mergecraft.mcp.context import ToolContext

SAME_HEAD_RECOGNIZER = "sameHeadSha"
_HEAD_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")


def trusted_completed_review_on_head(
    reviews: list[dict[str, Any]], head_sha: str
) -> dict[str, Any] | None:
    """Find the newest completed review on ``head_sha`` in authenticated history."""
    if not _HEAD_SHA_RE.fullmatch(head_sha or ""):
        return None
    target = head_sha.casefold()
    for review in reversed(reviews):
        commit = review.get("commit_id")
        if not isinstance(commit, str) or commit.casefold() != target:
            continue
        if not _is_completed_review(review):
            continue
        return dict(review)
    return None


async def evaluate_same_head_skip(
    ctx: ToolContext, *, head_sha: str, pull_number: int
) -> TriageDecision | None:
    """Build a skip decision from one read of the authenticated review history."""
    from mergecraft.mcp.checkout import list_mergecraft_reviews

    reviews = await list_mergecraft_reviews(ctx, pull_number=pull_number)
    prior = trusted_completed_review_on_head(reviews, head_sha)
    if prior is None or str(prior.get("state")).upper() != "CHANGES_REQUESTED":
        return None
    review_id = prior.get("id")
    pointer = f"prior review on `{head_sha[:12]}`"
    relied_on: tuple[str, ...] = ()
    if type(review_id) is int and review_id > 0:
        url = (
            f"{_default_server_url()}/{ctx.repo.owner}/{ctx.repo.name}"
            f"/pull/{pull_number}#pullrequestreview-{review_id}"
        )
        pointer += f" ({url})"
        relied_on = (url,)
    reason = (
        "This head SHA already has a trusted mergeCraft review that requested changes; "
        f"reusing {pointer} instead of dispatching the agent again. Push a commit or "
        "dispatch a review to get a new one."
    )
    return TriageDecision(
        tier="skip", recognizer=SAME_HEAD_RECOGNIZER, reason=reason, relied_on_checks=relied_on
    )


SUPERSEDED_HEAD_RECOGNIZER = "supersededHead"


async def evaluate_superseded_head(
    ctx: ToolContext, *, head_sha: str, pull_number: int
) -> TriageDecision | None:
    """Build a skip decision when the pull request has moved past this run's head.

    A run is started for one head SHA. Checkout follows the pull request, so a
    run that is still going after a newer push would review and publish on the
    newer head, in the place of the run that was started for it. Such a run is
    superseded: it reviews nothing. The lookup failing, or either SHA not being
    a full commit id, leaves the normal path open.
    """
    if not _HEAD_SHA_RE.fullmatch(head_sha or ""):
        return None
    try:
        pull = await ctx.scm.get_pull(ctx.repo.owner, ctx.repo.name, pull_number)
    except Exception:
        return None
    head = pull.get("head") if isinstance(pull, dict) else None
    live_sha = head.get("sha") if isinstance(head, dict) else None
    if not isinstance(live_sha, str) or not _HEAD_SHA_RE.fullmatch(live_sha):
        return None
    if live_sha.casefold() == head_sha.casefold():
        return None
    return superseded_head_decision(head_sha=head_sha, live_sha=live_sha)


def superseded_head_decision(*, head_sha: str, live_sha: str) -> TriageDecision:
    """The skip decision for a run whose pull request is now at ``live_sha``."""
    reason = (
        f"This run was started for head `{head_sha[:12]}`, and the pull request is now at "
        f"`{live_sha[:12]}`. The run for the newer head reviews it; this one reviews nothing."
    )
    return TriageDecision(tier="skip", recognizer=SUPERSEDED_HEAD_RECOGNIZER, reason=reason)


__all__ = [
    "SAME_HEAD_RECOGNIZER",
    "SUPERSEDED_HEAD_RECOGNIZER",
    "evaluate_same_head_skip",
    "evaluate_superseded_head",
    "superseded_head_decision",
    "trusted_completed_review_on_head",
]
