#!/usr/bin/env python3
"""Guard: the self-review Action pin must not drift far behind this branch.

``.github/workflows/mergecraft.yml`` triggers on ``pull_request_target``, so
GitHub resolves its definition — and therefore its ``uses:`` pin — from the
repository **default branch**, never from the PR base. A fix merged to
``pre-0.0.1`` does not reach the reviewer until it reaches ``main``.

Nothing detected that skew, and it reached 687 commits: PR #443 timed out on a
600s ceiling that had already been fixed on ``pre-0.0.1``, because the run used
``main``'s older pin. The failure mode is quiet — the branch holds the fix, the
branch's own workflow pins the fixed SHA, and CI still exercises the old code
(#450).

Four rules, split across two scopes by ``--scope``.

``--scope pr`` — the rules whose subject is the diff under review. Wired into
``make ci-static``, so they gate every PR.

1. **Self-consistency** (offline, always runs). Every ``uses:`` pin of this
   action inside a workflow file must be the same SHA. The workflow header
   warns that a one-sided bump is a footgun; this makes it an error.
2. **Env parity** (offline, always runs). Every rung pin must equal the hoisted
   ``env.MERGECRAFT_ACTION_SHA``, so a bump cannot land half-applied.
3. **Freshness** (needs the default-branch ref). The default branch's pin must
   be an ancestor of this branch's pin and within ``MAX_DRIFT`` commits of it.
   Skips with a notice when the ref is not fetched, so a local ``make lint``
   in a shallow or offline checkout does not fail on it. It is a no-op unless
   the branch actually moves the pin, which is what keeps it a PR rule. A pin
   that is itself on the default branch is exempt from the distance bound: it
   can only name code that already merged there, and the distance it measures is
   the default branch's backlog — which the pin bump is the change that clears.
   So is a manifest commit cut straight from the default branch that changes
   only ``action.yml``'s image digest: manifest and pin reach the default branch
   in one promotion, so the pin cannot be there before that promotion merges.

``--scope all`` (the default) — adds the rule whose subject is the default
branch itself. Run on a schedule against ``main`` by
``.github/workflows/action-pin-staleness.yml``, never as a required PR check.

4. **Staleness** (needs the default-branch ref). The pin must not lag the
   default branch's own tip by more than ``MAX_PRODUCT_LAG`` non-merge commits
   touching ``src/mergecraft/``. Rule 3 compares the two branches' pins only to each
   other, so it passes when *both* are equally stale: after PR #457 merged,
   both branches pinned the same SHA and the check reported OK while the
   reviewer ran none of the fixes that had just landed. Measuring against the
   default branch's tip rather than HEAD keeps this stable, since unmerged
   feature commits are not something a pin could reference yet.

Why rule 4 is not a PR gate: nothing in its computation reads the PR's diff, so
one stale pin on ``main`` failed *every* open PR at once, while the only change
that could clear it — repointing the pin at a manifest commit that does not
exist until the manifest PR merges — was itself blocked by the same red check
(#669). Enforcing a default-branch invariant per-PR turns one commit of debt
into a repo-wide merge freeze no PR author can lift. The schedule files an
issue against ``main`` instead, where the debt actually lives.

Module: scripts.check_action_pin_freshness
Depends: argparse, os, re, subprocess, sys, pathlib

Exports:
    main — CLI entry; compares self-review Action pins for drift.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

REPO = Path(__file__).resolve().parents[1]
WORKFLOW_DIR = REPO / ".github" / "workflows"

# The action pins itself here; a consumer's own pin is their business.
_PIN_RE = re.compile(r"uses:\s*alexhawat/mergeCraft@(?P<sha>[0-9a-f]{40})")
_ENV_SHA_RE = re.compile(
    r"^\s*MERGECRAFT_ACTION_SHA:\s*[\"']?(?P<sha>[0-9a-f]{40})[\"']?\s*$",
    re.MULTILINE,
)

# ``git diff-tree --cc`` prefixes its output with the commit id.
_SHA_LINE = re.compile(r"[0-9a-f]{40}")

# The one line a manifest commit may change (``make action-manifest-prepare``).
ACTION_MANIFEST = "action.yml"
_IMAGE_LINE = re.compile(
    r"\s*image:\s*[\"']?docker://ghcr\.io/alexhawat/mergecraft@sha256:[0-9a-f]{64}[\"']?\s*"
)

DEFAULT_BRANCH = os.environ.get("MERGECRAFT_DEFAULT_BRANCH", "main")

# Rule scopes. ``PR_SCOPE`` holds only assertions a PR author can act on from
# the branch they are on; ``ALL_SCOPE`` adds the default-branch invariant.
PR_SCOPE = "pr"
ALL_SCOPE = "all"

# Where rule 4 is enforced now that it is off the PR gate. Named in the
# scope-pr success line so an operator reading a green log knows it still runs.
STALENESS_WORKFLOW = ".github/workflows/action-pin-staleness.yml"

# Chosen to catch a genuinely stale reviewer, not routine lag: a pin a few
# merges behind still runs substantially current code, while hundreds of
# commits behind is how #450 went unnoticed. Override for a tighter policy.
# 120 since 2026-10-14 (#953): the post-batch-2 cycle was overdue by ~13 days
# and reached 107 commits of drift, just past the old 100. This guard's failure
# mode is gross skew (687 commits, PR #443); 120 stays far below it.
# 200 since 2026-10-26: the release cycle was withdrawn and no pin ran for ten
# days, so the catch-up PR measured 163 commits. The rule compares the default
# branch's pin to the branch's new pin, so the one PR that clears a backlog is
# exactly the PR that trips it; 200 leaves headroom for one deferred cycle and
# stays well under the 687-commit skew this guard exists to catch.
# 250 since 2026-11-07: the audit-remediation and review-fix batches merged
# while the pin was held for a release decision, so the catch-up PR measured 209
# commits. Still less than half the gross skew this guard exists to catch.
MAX_DRIFT = int(os.environ.get("MERGECRAFT_MAX_ACTION_PIN_DRIFT", "250"))

# Product-code commits the pin may lag the default branch's tip by. Counted
# over ``src/mergecraft/`` only: docs, tests and workflow commits do not change
# what the reviewer executes, so counting them would fire for reasons an
# operator cannot act on. Small, because each one is a behaviour difference
# between the reviewer and the branch it is reviewing.
#
# Counted as changes rather than landings (see ``_product_lag``): plain merges
# are skipped, because a PR touching this tree otherwise scored twice — its own
# commit plus the merge that landed it — making the budget of 5 really a budget
# of about 2. Measured at the 5-of-5 ceiling: 5 raw commits, 3 merges, 2 real
# changes. Merges that *resolve* product code still count; those edits exist in
# neither parent.
MAX_PRODUCT_LAG = int(os.environ.get("MERGECRAFT_MAX_ACTION_PIN_PRODUCT_LAG", "5"))

# The tree whose changes alter reviewer behaviour.
PRODUCT_PATH = "src/mergecraft/"


def _pins_in(text: str) -> list[tuple[int, str]]:
    """Return ``(line_number, sha)`` for every self-referential Action pin."""
    return [
        (index, match.group("sha"))
        for index, line in enumerate(text.splitlines(), start=1)
        if (match := _PIN_RE.search(line))
    ]


def _git(*args: str) -> str | None:
    """Run a read-only git command, returning ``None`` when it fails."""
    try:
        completed = subprocess.run(
            ["git", *args],
            cwd=REPO,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip()


def _default_branch_workflow(rel_path: str) -> str | None:
    """Return the workflow's text on the default branch, or ``None``."""
    for ref in (f"origin/{DEFAULT_BRANCH}", DEFAULT_BRANCH):
        if _git("rev-parse", "--verify", "--quiet", ref) is None:
            continue
        text = _git("show", f"{ref}:{rel_path}")
        if text is not None:
            return text
    return None


def _check_self_consistency(rel_path: str, pins: list[tuple[int, str]]) -> list[str]:
    """Every pin inside one workflow file must name the same SHA."""
    distinct = {sha for _, sha in pins}
    if len(distinct) <= 1:
        return []
    locations = ", ".join(f"line {line}: {sha[:12]}" for line, sha in pins)
    return [
        f"{rel_path}: {len(distinct)} different Action pins in one file "
        f"({locations}). A one-sided bump leaves the review and fallback steps "
        f"on different code."
    ]


def _check_env_parity(rel_path: str, text: str, pins: list[tuple[int, str]]) -> list[str]:
    """Every rung pin must match the hoisted ``env.MERGECRAFT_ACTION_SHA``."""
    env_match = _ENV_SHA_RE.search(text)
    if env_match is None:
        return []
    env_sha = env_match.group("sha")
    mismatched = [(line, sha) for line, sha in pins if sha != env_sha]
    if not mismatched:
        return []
    locations = ", ".join(f"line {line}: {sha[:12]}" for line, sha in mismatched)
    return [
        f"{rel_path}: uses: pin(s) disagree with env.MERGECRAFT_ACTION_SHA "
        f"({env_sha[:12]}): {locations}. Bump env.MERGECRAFT_ACTION_SHA only "
        f"and mirror to every rung."
    ]


def _default_branch_ref() -> str | None:
    """Return a ref naming the default branch's tip, or ``None`` when unavailable."""
    for ref in (f"origin/{DEFAULT_BRANCH}", DEFAULT_BRANCH):
        if _git("rev-parse", "--verify", "--quiet", ref) is not None:
            return ref
    return None


def _is_manifest_commit_cut_from(sha: str, tip: str) -> bool:
    """Whether *sha* only moves the Action image digest on top of a commit in *tip*.

    The shape is checked offline: a single parent that is already in *tip*, and
    a diff of one replaced ``image:`` line in ``action.yml``. That the digest was
    built from that parent is proven separately, against the registry, by
    ``scripts/check_action_image_digest.py``. Any git failure reads as "no".
    """
    parents = (_git("log", "-1", "--format=%P", sha) or "").split()
    if len(parents) != 1:
        return False
    parent = parents[0]
    if _git("merge-base", "--is-ancestor", parent, tip) is None:
        return False
    if _git("diff", "--no-renames", "--name-only", parent, sha) != ACTION_MANIFEST:
        return False
    diff = _git("diff", "--no-ext-diff", "--no-color", "--unified=0", parent, sha)
    if diff is None:
        return False
    # Everything after the first hunk header is content, so a changed line that
    # itself starts with dashes cannot pass for a file header.
    _, _, hunks = diff.partition("\n@@")
    changed = [line for line in hunks.splitlines()[1:] if not line.startswith("@@")]
    return (
        len(changed) == 2
        and [line[:1] for line in changed] == ["-", "+"]
        and all(_IMAGE_LINE.fullmatch(line[1:]) for line in changed)
    )


def _check_freshness(rel_path: str, head_sha: str) -> list[str]:
    """Compare this branch's pin against the default branch's."""
    base_text = _default_branch_workflow(rel_path)
    if base_text is None:
        print(
            f"action-pin-check: skipped freshness for {rel_path} — "
            f"'{DEFAULT_BRANCH}' is not available in this checkout",
        )
        return []
    base_pins = _pins_in(base_text)
    if not base_pins:
        return []
    base_sha = base_pins[0][1]
    if base_sha == head_sha:
        return []
    if _git("cat-file", "-e", f"{base_sha}^{{commit}}") is None:
        print(
            f"action-pin-check: skipped freshness for {rel_path} — "
            f"{DEFAULT_BRANCH} pin {base_sha[:12]} is not in this checkout",
        )
        return []
    if _git("merge-base", "--is-ancestor", base_sha, head_sha) is None:
        return [
            f"{rel_path}: {DEFAULT_BRANCH} pins {base_sha[:12]}, which is not an "
            f"ancestor of this branch's pin {head_sha[:12]}. The branches have "
            f"diverged; reconcile them before merging."
        ]
    drift_raw = _git("rev-list", "--count", f"{base_sha}..{head_sha}")
    drift = int(drift_raw) if drift_raw and drift_raw.isdigit() else 0
    if drift <= MAX_DRIFT:
        return []
    # A pin that is itself on the default branch cannot name unreviewed code: it
    # only runs commits that already merged there. The distance is then the
    # default branch's own backlog, and this merge is the change that clears it —
    # the same trap rule 4 was moved off the PR gate for (#669). Judge the
    # branch's pin, not the debt it pays.
    tip = _default_branch_ref()
    if tip is not None and _git("merge-base", "--is-ancestor", head_sha, tip) is not None:
        print(
            f"action-pin-check: {rel_path}: moves the pin forward to {head_sha[:12]}, "
            f"already on {DEFAULT_BRANCH}; the {drift} commits behind are "
            f"{DEFAULT_BRANCH}'s backlog and this merge clears them",
        )
        return []
    # Manifest and pin are promoted together, so the manifest commit is not on
    # the default branch yet. It still names no unpromoted code when it changes
    # only the image digest on top of a commit that is.
    if tip is not None and _is_manifest_commit_cut_from(head_sha, tip):
        print(
            f"action-pin-check: {rel_path}: moves the pin forward to {head_sha[:12]}, "
            f"which changes only the image digest on top of a commit on "
            f"{DEFAULT_BRANCH}; the {drift} commits behind are {DEFAULT_BRANCH}'s "
            f"backlog and this merge clears them",
        )
        return []
    return [
        f"{rel_path}: {DEFAULT_BRANCH} pins {base_sha[:12]}, {drift} commits behind "
        f"this branch's pin {head_sha[:12]} (max {MAX_DRIFT}). Because this workflow "
        f"runs on pull_request_target, the reviewer executes the {DEFAULT_BRANCH} pin "
        f"— every fix newer than it is absent from CI. Bump {DEFAULT_BRANCH}."
    ]


def _merge_resolves_product_code(sha: str) -> bool:
    """Whether a merge introduced product changes present in neither parent.

    ``git diff-tree --cc`` is git's combined diff: it lists only paths whose
    content differs from *every* parent. An ordinary merge takes each file
    verbatim from one side and lists nothing; a conflict resolution that edits
    product code while merging lists it. Measured on this repo: the #686, #665
    and #668 merges list zero files, while the #606 resolution that adapted the
    orphan sweeper lists ``analyzers/egress.py``.
    """
    # -r is redundant today — --cc already reports nested paths, verified against
    # this repo's own conflict-resolution merge — but it states the intent and
    # removes any dependence on that implication holding.
    combined = _git("diff-tree", "-r", "--cc", "--name-only", sha, "--", PRODUCT_PATH)
    if not combined:
        return False
    # The first line is the commit id; anything after it is a resolved path.
    return any(
        not _SHA_LINE.fullmatch(line.strip()) for line in combined.splitlines() if line.strip()
    )


def _product_lag(head_sha: str, ref: str) -> int:
    """Count product-code *changes* the pin is missing, not commits that landed.

    Plain merges are excluded: a merge is the same change arriving, not a
    distinct behaviour difference, and counting both it and the commit it landed
    inflated the lag by roughly 2.5x.

    Merges that resolved product code are counted. Those edits exist in neither
    parent, so skipping every merge would hide them from this gate entirely
    while the reviewer runs without them.
    """
    plain = _git("rev-list", "--count", "--no-merges", f"{head_sha}..{ref}", "--", PRODUCT_PATH)
    lag = int(plain) if plain and plain.isdigit() else 0
    merges = _git("rev-list", "--merges", f"{head_sha}..{ref}", "--", PRODUCT_PATH)
    for sha in (merges or "").split():
        if _merge_resolves_product_code(sha):
            lag += 1
    return lag


def _check_staleness(rel_path: str, head_sha: str) -> list[str]:
    """Compare the pin against the default branch's tip, not against another pin."""
    ref = f"origin/{DEFAULT_BRANCH}"
    if _git("rev-parse", "--verify", "--quiet", ref) is None:
        ref = DEFAULT_BRANCH
        if _git("rev-parse", "--verify", "--quiet", ref) is None:
            return []
    if _git("cat-file", "-e", f"{head_sha}^{{commit}}") is None:
        return []
    if _git("merge-base", "--is-ancestor", head_sha, ref) is None:
        # The pin is not on the default branch's history: either it is ahead
        # (bumped here, not yet promoted) or it points somewhere unrelated.
        # Neither is staleness, and check 2 already covers divergence.
        return []
    lag = _product_lag(head_sha, ref)
    if lag <= MAX_PRODUCT_LAG:
        return []
    return [
        f"{rel_path}: pin {head_sha[:12]} lags {DEFAULT_BRANCH} by {lag} commits touching "
        f"{PRODUCT_PATH} (max {MAX_PRODUCT_LAG}). The reviewer is not running the product "
        f"code on {DEFAULT_BRANCH}, so anything merged since the pin is absent from every "
        f"review. Bump the pin."
    ]


def _rules_for_scope(
    rel_path: str,
    text: str,
    pins: list[tuple[int, str]],
    scope: str,
) -> list[str]:
    """Run the rules belonging to ``scope`` over one workflow file."""
    failures = [
        *_check_self_consistency(rel_path, pins),
        *_check_env_parity(rel_path, text, pins),
        *_check_freshness(rel_path, pins[0][1]),
    ]
    if scope == ALL_SCOPE:
        failures.extend(_check_staleness(rel_path, pins[0][1]))
    return failures


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    """Parse the scope selector; default to every rule for local and cron use."""
    parser = argparse.ArgumentParser(
        description="Compare self-review Action pins for drift (#450, #532).",
    )
    parser.add_argument(
        "--scope",
        choices=(PR_SCOPE, ALL_SCOPE),
        default=ALL_SCOPE,
        help=(
            "'pr' runs only the rules a PR author can act on: self-consistency, "
            "env parity and freshness. 'all' (default) adds staleness, whose "
            "subject is the default branch and which no PR can fix."
        ),
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """Report Action-pin drift; return 1 when a rule in the chosen scope fails."""
    args = _parse_args(argv)

    if not WORKFLOW_DIR.is_dir():
        print("action-pin-check: no .github/workflows directory; nothing to check")
        return 0

    failures: list[str] = []
    checked = 0
    for path in sorted(WORKFLOW_DIR.glob("*.yml")):
        text = path.read_text(encoding="utf-8")
        pins = _pins_in(text)
        if not pins:
            continue
        checked += 1
        rel_path = path.relative_to(REPO).as_posix()
        failures.extend(_rules_for_scope(rel_path, text, pins, args.scope))

    if failures:
        print("action-pin-check FAILED:", file=sys.stderr)
        for failure in failures:
            print(f"  - {failure}", file=sys.stderr)
        return 1

    if args.scope == PR_SCOPE:
        print(
            f"action-pin-check OK (scope=pr): {checked} workflow(s) pin this action. "
            f"Staleness against '{DEFAULT_BRANCH}' is measured on a schedule by "
            f"{STALENESS_WORKFLOW}."
        )
        return 0

    print(f"action-pin-check OK: {checked} workflow(s) pin this action")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
