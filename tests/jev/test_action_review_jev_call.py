"""What the GitHub Action's review sends to Jev, and what the security policy says about it.

The Action's review finishes through ``mergecraft.main._finalize``, whose
publish stage writes the deterministic review record. When ``jev.enabled`` is
on and a TypeSafe key is set, rendering that record runs the shadow Jev screen
on the review's diff, findings and body. It is off by default and advisory: the
approval decision is the same with and without it.

``SECURITY.md`` and ``docs/workflows.md`` describe this; the last test keeps
the documents and the code from parting again. No TypeSafe call is made: the
shadow screen is replaced by a recorder.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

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


async def _finalize_action_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, jev_enabled: bool
) -> tuple[FinalizeRecord, list[dict[str, Any]]]:
    """Run the Action's finalize stage for one request-changes review; record Jev calls."""
    from mergecraft.config.settings import default_settings
    from mergecraft.config.settings_snapshot import capture_run_scope_snapshot
    from mergecraft.jev import shadow
    from tests.support import publication

    calls: list[dict[str, Any]] = []

    async def _recording_shadow_jev(**kwargs: Any) -> shadow.ShadowJevRun:
        calls.append(kwargs)
        return shadow.ShadowJevRun()

    monkeypatch.setattr(shadow, "run_shadow_jev", _recording_shadow_jev)
    monkeypatch.setenv("TYPESAFE_API_KEY", "placeholder-not-a-key")
    monkeypatch.setattr(publication, "HEAD_SHA", "b" * 40)
    monkeypatch.setenv("MERGECRAFT_EVIDENCE_DIR", str(tmp_path / "artifacts"))

    ctx = publication_ctx(tmp_path, github=RecordingReviewGitHub(), trust_tier="trusted")
    settings = default_settings()
    settings = settings.model_copy(
        update={"jev": settings.jev.model_copy(update={"enabled": jev_enabled})}
    )
    capture_run_scope_snapshot(ctx, root=tmp_path, settings=settings)
    await submit_verdict(ctx, "request_changes", [finding(_FINDING_BODY)])

    record = await run_finalize(ctx, monkeypatch=monkeypatch, real_publish=True, real_emission=True)
    return record, calls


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
    off, off_calls = await _finalize_action_review(off_dir, monkeypatch, jev_enabled=False)
    on, on_calls = await _finalize_action_review(on_dir, monkeypatch, jev_enabled=True)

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


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_security_policy_says_the_action_review_can_call_jev() -> None:
    security = (_REPO_ROOT / "SECURITY.md").read_text(encoding="utf-8")
    workflows = (_REPO_ROOT / "docs" / "workflows.md").read_text(encoding="utf-8")
    flat = " ".join(security.split())

    assert "does not call Jev" not in security
    assert "does not call Jev" not in workflows
    assert "the GitHub Action's PR review" in flat
    assert "sends the PR diff" in flat
    assert "never changes the approval" in flat
