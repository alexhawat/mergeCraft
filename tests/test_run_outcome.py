"""Plan W5 — ``RunOutcome`` taxonomy (D3) threaded through ``main()``.

Contracts (plan wave W5, punch list ``#9``):

- D3: the enum is exactly ``passed`` / ``failed`` / ``inconclusive`` /
  ``infra_error`` / ``timed_out`` / ``configuration_error`` — no more, no less.
- Every value is reachable through the real ``main()`` orchestration and is
  carried on ``MainResult``.
- The outcome maps to a check-run conclusion, with approval-gate semantics
  conservative for anything that is not ``passed`` (``neutral``/block).

W5 landed the enum and ``main()`` threading; W6 greened the remaining two
triggers (bad-``timeout`` → ``configuration_error``, prep failure →
``inconclusive``). See also
``test_configuration_error_outcome_on_workspace_path_escape`` (W3/W5 path).

Interpretation pinned for the impl wave (recorded in
``https://github.com/alexhawat/mergeCraft/blob/3ef7745a803f4737d3093944cab5f20823e1ba51/docs/test-plans/production-readiness.md``): the enum lives at
``mergecraft.main.RunOutcome`` (re-exported from wherever it is defined) and
``MainResult.outcome`` carries it.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from mergecraft.agents.shared import AgentResult
from mergecraft.run_outcome import (
    RUN_OUTCOME_CONCLUSION,
    RunOutcome,
    error_code_for_outcome,
    run_succeeded_for_outcome,
)
from tests.support.run_main_harness import FakeAgent, run_main_for_test

EXPECTED_VALUES = {
    "passed",
    "failed",
    "inconclusive",
    "infra_error",
    "timed_out",
    "configuration_error",
}


@pytest.fixture
def run_outcome_cls() -> Iterator[Any]:
    """Import the W5 enum lazily so collection succeeds before W5 lands."""
    import mergecraft.main as module

    cls = getattr(module, "RunOutcome", None)
    assert cls is not None, "mergecraft.main.RunOutcome does not exist yet (W5.1)"
    return cls


def test_run_outcome_has_exactly_the_d3_values(run_outcome_cls: Any) -> None:
    """D3 — the taxonomy is closed: exactly six named values."""
    values = {member.value for member in run_outcome_cls}
    assert values == EXPECTED_VALUES, (
        f"RunOutcome values drifted from D3: {sorted(values)} != {sorted(EXPECTED_VALUES)}"
    )


def test_run_outcome_is_string_valued(run_outcome_cls: Any) -> None:
    """D3 — values serialize as their names for the ``result`` JSON contract."""
    members = list(run_outcome_cls)
    assert members
    for member in members:
        assert isinstance(member.value, str)
        assert member.value == str(member.value)


async def test_passed_outcome_on_successful_run(
    run_outcome_cls: Any, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """W5.2 — a clean run maps to ``passed``."""
    rec = await run_main_for_test(monkeypatch=monkeypatch, tmp_path=tmp_path)
    assert rec.result is not None
    assert rec.result.success
    assert getattr(rec.result, "outcome", None) == run_outcome_cls.passed


async def test_failed_outcome_on_agent_failure(
    run_outcome_cls: Any, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """W5.2 — the agent reporting failure maps to ``failed``."""
    agent = FakeAgent(result=AgentResult(success=False, error="review gate failed"))
    rec = await run_main_for_test(monkeypatch=monkeypatch, tmp_path=tmp_path, agent=agent)
    assert rec.result is not None
    assert not rec.result.success
    assert getattr(rec.result, "outcome", None) == run_outcome_cls.failed


async def test_infra_error_outcome_on_agent_exception(
    run_outcome_cls: Any, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """W5.2 — an agent crash is infrastructure, not a review result.

    Preserves today's "infra never looks like success" behavior while making
    the category explicit.
    """
    agent = FakeAgent(result=RuntimeError("provider API unreachable"))
    rec = await run_main_for_test(monkeypatch=monkeypatch, tmp_path=tmp_path, agent=agent)
    assert rec.result is not None
    assert not rec.result.success
    outcome = getattr(rec.result, "outcome", None)
    assert outcome == run_outcome_cls.infra_error, (
        f"agent crash mapped to {outcome!r} — infra must be distinguishable from review failure"
    )


async def test_timed_out_outcome_on_timeout(
    run_outcome_cls: Any, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """W5.2 — the ``asyncio.wait_for`` timeout path maps to ``timed_out``."""
    agent = FakeAgent(delay_s=30.0)
    rec = await run_main_for_test(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        agent=agent,
        env={"INPUT_TIMEOUT": "1s"},
    )
    assert rec.result is not None
    assert not rec.result.success
    assert getattr(rec.result, "outcome", None) == run_outcome_cls.timed_out


async def test_configuration_error_outcome_on_workspace_path_escape(
    run_outcome_cls: Any, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """W5.2 — a ``cwd`` that escapes the workspace fails closed as ``configuration_error``.

    ``resolve_allowed_working_directory`` (W3) raises ``WorkspacePathError``
    for a ``cwd`` outside the allowed roots; ``main()`` re-raises it as a
    ``RuntimeError`` with the original as ``__cause__``, and
    ``_classify_error_outcome`` (W5.2) recognizes that cause and reports
    ``configuration_error`` rather than the generic ``infra_error`` default.
    This is reachable today — unlike the bad-``timeout`` trigger below, it
    does not need any W6 fail-closed-config machinery.

    No status-check assertion here: the escape is rejected before
    ``tool_context`` exists (``main.py``'s ``cwd`` handling runs ahead of
    ``ToolContext`` construction), and ``main()``'s outer handler only calls
    ``report_status_checks`` ``if tool_context:`` — so this path correctly
    reports nothing rather than reporting through a context it never built.
    """
    rec = await run_main_for_test(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        env={"INPUT_CWD": "/System"},
    )
    assert rec.result is not None
    assert not rec.result.success
    assert getattr(rec.result, "outcome", None) == run_outcome_cls.configuration_error
    assert not rec.report_status_calls, "no ToolContext existed yet — no status check possible"


async def test_configuration_error_outcome_on_bad_timeout(
    run_outcome_cls: Any, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """W6.3 + W5.2 — an unparseable ``timeout`` input fails closed at startup."""
    rec = await run_main_for_test(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        env={"INPUT_TIMEOUT": "not-a-duration"},
    )
    assert rec.result is not None
    assert not rec.result.success
    assert getattr(rec.result, "outcome", None) == run_outcome_cls.configuration_error


async def test_configuration_error_outcome_on_uid_zero_agent_user(
    run_outcome_cls: Any, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """N2 — ``prepare_workspace_for_agent`` runs ahead of the outer
    ``try/except`` in ``main()``. Without an explicit guard the missing-user /
    UID-0 failure escapes as an uncaught traceback instead of landing in
    ``RunOutcome.configuration_error``. Drives the real ``main()`` with the
    agent user resolving to UID/GID 0 and asserts the structured outcome plus
    a clean (non-raised) return.
    """
    import os as _os
    import pwd as _pwd

    import mergecraft.utils.privilege as privilege_mod

    # Force the root path so ``prepare_workspace_for_agent`` is exercised and
    # patch ``pwd.getpwnam`` so the agent user resolves to UID/GID 0 — the
    # hole the N1 fix plugs.
    monkeypatch.setattr(_os, "getuid", lambda: 0)
    monkeypatch.setattr(
        privilege_mod.pwd if hasattr(privilege_mod, "pwd") else _pwd,
        "getpwnam",
        lambda _name: type(
            "_Pw",
            (),
            {"pw_name": "root", "pw_uid": 0, "pw_gid": 0},
        )(),
    )

    rec = await run_main_for_test(monkeypatch=monkeypatch, tmp_path=tmp_path)

    # The exception must NOT escape ``main()`` — the bug fixed in N2 was that
    # the call ran outside the outer handler.
    assert rec.raised is None, (
        f"_ConfigurationError escaped main(): {rec.raised!r}; main() must guard "
        f"prepare_workspace_for_agent at its call site"
    )
    assert rec.result is not None
    assert not rec.result.success
    outcome = getattr(rec.result, "outcome", None)
    assert outcome == run_outcome_cls.configuration_error, (
        f"UID-0 agent user mapped to {outcome!r}; must be configuration_error so "
        f"the GitHub check concludes neutral rather than crashing the runner"
    )
    # Structured failure reason — the operator needs to know *what* failed,
    # not just that it failed.
    assert rec.result.error, "structured failure reason must be carried on MainResult.error"


async def test_inconclusive_outcome_on_prep_failure(
    run_outcome_cls: Any, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """W6.1 + W5.2 — review-relevant setup failure is ``inconclusive``, not silent."""
    rec = await run_main_for_test(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        prep_failure="pip install -r requirements.txt failed (exit 1)",
    )
    assert rec.result is not None
    assert getattr(rec.result, "outcome", None) == run_outcome_cls.inconclusive


async def test_every_outcome_maps_to_a_check_conclusion(
    run_outcome_cls: Any, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """W5.1 — the outcome→check-conclusion mapping covers all six values.

    The mapping table ships in W5; wherever it lives, reporting a run with
    each outcome must produce a valid GitHub check conclusion, and only
    ``passed`` may produce ``success`` (conservative approval-gate semantics).
    """
    valid_conclusions = {"success", "failure", "neutral", "cancelled", "skipped", "timed_out"}
    scenarios: dict[str, dict[str, Any]] = {
        "passed": {},
        "failed": {"agent": FakeAgent(result=AgentResult(success=False, error="blocked"))},
        "timed_out": {"agent": FakeAgent(delay_s=30.0), "env": {"INPUT_TIMEOUT": "1s"}},
        "configuration_error": {"env": {"INPUT_TIMEOUT": "garbage"}},
        "inconclusive": {"prep_failure": "install failed"},
        "infra_error": {"agent": FakeAgent(result=RuntimeError("crash"))},
    }
    scenario_items = list(scenarios.items())
    assert scenario_items
    for name, kwargs in scenario_items:
        scenario_tmp = tmp_path / name
        scenario_tmp.mkdir()
        rec = await run_main_for_test(monkeypatch=monkeypatch, tmp_path=scenario_tmp, **kwargs)
        outcome = getattr(rec.result, "outcome", None) if rec.result else None
        assert outcome == getattr(run_outcome_cls, name), f"scenario {name!r} produced {outcome!r}"
        assert rec.report_status_calls, (
            f"no status check reported for {name!r} — every outcome must produce a "
            f"completion check (W5.1). The S1 review follow-up restored this for "
            f"the bad-``timeout`` scenario by deferring validation until after "
            f"``tool_context`` is built."
        )
        conclusion = rec.report_status_calls[-1].get("conclusion")
        assert conclusion in valid_conclusions, (
            f"outcome {name} mapped to invalid conclusion {conclusion!r}"
        )
        assert name == "passed" or conclusion != "success", (
            f"non-passed outcome {name} reported success"
        )


class TestConfigurationErrorClassification:
    """Direct coverage for ``main._ConfigurationError`` (W6.3 public path).

    The class is private but is the only typed signal the outer handler uses
    to tag ``configuration_error`` for fail-closed Action-input validation
    (bad ``timeout``). Deleting it (or folding it into bare ``RuntimeError``)
    must break this test.
    """

    def test_configuration_error_maps_to_configuration_error_outcome(self) -> None:
        from mergecraft.main import _classify_error_outcome, _ConfigurationError

        outcome = _classify_error_outcome(_ConfigurationError("unparseable timeout: garbage"))
        assert outcome is RunOutcome.configuration_error

    def test_configuration_error_is_a_runtime_error(self) -> None:
        from mergecraft.main import _ConfigurationError

        err = _ConfigurationError("bad input")
        assert isinstance(err, RuntimeError)
        assert "bad input" in str(err)


class TestRunOutcomeHelpers:
    """Direct unit coverage for the ``mergecraft.run_outcome`` helper symbols (D3, W5.1).

    Plain green — these are pure functions of the closed enum and do not
    depend on any W6 machinery.
    """

    def test_run_outcome_conclusion_covers_every_value(self) -> None:
        """The mapping is total over D3 — no outcome is left unmapped."""
        assert set(RUN_OUTCOME_CONCLUSION) == set(RunOutcome)

    def test_run_outcome_conclusion_only_passed_maps_to_success(self) -> None:
        """Conservative approval-gate semantics (D3): ``success`` is exclusive to ``passed``."""
        conclusion_items = list(RUN_OUTCOME_CONCLUSION.items())
        assert conclusion_items
        for outcome, conclusion in conclusion_items:
            assert (conclusion == "success") is (outcome is RunOutcome.passed), (
                f"{outcome!r} mapped to {conclusion!r}; only passed may map to success"
            )

    @pytest.mark.parametrize("outcome", list(RunOutcome))
    def test_run_succeeded_for_outcome_true_only_for_passed(self, outcome: RunOutcome) -> None:
        """Guard-deletion anchor: only ``passed`` may ever read as succeeded.

        If this helper were changed (or inlined incorrectly) to treat any
        other outcome as succeeded, the approval gate would let a failed,
        timed-out, or errored run through — this test breaks first.
        """
        expected = outcome is RunOutcome.passed
        assert run_succeeded_for_outcome(outcome) is expected

    @pytest.mark.parametrize("outcome", list(RunOutcome))
    def test_error_code_for_outcome_is_stable_and_namespaced(self, outcome: RunOutcome) -> None:
        """The code is a pure function of the outcome — same input, same code, every time."""
        code = error_code_for_outcome(outcome)
        assert code == f"mergecraft.{outcome.value}"
        assert code == error_code_for_outcome(outcome), "error code must be deterministic"

    def test_error_code_for_outcome_is_unique_per_outcome(self) -> None:
        """No two outcomes collapse to the same machine-readable code."""
        codes = [error_code_for_outcome(outcome) for outcome in RunOutcome]
        assert len(codes) == len(set(codes))


# ── publication and the run outcome ──────────────────────────────────────────
#
# Phase 4 publishes the accepted terminal verdict, and the outcome follows what
# actually reached GitHub. A roster slot skipped for missing credentials is a
# configuration warning, not an outcome: a run whose recorded verdict was
# published classifies by that verdict like any other run, and keeps its
# published review event.

_CREDENTIAL_GAP = (
    "reviewer 'reviewer' slot p1 skipped for missing credentials: "
    "provider 'openai', model 'openai/gpt-5'"
)


def _gap_findings() -> list[dict[str, Any]]:
    from tests.support.publication import finding

    return [finding("Verified Major: the retry loop never backs off.", line=12)]


async def test_credential_gap_with_a_published_request_changes_classifies_by_its_verdict(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """A skipped slot does not demote a published ``request_changes`` or soften its event."""
    from tests.support.finalize_harness import run_finalize
    from tests.support.publication import RecordingReviewGitHub, publication_ctx, submit_verdict

    github = RecordingReviewGitHub()
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted")
    ctx.tool_state.credential_degradations = (_CREDENTIAL_GAP,)
    await submit_verdict(ctx, "request_changes", _gap_findings())

    record = await run_finalize(ctx, monkeypatch=monkeypatch)

    assert [payload["event"] for payload in github.review_payloads] == ["REQUEST_CHANGES"]
    assert record.outcome is RunOutcome.passed
    assert record.failure_reason is None


async def test_credential_gap_with_an_agent_published_verdict_is_not_demoted(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Green guard: the same run shape when the agent published the review itself."""
    from mergecraft.mcp.review import create_pull_request_review_tool
    from tests.support.finalize_harness import run_finalize
    from tests.support.publication import RecordingReviewGitHub, publication_ctx, submit_verdict

    github = RecordingReviewGitHub()
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted")
    ctx.tool_state.credential_degradations = (_CREDENTIAL_GAP,)
    await submit_verdict(ctx, "request_changes", _gap_findings())
    submission = ctx.tool_state.terminal_submission
    assert submission is not None
    published = await create_pull_request_review_tool(ctx).execute(
        {"pull_number": 7, "body": submission.summary, "request_changes": True}
    )
    assert published.is_error is False

    record = await run_finalize(ctx, monkeypatch=monkeypatch)

    assert [payload["event"] for payload in github.review_payloads] == ["REQUEST_CHANGES"]
    assert record.outcome is RunOutcome.inconclusive
    assert record.failure_reason is not None
    assert "incomplete" in record.failure_reason.lower()


def test_credential_gap_is_not_a_classifier_input() -> None:
    """The classifier reads the receipt, never the roster: a published verdict passes."""
    from mergecraft.main_outcome import _classify_outcome

    outcome, reason = _classify_outcome(
        result=AgentResult(success=True, terminal_submission_received=True),
        setup_reason="",
        setup_policy="warn",
        prep_reason=None,
        mode="Review",
        verdict_protocol="enforce",
        terminal_publication_receipt=True,
    )
    assert outcome is RunOutcome.passed
    assert reason is None


def test_idle_watchdog_stall_maps_to_infra_error_not_failed() -> None:
    """A silent provider is an environment fault, not a wrong review verdict."""
    from mergecraft.main_outcome import _classify_outcome

    outcome, reason = _classify_outcome(
        result=AgentResult(
            success=False,
            error="codex stalled — no model event for 900s",
            metadata={"idle_timeout": True},
        ),
        setup_reason="",
        setup_policy="warn",
        prep_reason=None,
        mode="Review",
        verdict_protocol="enforce",
    )

    assert outcome is RunOutcome.infra_error
    assert reason is not None
    assert "stalled" in reason


@pytest.mark.parametrize(
    "metadata",
    [{}, {"idle_timeout": True}, {"retryable": True}],
    ids=["plain exit", "watchdog kill after the verdict", "retryable exit"],
)
def test_an_accepted_verdict_outranks_the_drivers_exit_status(metadata: dict[str, Any]) -> None:
    """#1132 — a verdict this run accepted is the result; a later non-zero exit is noise."""
    from mergecraft.main_outcome import _classify_outcome

    outcome, reason = _classify_outcome(
        result=AgentResult(
            success=False,
            error="opencode failed (exit 1)",
            metadata=metadata,
            terminal_submission_received=True,
            terminal_submission_id="review-5757058145",
        ),
        setup_reason="",
        setup_policy="warn",
        prep_reason=None,
        mode="Review",
        verdict_protocol="enforce",
        terminal_publication_receipt=True,
    )

    assert outcome is RunOutcome.passed
    assert reason is None


def test_an_accepted_but_unpublished_verdict_after_a_driver_exit_is_inconclusive() -> None:
    """The exit does not hide a verdict GitHub never received either."""
    from mergecraft.main_outcome import _classify_outcome

    outcome, reason = _classify_outcome(
        result=AgentResult(
            success=False, error="opencode failed (exit 1)", terminal_submission_received=True
        ),
        setup_reason="",
        setup_policy="warn",
        prep_reason=None,
        mode="Review",
        verdict_protocol="enforce",
        terminal_publication_receipt=False,
    )

    assert outcome is RunOutcome.inconclusive
    assert reason is not None
    assert "opencode failed" not in reason


async def test_recorded_verdict_the_run_could_not_publish_is_not_passed(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Error: the orchestrator's publish raises before any POST -> inconclusive, with a reason.

    The publisher itself fails (no GitHub call at all), so neither the receipt
    nor the POST-failure flag exists. The run must still not read as passed.
    """
    import mergecraft.main as main_mod
    import mergecraft.mcp.review as review_mod
    from tests.support.finalize_harness import run_finalize
    from tests.support.publication import RecordingReviewGitHub, publication_ctx, submit_verdict

    async def _publisher_unavailable(_ctx: Any, **_kwargs: Any) -> dict[str, Any]:
        msg = "publisher unavailable"
        raise RuntimeError(msg)

    monkeypatch.setattr(review_mod, "publish_pull_request_review", _publisher_unavailable)
    monkeypatch.setattr(
        main_mod, "publish_pull_request_review", _publisher_unavailable, raising=False
    )
    github = RecordingReviewGitHub()
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted")
    await submit_verdict(ctx, "request_changes", _gap_findings())

    record = await run_finalize(ctx, monkeypatch=monkeypatch)

    assert github.review_payloads == []
    assert ctx.tool_state.review is None
    assert record.outcome is RunOutcome.inconclusive
    assert record.failure_reason is not None
    assert "publish" in record.failure_reason.lower()
