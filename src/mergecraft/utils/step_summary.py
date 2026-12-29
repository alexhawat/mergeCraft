"""GitHub Actions step summary rendering for mergeCraft runs (plan 12 W7, D11)."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Sequence

    from mergecraft.evidence.packet import MergeEvidencePacket
    from mergecraft.memory.feedback import FeedbackReport

_STEP_SUMMARY_MAX_BYTES = 1_048_576


def render_step_summary(
    *,
    packet: MergeEvidencePacket,
    outcome_label: str,
    rejection_reason: str | None = None,
    run_url: str | None = None,
    run_outcome: Any | None = None,
    verdict_diagnostic: Any | None = None,
    opaque_files: Sequence[str] = (),
    analyzer_summary: str | None = None,
    agent_summary: str | None = None,
    trust_tier: str | None = None,
    token_summary: str | None = None,
    cost_summary: str | None = None,
    llm_review_timing: Any | None = None,
    credential_degradations: Sequence[str] | None = None,
    feedback_report: FeedbackReport | None = None,
) -> str:
    """Render the step summary body: header table plus the W5 record sections.

    The coarse header table and the embedded record share one #775 posture: when
    the review could not produce an approval — a reviewer slot skipped for a
    missing credential, or a ``request_changes`` terminal verdict — the
    approval-shaped positive cells become ``inconclusive`` and the record names
    that no credentialed reviewer ran.
    """
    from mergecraft.findings.record_render import (
        APPROVAL_SHAPED_DIAGNOSTIC,
        APPROVAL_SHAPED_OUTCOME_LABELS,
        reconcile_outcome,
        record_is_not_an_approval,
        render_deterministic_review_block,
    )

    decision = packet.decision
    verdict = decision.verdict if decision is not None else "(none)"
    diagnostic = ""
    if verdict_diagnostic is not None:
        diagnostic = (
            verdict_diagnostic.value
            if hasattr(verdict_diagnostic, "value")
            else str(verdict_diagnostic)
        )

    # #775 / G-D9 — the coarse header cells must match the embedded record. The
    # shared predicate covers both signals (a skipped credentialed reviewer slot
    # and a `request_changes` terminal verdict), so the two surfaces cannot
    # disagree. Only the approval-shaped positives are demoted; a genuine
    # `failure` / `no_verdict` label and the structural `Verdict` cell are left
    # as-is, exactly as the record leaves a real failure and its `Decision`.
    not_an_approval = record_is_not_an_approval(
        packet=packet, credential_degradations=credential_degradations
    )
    outcome_label = reconcile_outcome(
        value=outcome_label,
        not_an_approval=not_an_approval,
        positive=APPROVAL_SHAPED_OUTCOME_LABELS,
    )
    if diagnostic:
        diagnostic = reconcile_outcome(
            value=diagnostic,
            not_an_approval=not_an_approval,
            positive=APPROVAL_SHAPED_DIAGNOSTIC,
        )

    header_lines = [
        "# mergeCraft step summary",
        "",
        "| Field | Value |",
        "| --- | --- |",
        f"| Outcome | `{outcome_label}` |",
    ]
    if rejection_reason:
        header_lines.append(f"| Rejection | `{rejection_reason}` |")
    header_lines.append(f"| Verdict | `{verdict}` |")
    if diagnostic:
        header_lines.append(f"| Diagnostic | `{diagnostic}` |")
    header_lines.append("")

    from mergecraft.build_metadata import resolve_action_deployment_identity

    action_pin_sha, image_source_sha = resolve_action_deployment_identity()
    record = render_deterministic_review_block(
        packet=packet,
        rejection_reason=rejection_reason,
        run_url=run_url,
        run_outcome=run_outcome,
        verdict_diagnostic=verdict_diagnostic,
        opaque_files=opaque_files,
        analyzer_summary=analyzer_summary,
        agent_summary=agent_summary,
        trust_tier=trust_tier,
        token_summary=token_summary,
        cost_summary=cost_summary,
        llm_review_timing=llm_review_timing,
        credential_degradations=credential_degradations,
        action_pin_sha=action_pin_sha,
        image_source_sha=image_source_sha,
    )
    feedback = "\n\n" + feedback_report.summary() if feedback_report is not None else ""
    budget = _STEP_SUMMARY_MAX_BYTES - len(feedback.encode("utf-8")) - 2
    return _cap_step_summary("\n".join(header_lines) + record, max_bytes=budget) + feedback


def _cap_step_summary(body: str, *, max_bytes: int) -> str:
    """Enforce GitHub's 1 MiB step-summary limit, truncating findings only."""
    if len(body.encode("utf-8")) <= max_bytes:
        return body

    lines = body.splitlines()
    findings_heading = "### Change-scoped findings"
    header_end = 0
    for index, line in enumerate(lines):
        if line.strip() == findings_heading:
            header_end = index + 2
            break

    if header_end == 0:
        return body.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")

    header = "\n".join(lines[:header_end])
    finding_lines = lines[header_end:]
    suffix = "\n\n_(Findings truncated to fit the 1 MiB step summary limit.)_\n"
    budget = max_bytes - len(suffix.encode("utf-8"))

    kept: list[str] = []
    used = len(header.encode("utf-8")) + 1
    if used > budget:
        return body.encode("utf-8")[:budget].decode("utf-8", errors="ignore") + suffix
    for line in finding_lines:
        line_len = len((line + "\n").encode("utf-8"))
        if used + line_len > budget:
            break
        kept.append(line)
        used += line_len

    return header + "\n" + "\n".join(kept) + suffix


def append_step_summary(body: str) -> None:
    """Append to ``GITHUB_STEP_SUMMARY`` when set; no-op locally."""
    path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(body)
        if not body.endswith("\n"):
            handle.write("\n")
        handle.write("\n")


__all__ = ["append_step_summary", "render_step_summary"]
