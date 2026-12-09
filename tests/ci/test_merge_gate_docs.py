"""The documentation names what really gates a merge to ``main``.

`protect-main` requires a pull request and resolved review threads, and no
approving review is required. The admin role can still bypass that pull-request
requirement (`bypass_mode: always`). `require-ci-on-main` has no bypass, so its
required checks are what actually gate a merge, and the docs must say so. These
tests tie the prose to the committed ruleset expectation, so editing one without
the other fails.
"""

from __future__ import annotations

import json
import re

from tests.ci.workflow_support import REPO_ROOT, read_text

_EXPECTATION = REPO_ROOT / ".github" / "rulesets.expected.json"


def _section(text: str, heading: str) -> str:
    pattern = re.compile(rf"^{re.escape(heading)}\s*$(.*?)(?=^## |\Z)", re.MULTILINE | re.DOTALL)
    match = pattern.search(text)
    assert match is not None, f"section {heading!r} is missing"
    return match.group(1)


def _required_contexts() -> list[str]:
    expected = json.loads(_EXPECTATION.read_text(encoding="utf-8"))
    rule = expected["rulesets"]["require-ci-on-main"]["rules"]["required_status_checks"]
    return [check["context"] for check in rule["required_status_checks"]]


def _approval_requirement() -> int:
    expected = json.loads(_EXPECTATION.read_text(encoding="utf-8"))
    review = expected["rulesets"]["protect-main"]["rules"]["pull_request"]
    return int(review["required_approving_review_count"])


def test_every_required_context_is_named_in_the_merge_gate_section() -> None:
    section = _section(read_text("docs/ci-tiers.md"), "## What gates a merge")
    missing = [context for context in _required_contexts() if context not in section]
    assert missing == [], f"missing from the merge-gate section: {missing}"


def test_the_merge_gate_section_names_the_admin_bypass() -> None:
    section = _section(read_text("docs/ci-tiers.md"), "## What gates a merge")
    # Tie: the expectation file is the source of truth for the live review rule.
    assert _approval_requirement() == 0, (
        "protect-main requires approvals again; rewrite the review sentence and this test"
    )
    lowered = " ".join(section.lower().split())
    assert "no approving review" in lowered
    assert "pull request" in lowered
    assert "thread" in lowered
    assert "bypass" in lowered
    assert "admin" in lowered


def test_self_review_does_not_claim_an_approval_that_is_bypassed() -> None:
    text = read_text("docs/dev/self-review.md")
    assert "code-owner review stays a human decision" not in text
    section = _section(text, "## Self-review App token and approval lifecycle")
    lowered = " ".join(section.lower().split())
    assert _approval_requirement() == 0, (
        "protect-main requires approvals again; rewrite the self-review sentence"
    )
    assert "no approving review" in lowered
    assert "thread" in lowered
    assert "bypass" in lowered
