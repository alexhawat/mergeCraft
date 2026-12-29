"""Jev advisory section for the Action review path (#786 follow-up).

The shadow Jev pipeline used to run only on the offline CLI review path, so
an Action-run review never showed Jev at all — enabled config and a wired
credential changed nothing a reader could see. This module is the Action-side
entry: it reuses the shared shadow core (``jev.shadow.run_shadow_jev``) and
renders the same advisory sections the offline path renders, for
``publish_deterministic_record`` to append to the formal review record.

Everything here is advisory and fail-safe: Jev disabled returns ``None`` (the
review body stays byte-identical to a no-Jev run), an absent credential or a
missing diff renders an honest skip section, and any unexpected failure is
logged and swallowed — the advisory must never break publication.

Exports:
    build_jev_advisory_section: Markdown for the review record, or ``None``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

from mergecraft.diff.sections import read_patch

if TYPE_CHECKING:
    from mergecraft.config.settings import RepoSettings
    from mergecraft.mcp.context import ToolContext


def _read_diff_text(diff_path: str) -> str | None:
    """Read the diff off the event loop; ``None`` means unreadable."""
    try:
        return read_patch(Path(diff_path))
    except OSError:
        return None


def _review_trust_tier(tool_context: ToolContext) -> str:
    tier = tool_context.trust_tier
    return tier if tier in {"trusted", "untrusted"} else "untrusted"


async def build_jev_advisory_section(
    *,
    settings: RepoSettings,
    tool_context: ToolContext,
    review_body: str,
) -> str | None:
    """Run the shadow Jev screen for an Action review and render it advisory.

    Returns ``None`` when Jev is disabled or the advisory itself fails; a
    skip-shaped outcome (no credential, no diff, transport failure) returns
    the skip section so the reader can tell "Jev did not run" apart from
    "Jev ran and found nothing".
    """
    if not settings.jev.enabled:
        return None
    from mergecraft.jev.client import AsyncJevClient
    from mergecraft.jev.summary import render_jev_judge_section, render_jev_review_section

    client = AsyncJevClient(settings=settings.jev)
    model = settings.jev.model
    skipped = client.availability_skip()
    if skipped is not None:
        return render_jev_review_section(
            enabled=True,
            skip_reason=skipped.reason,
            predictions=None,
            model=model,
        )

    from mergecraft.mcp.tool_state import primary_repo_state

    state = primary_repo_state(tool_context.tool_state)
    diff_path = state.diff_path or state.incremental_diff_path
    if not diff_path:
        return render_jev_review_section(
            enabled=True,
            skip_reason="no_diff",
            predictions=None,
            model=model,
        )

    diff_text = await asyncio.to_thread(_read_diff_text, diff_path)
    if diff_text is None:
        logger.warning("jev advisory: diff {} unreadable — rendering skip", diff_path)
        return render_jev_review_section(
            enabled=True,
            skip_reason="no_diff",
            predictions=None,
            model=model,
        )
    if not diff_text.strip():
        return render_jev_review_section(
            enabled=True,
            skip_reason="no_diff",
            predictions=None,
            model=model,
        )

    from mergecraft.evidence.findings import load_run_findings
    from mergecraft.evidence.packet import PACKET_SCHEMA_VERSION, AgentMetadata, MergeEvidencePacket
    from mergecraft.jev.shadow import run_shadow_jev
    from mergecraft.jev.types import PINNED_MODEL

    pr_number = tool_context.tool_state.pr_number
    change_id = f"pull/{pr_number}" if pr_number is not None else "action-run"
    packet = MergeEvidencePacket(
        schema_version=PACKET_SCHEMA_VERSION,
        change_id=change_id,
        agent=AgentMetadata(id="jev", version="0.0.0", model=PINNED_MODEL),
        files_changed=[],
        findings=[],
        deterministic_checks=[],
    )
    shadow_path = Path(tool_context.tmpdir) / "jev-shadow.jsonl"
    try:
        outcome = await run_shadow_jev(
            diff_text=diff_text,
            findings=load_run_findings(tool_context),
            review_body=review_body,
            client=client,
            trust_tier=_review_trust_tier(tool_context),
            settings=settings,
            packet=packet,
            shadow_path=shadow_path,
            run_id="action-review",
            change_id=change_id,
        )
    except Exception as exc:
        # The advisory is a nice-to-have; a failure here must never break the
        # publication path it feeds (D6).
        logger.warning("jev advisory failed type={} — {}", type(exc).__name__, exc)
        return None

    sections = [
        render_jev_review_section(
            enabled=True,
            skip_reason=outcome.skip_reason,
            predictions=[prediction.model_dump(mode="json") for prediction in outcome.predictions],
            model=model,
            dispatch_skips=[str(skip.reason or "unknown") for skip in outcome.dispatch_skips],
        )
    ]
    judge_section = render_jev_judge_section(outcome.judge_dump)
    if judge_section:
        sections.append(judge_section)
    return "\n\n".join(section for section in sections if section)


__all__ = ["build_jev_advisory_section"]
