"""The documentation names what really gates a merge to ``main``.

`protect-main` asks for one approving review and a code-owner review, but the
admin role may bypass it (`bypass_mode: always`) and none of the last 18 merged
pull requests carried an approving review. `require-ci-on-main` is what actually
gates, and the docs must say so. These tests tie the prose to the committed
ruleset expectation, so editing one without the other fails.
"""

from __future__ import annotations

import json
import re

import pytest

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


@pytest.mark.xfail(reason="green after W5", strict=True)
def test_every_required_context_is_named_in_the_merge_gate_section() -> None:
    assert _section(read_text("docs/ci-tiers.md"), "## What gates a merge")
    section = _section(read_text("docs/ci-tiers.md"), "## What gates a merge")
    missing = [context for context in _required_contexts() if context not in section]
    assert missing == [], f"missing from the merge-gate section: {missing}"


@pytest.mark.xfail(reason="green after W5", strict=True)
def test_the_merge_gate_section_names_the_admin_bypass() -> None:
    section = _section(read_text("docs/ci-tiers.md"), "## What gates a merge")
    assert _approval_requirement() >= 1, (
        "protect-main no longer requires approvals; rewrite the bypass sentence"
    )
    lowered = section.lower()
    assert "bypass" in lowered
    assert "admin" in lowered


@pytest.mark.xfail(reason="green after W5", strict=True)
def test_self_review_does_not_claim_an_approval_that_is_bypassed() -> None:
    text = read_text("docs/dev/self-review.md")
    assert "code-owner review stays a human decision" not in text
    section = _section(text, "## Self-review App token and approval lifecycle")
    assert ("bypass" in section.lower()) == (_approval_requirement() >= 1)
