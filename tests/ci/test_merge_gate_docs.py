"""The documentation names what really gates a merge to ``main``.

`protect-main` requires a pull request and resolved review threads, and no
approving review is required. The admin role can still bypass that pull-request
requirement (`bypass_mode: always`). `require-ci-on-main` has no bypass, so its
required checks are what actually gate a merge, and the docs must say so.
`protect-test` gates a merge into `test` with its own required checks and has
no bypass actor. These tests tie the prose to the committed ruleset
expectation, so editing one without the other fails.
"""

from __future__ import annotations

import json
import re

from tests.ci.workflow_support import REPO_ROOT, WORKFLOWS, load_workflow, read_text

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


def _integration_contexts() -> list[str]:
    expected = json.loads(_EXPECTATION.read_text(encoding="utf-8"))
    rule = expected["rulesets"]["protect-test"]["rules"]["required_status_checks"]
    return [check["context"] for check in rule["required_status_checks"]]


def _paragraph(text: str, opening: str) -> str:
    start = text.find(opening)
    assert start != -1, f"paragraph {opening!r} is missing"
    end = text.find("\n\n", start)
    return text[start : end if end != -1 else len(text)]


def _approval_requirement() -> int:
    expected = json.loads(_EXPECTATION.read_text(encoding="utf-8"))
    review = expected["rulesets"]["protect-main"]["rules"]["pull_request"]
    return int(review["required_approving_review_count"])


def test_every_required_context_is_named_in_the_merge_gate_section() -> None:
    section = _section(read_text("docs/ci-tiers.md"), "## What gates a merge")
    missing = [context for context in _required_contexts() if context not in section]
    assert missing == [], f"missing from the merge-gate section: {missing}"


def test_every_integration_branch_check_is_named_where_test_merges_are_described() -> None:
    contexts = _integration_contexts()
    assert sorted(contexts) == ["Verify (test tier)", "mergecraft review"], contexts
    places = {
        "docs/ci-tiers.md": _section(read_text("docs/ci-tiers.md"), "## What gates a merge"),
        "docs/workflows.md": _paragraph(
            read_text("docs/workflows.md"), "**What gates a merge into `test`**"
        ),
        ".github/CONTRIBUTING.md": _paragraph(
            read_text(".github/CONTRIBUTING.md"), "- **What lets it merge.**"
        ),
    }
    missing = {
        path: [context for context in contexts if context not in prose]
        for path, prose in places.items()
    }
    assert missing == {path: [] for path in places}, f"required checks not named: {missing}"


def test_the_integration_branch_gate_states_no_bypass_and_no_strict_policy() -> None:
    expected = json.loads(_EXPECTATION.read_text(encoding="utf-8"))
    rules = expected["rulesets"]["protect-test"]["rules"]
    assert rules["required_status_checks"]["strict_required_status_checks_policy"] is False
    assert rules["pull_request"]["required_approving_review_count"] == 0
    paragraph = _paragraph(read_text("docs/workflows.md"), "**What gates a merge into `test`**")
    lowered = " ".join(paragraph.lower().split())
    assert "no bypass actor" in lowered
    assert "up to date" in lowered
    assert "no approving review" in lowered
    assert "advisory" not in lowered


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
    text = read_text("docs/self-review.md")
    assert "code-owner review stays a human decision" not in text
    section = _section(text, "## Self-review App token and approval lifecycle")
    lowered = " ".join(section.lower().split())
    assert _approval_requirement() == 0, (
        "protect-main requires approvals again; rewrite the self-review sentence"
    )
    assert "no approving review" in lowered
    assert "thread" in lowered
    assert "bypass" in lowered


def test_other_workflow_inventory_lists_every_job_once() -> None:
    """ci.yml has its own generated inventory in the preceding section."""
    inventory = _section(read_text("docs/ci-tiers.md"), "## Other workflow jobs")
    listed = [
        (workflow, job_id)
        for workflow, ids in re.findall(r"^\| `([^`]+)` \| ([^|]+)\|", inventory, re.MULTILINE)
        for job_id in re.findall(r"`([^`]+)`", ids)
    ]
    declared = [
        (path.name, job_id)
        for path in WORKFLOWS.iterdir()
        if path.suffix in {".yml", ".yaml"} and path.name != "ci.yml"
        for job_id in load_workflow(path.name)["jobs"]
    ]
    assert declared
    assert sorted(listed) == sorted(declared)
