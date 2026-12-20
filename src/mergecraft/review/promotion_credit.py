"""Promotion credit: count files a promotion's own pull requests already had reviewed.

A promotion pull request (an integration branch into its release branch) carries many
pull requests at once. Each one was reviewed on its way into the integration branch, but
the changed-line coverage gate asks one reviewer to read the whole sum again, which no
single run finishes. This module proves, merge by merge, which changed files hold only
content a trusted review already passed.

The proof walks the first-parent history of the promotion head. A step is *vouched* when

* it is a two-parent merge whose tree is exactly the tree ``git merge-tree`` builds from
  its parents, so the merge commit itself added nothing (no conflict resolution, no edit);
* and its second parent either is already in the target branch, or carries a passing
  ``mergecraft-approval`` check from a GitHub App the operator named, stamped for this
  integration branch.

Every path a step that is not vouched touches is *withheld*: the reviewer still has to
read it. If a later vouched step deletes or renames a withheld path, its unreviewed
content may have moved somewhere this walk cannot follow, so nothing is credited.

Everything fails toward the normal gate: a failed read, a shallow clone, or more steps
than the cap yields no credit, with the reason logged. Credit never issues a verdict,
hides a finding or replaces the review; it only answers "does this hunk still need to be
read?" in :mod:`mergecraft.evidence.coverage`.

Exports:
    PromotionCredit: Which pull requests vouch, and which paths they cannot vouch for.
    evaluate_promotion_credit: Read the evidence and decide. Total.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from loguru import logger

from mergecraft.classify.triage import trusted_check_apps
from mergecraft.mcp.git import _is_shallow_repository, _run_git, _run_merge_base
from mergecraft.reapproval import ReapprovalUnavailableError, _prior_pass
from mergecraft.utils.blocking import run_blocking

if TYPE_CHECKING:
    from mergecraft.config.settings import PromotionCreditSettings
    from mergecraft.scm.protocol import ScmProvider

_SHA: Final[re.Pattern[str]] = re.compile(r"[0-9a-f]{40}")
# One check-run listing per step, so the walk is bounded.
_MAX_STEPS: Final[int] = 200


class PromotionCreditUnavailableError(Exception):
    """The promotion's history could not be proven, so nothing is credited."""


@dataclass(frozen=True, slots=True)
class PromotionCredit:
    """What the reviews of a promotion's own pull requests vouch for.

    Attributes:
        pulls: The pull requests whose trusted pass vouches for their merge.
        credited_paths: Paths only vouched steps changed. Credit is this list and
            nothing else, so a path spelled another way in the diff (git quotes
            unusual names) is read rather than credited by mistake.
        withheld_paths: Changed paths no trusted pass vouches for; they must be read.
    """

    pulls: tuple[int, ...]
    credited_paths: frozenset[str]
    withheld_paths: frozenset[str]

    def covers(self, path: str) -> bool:
        """Whether every change to ``path`` came from a vouched merge."""
        return path in self.credited_paths and path not in self.withheld_paths


@dataclass(frozen=True, slots=True)
class _Step:
    """One first-parent commit of the promotion."""

    sha: str
    parents: tuple[str, ...]


def _steps(cwd: str, base: str, head: str) -> list[_Step]:
    """Return the first-parent commits of ``head`` that ``base`` lacks, oldest first."""
    listing = _run_git(
        ["rev-list", "--first-parent", "--reverse", "--parents", f"{base}..{head}", "--"], cwd=cwd
    )
    steps: list[_Step] = []
    for line in listing.splitlines():
        shas = line.split()
        if not shas or any(_SHA.fullmatch(sha) is None for sha in shas):
            raise PromotionCreditUnavailableError("the history listing had an unexpected shape")
        steps.append(_Step(sha=shas[0], parents=tuple(shas[1:])))
    return steps


def _changed_paths(cwd: str, step: _Step, *, deleted_only: bool = False) -> set[str]:
    """Return the paths ``step`` changed against its first parent.

    Renames are listed as a deletion plus an addition, so both names are returned.
    """
    if not step.parents:
        raise PromotionCreditUnavailableError("the history reaches a root commit")
    only = ["--diff-filter=D"] if deleted_only else []
    listing = _run_git(
        ["diff", "--name-only", "--no-renames", "-z", *only, step.parents[0], step.sha, "--"],
        cwd=cwd,
    )
    return {path for path in listing.split("\0") if path}


def _merge_adds_nothing(cwd: str, step: _Step) -> bool:
    """Whether the merge's tree is exactly what git builds from its two parents."""
    try:
        built = _run_git(["merge-tree", "--write-tree", *step.parents], cwd=cwd).strip()
        actual = _run_git(["rev-parse", "--verify", f"{step.sha}^{{tree}}"], cwd=cwd).strip()
    except RuntimeError as err:
        # A conflict exits non-zero: the merge commit holds someone's resolution.
        logger.debug("promotion credit: {} does not reproduce — {}", step.sha[:12], err)
        return False
    return _SHA.fullmatch(built) is not None and built == actual


def _in_base(cwd: str, sha: str, base: str) -> bool:
    _, found = _run_merge_base(["merge-base", "--is-ancestor", sha, base], cwd=cwd)
    return found


async def _approved_pull(
    scm: ScmProvider, owner: str, repo: str, sha: str, *, trusted: frozenset[str], branch: str
) -> int | None:
    """Return the pull request whose trusted pass on ``sha`` was for ``branch``, if any."""
    try:
        prior = await _prior_pass(scm, owner, repo, sha, trusted=trusted, all_runs=True)
    except ReapprovalUnavailableError as err:
        logger.info("promotion credit: {} is not vouched for — {}", sha[:12], err)
        return None
    if prior.stamp is None or prior.stamp.base_ref != branch:
        logger.info("promotion credit: the pass on {} is not stamped for {}", sha[:12], branch)
        return None
    return prior.stamp.pull_number


async def _evaluate(
    scm: ScmProvider,
    owner: str,
    repo: str,
    *,
    cwd: str,
    base: str,
    head: str,
    branch: str,
    trusted: frozenset[str],
) -> PromotionCredit:
    if await run_blocking(_is_shallow_repository, cwd):
        raise PromotionCreditUnavailableError("the clone is shallow")
    steps = await run_blocking(_steps, cwd, base, head)
    if not steps:
        raise PromotionCreditUnavailableError("the promotion has no commit of its own")
    if len(steps) > _MAX_STEPS:
        msg = f"the promotion has {len(steps)} merges, over the cap of {_MAX_STEPS}"
        raise PromotionCreditUnavailableError(msg)
    pulls: list[int] = []
    vouched_paths: set[str] = set()
    withheld: set[str] = set()
    for step in steps:
        vouched = False
        if len(step.parents) == 2 and await run_blocking(_merge_adds_nothing, cwd, step):
            if await run_blocking(_in_base, cwd, step.parents[1], base):
                vouched = True
            else:
                pull = await _approved_pull(
                    scm, owner, repo, step.parents[1], trusted=trusted, branch=branch
                )
                if pull is not None:
                    pulls.append(pull)
                    vouched = True
        changed = await run_blocking(_changed_paths, cwd, step)
        if not vouched:
            withheld |= changed
            continue
        vouched_paths |= changed
        if withheld:
            gone = withheld & await run_blocking(_changed_paths, cwd, step, deleted_only=True)
            if gone:
                msg = f"{min(gone)} changed without a review and was then moved or deleted"
                raise PromotionCreditUnavailableError(msg)
    if not pulls:
        raise PromotionCreditUnavailableError("no merged pull request carries a trusted pass")
    return PromotionCredit(
        pulls=tuple(dict.fromkeys(pulls)),
        credited_paths=frozenset(vouched_paths - withheld),
        withheld_paths=frozenset(withheld),
    )


async def evaluate_promotion_credit(
    scm: ScmProvider,
    owner: str,
    repo: str,
    *,
    cwd: str,
    base: str,
    head: str,
    head_ref: str,
    same_repo: bool,
    operator_owned: bool,
    config: PromotionCreditSettings,
) -> PromotionCredit | None:
    """Return the credit the promotion's own pull requests earn, or ``None``.

    Args:
        scm: Provider used to read the approval check runs.
        owner: Repository owner.
        repo: Repository name.
        cwd: The checkout, with full history and the base branch fetched.
        base: The target branch's revision (``origin/<base>``).
        head: The promotion head's full SHA.
        head_ref: The promotion's head branch; it must be a configured one.
        same_repo: Whether the head branch lives in the base repository. A fork can
            name its branch anything, so it never earns credit.
        operator_owned: Whether ``config`` was read from the base side.
        config: ``review.promotionCredit``.

    Total: every failure is ``None`` with its reason logged, never an exception.
    """
    if not (config.enabled and operator_owned and same_repo and head_ref in config.head_branches):
        return None
    try:
        trusted = trusted_check_apps(config.trusted_check_apps)
        if not trusted:
            msg = "review.promotionCredit.trustedCheckApps names no trusted App"
            raise PromotionCreditUnavailableError(msg)
        credit = await _evaluate(
            scm, owner, repo, cwd=cwd, base=base, head=head, branch=head_ref, trusted=trusted
        )
    except Exception as err:  # any failure means every hunk must be read, as without credit
        logger.info("» promotion credit: none — {}: {}", type(err).__name__, err)
        return None
    logger.info(
        "» promotion credit: {} reviewed pull request(s) vouch; {} changed path(s) withheld",
        len(credit.pulls),
        len(credit.withheld_paths),
    )
    return credit


def credit_note(credit: PromotionCredit) -> dict[str, Any]:
    """The ``checkout_pr`` result entry that tells the reviewer where to spend the review."""
    return {
        "reviewedPulls": list(credit.pulls),
        "mustReadPaths": sorted(credit.withheld_paths),
        "note": (
            "This is a promotion. The changed files that came only from pull requests with a "
            "passed mergeCraft review do not have to be read again. Read every mustReadPaths "
            "file, and any other file the coverage gate still names: the gate decides, and it "
            "can ask for a file this list leaves out. Then spend the "
            "review on what those separate reviews could not see: changes from different pull "
            "requests that touch the same behaviour or contradict each other. Open the files "
            "you need for that, and submit a verdict on the whole promotion."
        ),
    }


__all__ = ["PromotionCredit", "credit_note", "evaluate_promotion_credit"]
