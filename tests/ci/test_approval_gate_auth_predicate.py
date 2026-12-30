"""The approval gate's ``HAS_AUTH`` must cover every provider the review job does.

GitHub cannot share one ``env`` expression across jobs, so ``HAS_AUTH`` is
declared twice in ``mergecraft.yml`` — once on ``review`` and once on
``approval-gate`` — and the two drifted once: a provider was added to the review
job's copy only. A repo holding just that credential then skipped the gate's
verdict step, so the required check could go green with no
``mergecraft-approval=success`` anywhere.

These tests pin the two copies together, evaluate each single-credential repo,
and hold the list to the providers that still have a rung.
"""

from __future__ import annotations

import re

import pytest

from tests.ci.workflow_support import job, load_workflow

_WORKFLOW = "mergecraft.yml"
_REVIEW_JOB = "review"
_GATE_JOB = "approval-gate"
_GATE_STEP = "Fail when mergeCraft would not approve"

# Every credential that lets the review job actually review.
PROVIDER_SECRETS = (
    "CODEX_AUTH_JSON",
    "OPENAI_API_KEY",
    "OPENCODE_GO_API_KEY",
)

_SECRET_REF = re.compile(r"secrets\.([A-Z0-9_]+)\s*!=\s*''")


def _has_auth(job_name: str) -> str:
    expression = job(load_workflow(_WORKFLOW), job_name)["env"]["HAS_AUTH"]
    assert isinstance(expression, str)
    return expression


def _secrets_in(expression: str) -> set[str]:
    return set(_SECRET_REF.findall(expression))


def test_both_copies_of_has_auth_are_identical() -> None:
    review = _has_auth(_REVIEW_JOB)
    gate = _has_auth(_GATE_JOB)
    assert review == gate, (
        "review.env.HAS_AUTH and approval-gate.env.HAS_AUTH have drifted; "
        "the gate skips itself for any provider missing from its copy"
    )


def test_has_auth_names_exactly_the_providers_that_review() -> None:
    for job_name in (_REVIEW_JOB, _GATE_JOB):
        named = _secrets_in(_has_auth(job_name))
        assert named == set(PROVIDER_SECRETS), (
            f"{job_name}.env.HAS_AUTH names {sorted(named)}, not the providers that review"
        )


@pytest.mark.parametrize("secret", PROVIDER_SECRETS)
def test_a_repo_with_one_credential_arms_the_gate(secret: str) -> None:
    """Whichever single provider is configured, the gate step must not be skipped."""
    for job_name in (_REVIEW_JOB, _GATE_JOB):
        assert secret in _secrets_in(_has_auth(job_name)), (
            f"{job_name}.env.HAS_AUTH is false on a repo with only {secret}; "
            "the required check would not enforce its verdict"
        )


def test_gate_step_is_still_gated_on_has_auth() -> None:
    """Guards the premise: these tests only matter while the step reads HAS_AUTH."""
    steps = job(load_workflow(_WORKFLOW), _GATE_JOB)["steps"]
    step = next(s for s in steps if s.get("name") == _GATE_STEP)
    assert "env.HAS_AUTH == 'true'" in step["if"]
