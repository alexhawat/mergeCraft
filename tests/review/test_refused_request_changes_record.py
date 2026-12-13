"""Record readers find a run record whose review GitHub refused as a change request.

When GitHub refuses ``REQUEST_CHANGES`` from the account that opened the pull
request, the review is posted as a ``COMMENT`` and the record's first visible
line says changes were requested. That line sits between the record's hidden
marker and its heading. The budget-history reader and the review-policy
recogniser must read such a record exactly as they read it without the line.
"""

from __future__ import annotations

from mergecraft.action.review_policy import _is_completed_review
from mergecraft.action.review_record import _cost_summary, _token_summary
from mergecraft.agents.shared import AgentUsage
from mergecraft.evidence.packet import (
    PACKET_SCHEMA_VERSION,
    AgentMetadata,
    MergeEvidencePacket,
    RunMetrics,
)
from mergecraft.findings.ledger import (
    DETERMINISTIC_RECORD_MARKER,
    REVIEW_BODY_MARKER,
    render_deterministic_review_block,
)
from mergecraft.mcp.review_publish import (
    REFUSED_REQUEST_CHANGES_LINE,
    with_refused_request_changes_line,
)
from mergecraft.mcp.tool_state import ReviewRecord
from mergecraft.review.budget_history import _usage_from_review
from mergecraft.run_outcome import RunOutcome

_AUTHOR = "reviewer[bot]"
_SHA = "c" * 40
_REFUSED = ReviewRecord(
    id=1,
    node_id="review-1",
    reviewed_sha=_SHA,
    verdict="request_changes",
    requested_event="REQUEST_CHANGES",
    published_event="COMMENT",
)


def _record_body() -> str:
    packet = MergeEvidencePacket(
        schema_version=PACKET_SCHEMA_VERSION,
        change_id="acme/demo#7",
        agent=AgentMetadata(id="opencode", version="test", model="opencode/model"),
        files_changed=["src/main.py"],
        findings=[],
        deterministic_checks=[],
        run_metrics=RunMetrics(
            tool_calls=4,
            read_tool_calls=1,
            read_tool_turns=1,
            distinct_files_read=1,
            diff_lines=2,
            diff_added_lines=1,
            diff_deleted_lines=1,
            phase_elapsed_s={"setup": 2.0, "agent": 20.0},
        ),
    )
    usage = [AgentUsage("opencode", 1_200, 300, cost_usd=0.25)]
    body = render_deterministic_review_block(
        packet=packet,
        run_outcome=RunOutcome.passed,
        publication_entrypoint="publish_pull_request_review",
        token_summary=_token_summary(usage, budget_tracker=None),
        cost_summary=_cost_summary(usage),
    )
    attempt = "<!-- mergecraft-record-attempt: 41:1 -->"
    return f"{body.rstrip()}\n{attempt}\n{REVIEW_BODY_MARKER}\n\nReview prose.\n\n*via mergecraft*"


def _visible_lines(body: str) -> list[str]:
    return [line for line in body.splitlines() if line.strip() and not line.startswith("<!--")]


def test_budget_history_reads_a_refused_change_request_record_unchanged() -> None:
    plain = _record_body()
    refused = with_refused_request_changes_line(plain, _REFUSED)
    assert refused.startswith(f"{DETERMINISTIC_RECORD_MARKER}\n{REFUSED_REQUEST_CHANGES_LINE}\n")
    assert _visible_lines(refused)[0] == REFUSED_REQUEST_CHANGES_LINE
    publishers = frozenset({_AUTHOR})

    expected = _usage_from_review({"author": {"login": _AUTHOR}, "body": plain}, publishers)
    found = _usage_from_review({"author": {"login": _AUTHOR}, "body": refused}, publishers)

    assert expected is not None, "fixture premise: the plain record is a usage sample"
    assert found == expected


def test_the_line_anywhere_else_is_not_accepted() -> None:
    """Only the exact place the publisher writes it is recognised."""
    plain = _record_body()
    publishers = frozenset({_AUTHOR})
    heading = "### mergeCraft run record\n"
    moved = plain.replace(heading, f"{heading}{REFUSED_REQUEST_CHANGES_LINE}\n", 1)
    other = plain.replace(
        f"{DETERMINISTIC_RECORD_MARKER}\n",
        f"{DETERMINISTIC_RECORD_MARKER}\nSomething else entirely.\n\n",
        1,
    )

    for body in (moved, other):
        assert _usage_from_review({"author": {"login": _AUTHOR}, "body": body}, publishers) is None
        assert not _is_completed_review({"commit_id": _SHA, "state": "COMMENTED", "body": body})


def _completed_record() -> str:
    """The legacy record layout the review-policy recogniser accepts as completed."""
    return (
        f"{DETERMINISTIC_RECORD_MARKER}\n"
        "### mergeCraft run record\n"
        "\n"
        "- **Outcome:** `passed`\n"
        "- **Verdict diagnostic:** `approved`\n"
        "- **Decision:** `success` — ok\n"
        "- **Publication path:** `publish_pull_request_review`\n"
        "\n### Pre-merge checks\n"
        f"{REVIEW_BODY_MARKER}\n"
        "prose"
    )


def test_review_policy_reads_a_record_with_the_line_as_without_it() -> None:
    for plain in (_completed_record(), _record_body()):
        refused = with_refused_request_changes_line(plain, _REFUSED)
        assert refused != plain
        for state in ("COMMENTED", "CHANGES_REQUESTED"):
            expected = _is_completed_review({"commit_id": _SHA, "state": state, "body": plain})
            found = _is_completed_review({"commit_id": _SHA, "state": state, "body": refused})
            assert found == expected
    assert _is_completed_review(
        {
            "commit_id": _SHA,
            "state": "COMMENTED",
            "body": with_refused_request_changes_line(_completed_record(), _REFUSED),
        }
    )
