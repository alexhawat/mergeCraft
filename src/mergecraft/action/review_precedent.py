"""Record precedent for a finished Action review when the base settings ask for it.

The entry point calls this last, outside the publish deadline: the review, the
checks and the evidence packet are out, and nothing reads the run for a verdict
any more. The review history is imported only once the mode is known to be
``shadow``.

Module: mergecraft.action.review_precedent
Depends: mergecraft.action.review_sinks, mergecraft.run_outcome; lazily mergecraft.history

Exports:
    record_precedent_shadow — Write the record, or nothing when the mode is off.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Final

from loguru import logger

from mergecraft.action.review_sinks import _run_sink_scan_secret_values
from mergecraft.run_outcome import is_review_mode
from mergecraft.security.review_integrity import scan_local_sinks_for_secrets

if TYPE_CHECKING:
    from collections.abc import Iterator

    from mergecraft.action.review_state import RunContext
    from mergecraft.config.settings import PrecedentSettings
    from mergecraft.mcp.context import ToolContext
    from mergecraft.mcp.tool_state import ToolState

_SETTINGS_TIMEOUT_S: Final[float] = 10.0


async def record_precedent_shadow(run: RunContext) -> None:
    """Record earlier findings like the ones ``run`` published, in shadow mode only.

    Args:
        run (RunContext): The run after publication. It is not changed.
    """
    try:
        await _record(run)
    except Exception as err:  # the review is already published; its outcome stands
        logger.warning("precedent was not recorded ({})", type(err).__name__)


async def _record(run: RunContext) -> None:
    """Write the record of a pull request review whose base settings say ``shadow``."""
    ctx = run.tool_context
    event = run.gh_event or {}
    if (
        ctx is None
        or not isinstance(event.get("pull_request"), dict)
        or not is_review_mode(ctx.tool_state.selected_mode)
        or ctx.tool_state.pr_number is None
    ):
        return
    async with asyncio.timeout(_SETTINGS_TIMEOUT_S):
        settings = await _base_settings(run, ctx)
    if settings is None or settings.mode != "shadow":
        return

    from mergecraft.config.env import RunInputsEnv
    from mergecraft.config.trust_policy import is_fork_pull_request
    from mergecraft.evidence.run_packet import resolve_evidence_dir
    from mergecraft.history.location import history_index_path
    from mergecraft.history.precedent import PrecedentRequest, PublishedFinding, record_precedent

    # Only the job that restored the index can say that it was checked. A skipped
    # restore leaves the status empty.
    checked = RunInputsEnv().history_status == "valid"
    review = ctx.tool_state.review
    # Collected before the file exists, so a failure here leaves nothing to upload.
    secrets = _run_sink_scan_secret_values(run)
    result = await asyncio.to_thread(
        record_precedent,
        PrecedentRequest(
            repository=f"{ctx.repo.owner}/{ctx.repo.name}",
            pull_number=int(ctx.tool_state.pr_number),
            reviewed_head_sha=review.reviewed_sha if review is not None else None,
            trusted=run.trust_tier == "trusted" and not is_fork_pull_request(event),
            findings=tuple(PublishedFinding(*row) for row in _published(ctx.tool_state)),
            limit=settings.limit,
            index_path=history_index_path(Path.cwd()) if checked else None,
            output_dir=resolve_evidence_dir(tmpdir=ctx.tmpdir),
        ),
    )
    # The other uploads were scanned before publication; this file is newer.
    if scan_local_sinks_for_secrets(None, secrets=secrets, explicit_paths=[result.path]):
        result.path.unlink(missing_ok=True)
        logger.warning("precedent record removed: it held a credential of this run")
        return
    logger.info("» precedent record: {}", f"skipped ({result.skipped})" if result.skipped else "ok")


async def _base_settings(run: RunContext, ctx: ToolContext) -> PrecedentSettings | None:
    """Return the setting from the base side, or ``None`` when that cannot be read."""
    if run.settings_snapshot_operator_owned:
        return run.settings.review.precedent if run.settings is not None else None
    from mergecraft.review_policy.ignore_paths import _base_review_settings, _event_base_sha

    sha = _event_base_sha(run.gh_event)
    if not sha:
        return None
    review, _source, _detail = await _base_review_settings(
        ctx.scm, ctx.repo.owner, ctx.repo.name, sha
    )
    return review.precedent if review is not None else None


def _published(state: ToolState) -> Iterator[tuple[str, str, str]]:
    """Yield fingerprint, path and text of each finding GitHub is known to show inline."""
    waiting = set((state.review.inline_fingerprints if state.review is not None else None) or ())
    for row in _raised(state):
        if row[0] in waiting:
            waiting.discard(row[0])
            yield row


def _raised(state: ToolState) -> Iterator[tuple[str, str, str]]:
    """Yield fingerprint, path and text of what the reviewer and the analyzers raised."""
    from mergecraft.findings.agent_adapter import coerce_agent_finding

    submission = state.terminal_submission
    for item in submission.findings if submission is not None else []:
        raised = coerce_agent_finding(item)
        yield raised.identity(), raised.path, raised.body
    for row in state.analyzer_run.inline if state.analyzer_run is not None else []:
        finding = row.get("finding") if isinstance(row, dict) else None
        if isinstance(finding, dict):
            yield (
                str(finding.get("fingerprint", "")),
                str(finding.get("path", "")),
                str(finding.get("message", "")),
            )
