"""The Claude Sonnet reviewer in ``mergecraft.yml`` stays advisory and separate from the cascade.

``review-sonnet`` is a second reviewer, not a rung. Each property below keeps it
from either feeding the approval gate or interfering with the cascade's review
state, and each is one copy-paste away from regressing:

- no ``mergecraft-approval`` check-run (``status_checks: disabled``, no
  ``checks``/``statuses`` write scope), and the gate does not ``needs:`` it;
- it publishes with the job token and declares no reviewer bot login, so the
  same-head skip (#1490), thread retirement and the sticky progress comment
  never treat the cascade's App-authored reviews as its own;
- it asks for COMMENT-only reviews (``review_event: comment``), so a
  request_changes verdict cannot block a merge once the pin includes it;
- it does not start in a cancelled run or without the review job's prompt;
- it reviews pull requests into ``main`` only, so a change gets one Sonnet
  review at promotion rather than one at every hop on the way there.
"""

from __future__ import annotations

from typing import Any

from tests.ci.workflow_support import as_list, job, load_workflow, workflow_on

_JOB = "review-sonnet"


def _sonnet_job() -> dict[str, Any]:
    return job(load_workflow("mergecraft.yml"), _JOB)


def _review_step() -> dict[str, Any]:
    steps = _sonnet_job().get("steps") or []
    found = [step for step in steps if step.get("id") == "mergecraft_sonnet"]
    assert len(found) == 1, f"expected one mergecraft_sonnet step in {_JOB}, got {len(found)}"
    return found[0]


def test_sonnet_posts_no_status_checks() -> None:
    inputs = _review_step().get("with") or {}
    assert inputs.get("status_checks") == "disabled", (
        "review-sonnet must not post mergecraft / mergecraft-approval checks: the gate "
        "reads the newest attributable mergecraft-approval for this run"
    )
    permissions = _sonnet_job().get("permissions") or {}
    for scope in ("checks", "statuses"):
        assert permissions.get(scope) in (None, "none", "read"), (
            f"review-sonnet must not hold {scope}: write; got {permissions!r}"
        )


def test_sonnet_asks_for_comment_only_reviews() -> None:
    inputs = _review_step().get("with") or {}
    assert inputs.get("review_event") == "comment", (
        "review-sonnet must publish COMMENT reviews only: a REQUEST_CHANGES review "
        "from it blocks the merge independently of the approval gate"
    )


def test_approval_gate_does_not_wait_for_sonnet() -> None:
    gate = job(load_workflow("mergecraft.yml"), "approval-gate")
    assert _JOB not in as_list(gate.get("needs")), (
        "the required gate must not depend on the advisory Sonnet review"
    )


def test_sonnet_publishes_with_the_job_token_and_no_reviewer_login() -> None:
    step = _review_step()
    token = str((step.get("with") or {}).get("token") or "")
    assert token.replace(" ", "") == "${{github.token}}", (
        "review-sonnet must publish with the job token; the reviewer App identity would "
        f"make the cascade's reviews look like its own (got {token!r})"
    )
    assert "MERGECRAFT_REVIEWER_BOT_LOGIN" not in (step.get("env") or {}), (
        "review-sonnet must not declare the reviewer App login"
    )
    uses = [str(s.get("uses") or "") for s in _sonnet_job().get("steps") or []]
    assert uses
    assert not any("create-github-app-token" in u for u in uses), (
        "review-sonnet must not mint a reviewer App token"
    )


def test_sonnet_skips_cancelled_runs_and_a_failed_prompt_job() -> None:
    condition = " ".join(str(_sonnet_job().get("if") or "").split())
    assert "always()" not in condition, (
        "always() starts the paid Sonnet review in a run a newer push cancelled"
    )
    assert "!cancelled()" in condition
    assert "needs.review.result == 'success'" in condition, (
        "the prompt comes from the review job; without its success the action gets none"
    )


def test_sonnet_reviews_only_pull_requests_into_main() -> None:
    """A pull request into ``test`` (or any other listed base) gets the cascade alone.

    The base-ref clause must be a top-level conjunct: or-ed with anything but the
    manual-dispatch escape it would let other bases through again.
    """
    condition = " ".join(str(_sonnet_job().get("if") or "").split())
    clauses = [clause.strip() for clause in condition.split(" && ")]
    assert (
        "(github.event_name == 'workflow_dispatch' || github.event.pull_request.base.ref == 'main')"
    ) in clauses, (
        "review-sonnet must be gated on the pull request's base being main "
        f"(a manual dispatch excepted); got {condition!r}"
    )
    triggers = workflow_on(load_workflow("mergecraft.yml")) or {}
    bases = as_list((triggers.get("pull_request_target") or {}).get("branches"))
    assert "main" in bases, "the gate names a base the workflow no longer triggers on"
    assert len(bases) > 1, (
        "the workflow triggers on main alone, so the base-ref clause is dead; drop it"
    )
