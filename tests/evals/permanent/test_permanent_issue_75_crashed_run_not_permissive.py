"""Auto-generated permanent test promoted from the eval bank (#44, W12.1).

This file is produced by ``mergecraft eval promote <case-id>``. Do not
edit by hand — re-run ``mergecraft eval promote`` to regenerate. The
test re-runs the case against the current code via
``mergecraft.evals.store.replay_case``: a ``passed`` status means the
case's expected verdict matches what the running code produced; a
``regression`` status means the same failure mode the case captured has
recurred — that is the structural signal the promote workflow ships.

The promoted test lives under ``tests/evals/permanent/`` and is
discovered by pytest via the standard collection rules — no separate
``conftest`` is required.
"""

from __future__ import annotations

from mergecraft.evals.store import Case, replay_case

_PERMANENT_CASE_PAYLOAD = '{"id":"issue-75-crashed-run-not-permissive","title":"A crashed run must never be permissive","category":"missed_finding","submitted_at":"2026-08-09T22:45:08.733176Z","run_id":"issue-75","pr_number":87,"failure_mode":"wrong_decision","expected_finding":"run_succeeded=False must yield neutral, not success","expected_decision":"neutral","replay_command":"mergecraft eval replay issue-75-crashed-run-not-permissive","provenance":{"run_id":"issue-75","pr_number":87,"source_field":"eval_bank","author_login":"alexhawat","author_association":"OWNER","trust_tier":"trusted","timestamp":"2026-08-09T22:45:08.732882Z"},"body":"D13. A run that crashed produced no evidence, so it cannot produce a positive verdict. Before PR #87 a preserved approval could survive a later failure.\\n","recorded_findings":[],"run_succeeded":false,"trust_tier":"trusted","label_provenance":"","closed_world":false,"rounds":null,"incident_pr":null,"followup_pr":null,"confirmed_bug_path":"","confirmed_bug_start_line":null,"confirmed_bug_end_line":null}'


def _load_permanent_case() -> Case:
    """Materialize the embedded case payload as a validated :class:`Case`.

    The payload is the case's full JSON shape (including the embedded
    ``LearningProvenance``); ``Case.model_validate_json`` is the same
    path the bank uses at read time, so a schema-version bump on the
    bank side surfaces here as a load-time failure rather than a
    silent structural drift.
    """
    return Case.model_validate_json(_PERMANENT_CASE_PAYLOAD)


def test_permanent_issue_75_crashed_run_not_permissive() -> None:
    """Permanent regression test for case ``issue-75-crashed-run-not-permissive`` (A crashed run must never be permissive).

    Expected verdict: ``neutral``.
    Replay the recorded evidence unless an explicit verdict is supplied
    through ``MERGECRAFT_PERMANENT_CURRENT_DECISION``. Missing evidence
    without an override blocks replay and fails this test.
    """
    import os

    case = _load_permanent_case()
    current = os.environ.get("MERGECRAFT_PERMANENT_CURRENT_DECISION") or None
    diff = replay_case(case, current_decision=current)
    assert diff.status == "passed", (
        f"permanent test {case.id!r}: {diff.status}, replay verdict "
        f"{diff.current_decision!r} drifted from expected {case.expected_decision!r}"
    )
    assert diff.current_decision == case.expected_decision
