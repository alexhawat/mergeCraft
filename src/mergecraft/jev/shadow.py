"""Shadow Jev screening core, shared by the offline CLI review and the Action.

Both call sites want the same sequence — segment the diff, dispatch the
residual unit battery, run the parallel judge (evidence + claims) beside the
LLM verifier, and record everything to a durable shadow JSONL — and neither
may let a Jev failure fail the review itself (D6). The orchestration lives
here so the two entry points cannot drift.

The result is advisory: ``predict_jev_action`` returns ``enforced=False``
unconditionally, judge findings are ``scope="run"`` attestations, and a skip
is always rendered as a skip rather than as a clean screen (#786).

Exports:
    ShadowJevRun: Typed outcome of one shadow screen.
    run_shadow_jev: Segment, dispatch, judge, persist — never raises for Jev.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from loguru import logger

from mergecraft.jev.client import TypeSafeAPIError
from mergecraft.jev.types import JevError

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from mergecraft.analyzers.finding import Finding
    from mergecraft.config.settings import RepoSettings
    from mergecraft.evidence.packet import MergeEvidencePacket
    from mergecraft.jev.client import AsyncJevClient
    from mergecraft.jev.judge import ParallelJudgeResult
    from mergecraft.jev.types import JevCallResult, JevPrediction


@dataclass(slots=True)
class ShadowJevRun:
    """What one shadow screen produced. ``skip_reason`` set means it did not run."""

    predictions: list[JevPrediction] = field(default_factory=list)
    judge: ParallelJudgeResult | None = None
    dispatch_skips: list[JevCallResult] = field(default_factory=list)
    skip_reason: str | None = None
    judge_dump: dict[str, Any] | None = None


def provider_skip_code(exc: BaseException) -> str:
    """Skip code for a shadow-path provider or transport failure (D6)."""
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code:
        return code
    return "transport_error"


async def run_shadow_jev(
    *,
    diff_text: str,
    findings: Sequence[Finding],
    review_body: str,
    client: AsyncJevClient,
    trust_tier: str,
    settings: RepoSettings,
    packet: MergeEvidencePacket,
    shadow_path: Path,
    run_id: str,
    change_id: str,
) -> ShadowJevRun:
    """Run residual dispatch, the parallel judge, and lens selection as shadow.

    Never raises for a Jev-side failure: structured client errors and
    status-less transport failures alike are folded into ``skip_reason`` so
    the caller renders an honest skip instead of losing the review (D6).
    Shadow persistence is best-effort for the same reason.
    """
    from mergecraft.jev.judge import record_parallel_judge, run_parallel_judge
    from mergecraft.jev.policy import dispatch_residual_units
    from mergecraft.jev.questions import select_lenses, select_lenses_or_fallback
    from mergecraft.jev.segment import segment_hunks

    outcome = ShadowJevRun()
    try:
        units = segment_hunks(diff_text)
        outcome.predictions = await dispatch_residual_units(
            units,
            findings,
            client=client,
            trust_tier=trust_tier,
            packet=packet,
            output_path=shadow_path,
            run_id=run_id,
            change_id=change_id,
            settings=settings,
            skipped_out=outcome.dispatch_skips,
        )
        if review_body:
            judge = await run_parallel_judge(
                findings=findings,
                review_body=review_body,
                client=client,
                trust_tier=trust_tier,
                settings=settings,
            )
            outcome.judge = judge
            try:
                record_parallel_judge(
                    packet,
                    judge,
                    output_path=shadow_path,
                    run_id=run_id,
                    change_id=change_id,
                )
                outcome.judge_dump = judge.model_dump(mode="json")
            except Exception as exc:  # an audit artifact never fails the review (D6)
                logger.warning("jev shadow persist failed — {}", exc)
        selected = await select_lenses(
            state={"diff": diff_text}, client=client, trust_tier=trust_tier
        )
        select_lenses_or_fallback(
            enabled=True,
            trigger_ids=(),
            confidence=selected.confidence,
            selected_ids=selected.lens_ids,
            settings=settings,
        )
    except (JevError, TypeSafeAPIError) as exc:
        logger.info("jev shadow skip code={}", exc.code)
        outcome.skip_reason = exc.code
    except Exception as exc:
        # Status-less SDK/network failures (DNS/connect/timeout) must not
        # fail an otherwise completed review (D6).
        logger.warning("jev shadow provider failure type={} — {}", type(exc).__name__, exc)
        outcome.skip_reason = provider_skip_code(exc)
    return outcome


__all__ = ["ShadowJevRun", "provider_skip_code", "run_shadow_jev"]
