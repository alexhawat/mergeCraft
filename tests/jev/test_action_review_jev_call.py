"""What the GitHub Action's review sends to Jev, and what the security policy says about it.

The Action's review finishes through ``mergecraft.main._finalize``, whose
publish stage writes the deterministic review record. When ``jev.enabled`` is
on and a TypeSafe key is set, rendering that record runs the shadow Jev screen
on the review's diff, findings and body: after a full review, a lite review or
a run with no accepted verdict, trusted or not. It is off by default and
advisory: the approval decision is the same with and without it, even when
Jev's answer is adverse.

``SECURITY.md`` and ``docs/workflows.md`` describe this; the last test keeps
the documents and the code from parting again. No TypeSafe call is made: the
shadow screen is replaced by a recorder.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import pytest

from tests.support.finalize_harness import run_finalize
from tests.support.publication import (
    APP_DIFF,
    RecordingReviewGitHub,
    finding,
    publication_ctx,
    submit_verdict,
)

if TYPE_CHECKING:
    from tests.support.finalize_harness import FinalizeRecord

_REPO_ROOT = Path(__file__).resolve().parents[2]
_FINDING_BODY = "Verified Major: the cache key ignores the tenant id."


def _adverse_shadow_run() -> Any:
    """A Jev answer as adverse as the advisory can be: risky units, contradicted claims."""
    from mergecraft.jev.judge import ClaimJudgeResult, ParallelJudgeResult
    from mergecraft.jev.shadow import ShadowJevRun
    from mergecraft.jev.types import JevPrediction

    judge = ParallelJudgeResult(
        claims=ClaimJudgeResult(backed_by_row=0.0, blocking_language=1.0, contradicts_verdict=1.0)
    )
    prediction = JevPrediction(
        action="review",
        choice="risky",
        confidence=0.99,
        severity="Critical",
        severity_score=1.0,
        unit_id="src/app.py#1",
    )
    return ShadowJevRun(
        predictions=[prediction], judge=judge, judge_dump=judge.model_dump(mode="json")
    )


async def _finalize_action_review(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    jev_enabled: bool,
    verdict: Literal["approve", "request_changes"] | None = "request_changes",
    findings: list[dict[str, Any]] | None = None,
    trust_tier: Literal["trusted", "untrusted"] = "trusted",
    adverse: bool = False,
    lite: bool = False,
) -> tuple[FinalizeRecord, list[dict[str, Any]], RecordingReviewGitHub]:
    """Run the Action's finalize stage for one review; record Jev calls.

    ``verdict=None`` records no verdict (the model's answer was not accepted);
    ``lite=True`` makes it a lite run, which records none by design.
    """
    from mergecraft.config.settings import default_settings
    from mergecraft.config.settings_snapshot import capture_run_scope_snapshot
    from mergecraft.jev import shadow
    from tests.support import publication

    calls: list[dict[str, Any]] = []

    async def _recording_shadow_jev(**kwargs: Any) -> shadow.ShadowJevRun:
        calls.append(kwargs)
        return _adverse_shadow_run() if adverse else shadow.ShadowJevRun()

    monkeypatch.setattr(shadow, "run_shadow_jev", _recording_shadow_jev)
    monkeypatch.setenv("TYPESAFE_API_KEY", "placeholder-not-a-key")
    monkeypatch.setattr(publication, "HEAD_SHA", "b" * 40)
    monkeypatch.setenv("MERGECRAFT_EVIDENCE_DIR", str(tmp_path / "artifacts"))

    github = RecordingReviewGitHub()
    ctx = publication_ctx(
        tmp_path, github=github, trust_tier=trust_tier, pr_approve_enabled=verdict == "approve"
    )
    settings = default_settings()
    settings = settings.model_copy(
        update={"jev": settings.jev.model_copy(update={"enabled": jev_enabled})}
    )
    capture_run_scope_snapshot(ctx, root=tmp_path, settings=settings)
    if lite:
        from mergecraft.agents.lite import LiteOutcome
        from mergecraft.classify.triage import TriageDecision

        ctx.tool_state.triage = TriageDecision(tier="lite", recognizer=None, reason="small change")
        ctx.tool_state.lite_review = LiteOutcome(status="reviewed", reason="one capped call")
    elif verdict is not None:
        await submit_verdict(
            ctx, verdict, [finding(_FINDING_BODY)] if findings is None else findings
        )

    record = await run_finalize(ctx, monkeypatch=monkeypatch, real_publish=True, real_emission=True)
    return record, calls, github


@pytest.fixture
def run_dirs(tmp_path: Path) -> tuple[Path, Path]:
    """One working directory per finalized run."""
    off, on = tmp_path / "off", tmp_path / "on"
    off.mkdir()
    on.mkdir()
    return off, on


async def test_action_review_calls_jev_only_when_enabled(
    run_dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    off_dir, on_dir = run_dirs
    off, off_calls, _ = await _finalize_action_review(off_dir, monkeypatch, jev_enabled=False)
    on, on_calls, _ = await _finalize_action_review(on_dir, monkeypatch, jev_enabled=True)

    assert off_calls == []
    assert len(on_calls) == 1
    sent = on_calls[0]
    assert sent["diff_text"] == APP_DIFF
    assert any(_FINDING_BODY in str(row.message) for row in sent["findings"])
    assert sent["review_body"]
    # Advisory: the approval decision and the run outcome do not move.
    off_packet = off.publish_calls[-1]["packet"]
    on_packet = on.publish_calls[-1]["packet"]
    assert on_packet.decision.verdict == off_packet.decision.verdict == "failure"
    assert on.outcome is off.outcome


async def test_an_adverse_jev_answer_never_changes_an_approval(
    run_dirs: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """No blocking finding and an approving verdict: Jev's adverse answer moves nothing."""
    off_dir, on_dir = run_dirs
    off, off_calls, off_github = await _finalize_action_review(
        off_dir, monkeypatch, jev_enabled=False, verdict="approve", findings=[]
    )
    on, on_calls, on_github = await _finalize_action_review(
        on_dir, monkeypatch, jev_enabled=True, verdict="approve", findings=[], adverse=True
    )

    assert off_calls == []
    assert len(on_calls) == 1
    off_packet = off.publish_calls[-1]["packet"]
    on_packet = on.publish_calls[-1]["packet"]
    assert off_packet.decision.verdict == "success", "fixture premise: the review approves"
    assert on_packet.decision.verdict == off_packet.decision.verdict
    assert on_packet.decision.reason == off_packet.decision.reason
    assert on.outcome is off.outcome
    assert on.outcome is not None
    assert on.outcome.value == "passed"
    assert [post["event"] for post in on_github.review_payloads] == ["APPROVE"]
    assert [post["event"] for post in off_github.review_payloads] == ["APPROVE"]
    # The adverse answer did reach the record, as an advisory section.
    (on_body,) = on_github.review_bodies.values()
    (off_body,) = off_github.review_bodies.values()
    assert on_body != off_body


@pytest.mark.parametrize(
    ("verdict", "trust_tier", "lite"),
    [
        (None, "trusted", False),
        ("request_changes", "untrusted", False),
        (None, "trusted", True),
    ],
    ids=["no-accepted-verdict", "untrusted", "lite"],
)
async def test_jev_is_called_whenever_the_record_is_published(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    verdict: Literal["approve", "request_changes"] | None,
    trust_tier: Literal["trusted", "untrusted"],
    lite: bool,
) -> None:
    """Not only after an accepted review: every run that writes its record sends the diff."""
    record, calls, github = await _finalize_action_review(
        tmp_path,
        monkeypatch,
        jev_enabled=True,
        verdict=verdict,
        trust_tier=trust_tier,
        lite=lite,
    )

    assert github.review_bodies, "fixture premise: the run published its record"
    assert len(calls) == 1
    assert calls[0]["diff_text"] == APP_DIFF
    assert calls[0]["trust_tier"] == trust_tier
    assert record.outcome is not None


def test_security_policy_says_the_action_review_can_call_jev() -> None:
    security = (_REPO_ROOT / "SECURITY.md").read_text(encoding="utf-8")
    workflows = (_REPO_ROOT / "docs" / "workflows.md").read_text(encoding="utf-8")
    flat = " ".join(security.split())

    assert "does not call Jev" not in security
    assert "does not call Jev" not in workflows
    assert "the GitHub Action's PR review" in flat
    assert "sends the full PR diff" in flat
    assert "calls Jev whenever it writes its run record" in flat
    assert "a lite review, or a run whose model verdict was not accepted" in flat
    assert "never changes the approval" in flat
    architecture = (_REPO_ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
    assert "Jev screening gate in `jev/` runs before the reviewer" not in architecture
