"""Subagent mutates deny + native FS denies + structural approval gate (ported from
subagentToolGates / nativeFsDenies and extended by the security-trust-boundary plan
Batch D and the merge-evidence plan Batch A - W2, Batches C - W7/W8, Batch D - W9).

Internal gate helpers — :func:`has_failed_required_static_check`,
:func:`decide_approval`, :func:`decide_action`, and the predicate table behind
:func:`select_rule_id` — are the single authority for terminal verdict and gate
action decisions; callers must not re-derive parallel approval paths.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal, Union, overload

from loguru import logger

from mergecraft.analyzers.run import NO_VERDICT_STATUSES, REQUIRED_CHECK_SATISFIED_STATUSES
from mergecraft.classify.blast_radius import GATE_ORDER, SIGNAL_MISSING_CATEGORY
from mergecraft.evidence.coverage import fresh_approval_gap
from mergecraft.evidence.gate_policy import (
    DEFAULT_GATE_POLICIES,
    NAMED_GATE_POLICY_ROWS,
    GateAction,
)
from mergecraft.evidence.gate_policy import GateActionPolicy as GateActionPolicy
from mergecraft.evidence.packet import Decision as PacketDecision
from mergecraft.evidence.packet import MergeEvidencePacket
from mergecraft.findings.severity import BLOCKING_SEVERITIES
from mergecraft.mcp.server import build_orchestrator_tools
from mergecraft.mcp.shared import (
    REVIEWER_ALLOWED_TOOL_CLASSES,
    JsonSchema,
    ToolClass,
    admits_readonly_role,
)
from mergecraft.review.round_cap import ROUND_CAP_RULE_ID

if TYPE_CHECKING:
    from collections.abc import Callable

    from mergecraft.analyzers.finding import Finding
    from mergecraft.analyzers.manifest import TrustTier
    from mergecraft.evidence.packet import ReapprovalSection
    from mergecraft.mcp.context import ToolContext
    from mergecraft.utils.status_checks import Conclusion

# OpenCode Wildcard dialect write denies for the entire .git tree
GIT_NATIVE_WRITE_DENY_OPENCODE: dict[str, str] = {
    ".git": "deny",
    ".git/*": "deny",
    "*/.git": "deny",
    "*/.git/*": "deny",
}

GIT_NATIVE_READ_DENY_OPENCODE: dict[str, str] = {
    ".git/config": "deny",
}

CLAUDE_READ_TOOLS = ("Read", "Grep", "Glob")

GIT_NATIVE_WRITE_DENY_CLAUDE: list[str] = [
    "Edit(.git)",
    "Edit(.git/**)",
    "Edit(**/.git)",
    "Edit(**/.git/**)",
]

GIT_NATIVE_READ_DENY_CLAUDE: list[str] = [f"{tool}(.git/config)" for tool in CLAUDE_READ_TOOLS]


# Only rows attributed to the structural approval gate may be honoured when a
# packet already carries an explicit ``decision`` (D9 / LR-1).
TRUSTED_PACKET_DECIDED_BY: Final[str] = "mergecraft.agents.gates.decide_approval"

# Terminal-protocol tools are orchestrator-only even when ``mutates=False``.
TERMINAL_PROTOCOL_DENIED_TOOL_NAMES: Final[frozenset[str]] = frozenset({"submit_review_verdict"})


def _denied_tool_names_for_allowed_classes(
    ctx: ToolContext,
    allowed: frozenset[ToolClass],
    *,
    role: str,
    output_schema: JsonSchema | None = None,
) -> list[str]:
    registered = build_orchestrator_tools(ctx, output_schema)
    names = [spec.name for spec in registered if not admits_readonly_role(spec, allowed)]
    if not names:
        msg = (
            f"{role} deny list derived empty — no MCP tool is outside the role's "
            "allowed read-only surface. refusing to start with the gate effectively disabled."
        )
        raise RuntimeError(msg)
    # Keep the harness denial explicit even when an advisory PR has no
    # legacy publication tool to derive it from.
    if "create_pull_request_review" not in names:
        names.append("create_pull_request_review")
    return names


def subagent_denied_tool_names(
    ctx: ToolContext,
    output_schema: JsonSchema | None = None,
) -> list[str]:
    """Canonical bare names denied to reviewer-like subagents.

    Derivation is the complement of ``admits_readonly_role`` (class filter
    intersected with ``mutates``). ``TERMINAL_PROTOCOL_DENIED_TOOL_NAMES`` is
    unioned so a ``mutates=False`` terminal tool cannot drop off the deny list
    if it is misclassified.
    """
    names = _denied_tool_names_for_allowed_classes(
        ctx,
        REVIEWER_ALLOWED_TOOL_CLASSES,
        role="subagent",
        output_schema=output_schema,
    )
    for terminal_name in TERMINAL_PROTOCOL_DENIED_TOOL_NAMES:
        if terminal_name not in names:
            names.append(terminal_name)
    return names


def build_claude_native_fs_denies(
    extra_secret_paths: list[str] | None = None,
) -> list[str]:
    """Return the Claude ``--disallowedTools`` rules for the credential paths (HS4).

    Each supplied absolute path ``p`` yields four rules per the Claude Code
    permission grammar: ``Read(//p)`` / ``Edit(//p)`` and their ``/**`` subtree
    forms. A **single** leading ``/`` anchors at the primary working directory
    (gitignore semantics), not the filesystem root — so ``Read(/github/home)``
    would deny ``<cwd>/github/home``, a path that does not exist, and the control
    would be dead. ``//`` is the absolute form. The exact rule covers a file
    argument and the ``/**`` tree covers a directory argument; emitting fewer
    rules would be a fail-open regression (P-6), so the builder is deliberately
    more restrictive than the bare paths it is given.

    ``GIT_NATIVE_WRITE_DENY_CLAUDE`` / ``GIT_NATIVE_READ_DENY_CLAUDE`` are
    repository-relative (``.git/...``) and keep their behaviour unchanged.
    """
    denies = [*GIT_NATIVE_WRITE_DENY_CLAUDE, *GIT_NATIVE_READ_DENY_CLAUDE]
    for path in extra_secret_paths or []:
        anchored = "//" + path.lstrip("/")
        for verb in ("Read", "Edit"):
            denies.append(f"{verb}({anchored})")
            denies.append(f"{verb}({anchored}/**)")
    return denies


def build_opencode_native_fs_permission() -> dict[str, object]:
    return {
        "edit": {"*": "allow", **GIT_NATIVE_WRITE_DENY_OPENCODE},
        "read": {"*": "allow", **GIT_NATIVE_READ_DENY_OPENCODE},
    }


def blocking_findings(findings: list[Finding]) -> list[Finding]:
    """Return change-scoped findings that block after causality policy (D3)."""
    from mergecraft.findings.causality import apply_causality_policy

    blockers: list[Finding] = []
    for finding in findings:
        if finding.scope == "run":
            continue
        adjusted = apply_causality_policy(finding)
        if adjusted.severity in BLOCKING_SEVERITIES:
            blockers.append(adjusted)
    return blockers


def _has_blocker(findings: list[Finding]) -> bool:
    """True iff any finding carries a severity the gate treats as blocking."""
    return bool(blocking_findings(findings))


def _packet_has_blockers(packet: MergeEvidencePacket) -> bool:
    """True iff ``packet.findings`` carries a change-scoped blocking row (D2).

    ``run_health`` findings are advisory-only and are excluded here.
    """
    return _has_blocker(packet.findings)


def _review_attesting_findings(findings: list[Finding]) -> list[Finding]:
    """Return the findings that count as evidence the review ran.

    The round-cap row is derived from how many reviews the pull request has
    had, not from this review. It is advisory, so it must not turn an
    otherwise empty findings list into ``success`` either: the cap never
    changes the approval in either direction.
    """
    return [f for f in findings if f.rule_id != ROUND_CAP_RULE_ID]


def _packet_attested_findings(packet: MergeEvidencePacket) -> list[Finding]:
    """Return all findings that attest the review ran, including run-health rows."""
    attested = list(packet.findings)
    if packet.run_health is not None:
        attested.extend(packet.run_health.findings)
    return attested


def _packet_terminal_attestation(packet: MergeEvidencePacket) -> bool:
    """True when the packet's terminal verdict and read coverage attest the review (#1072).

    A clean review's correct result is an *empty* findings list, so the
    non-empty-list attestation in ``_decide_approval_from_findings`` can never
    vouch for it. What can vouch for it is MCP-recorded, non-prose evidence:
    the agent's validated terminal ``approve`` (accepted by
    ``validate_submission``, recorded as ``agent_terminal_verdict``) plus an
    observed read of the diff (``trajectory.read_coverage``). Both are
    orchestrator-recorded facts about the run, not agent narrative, so this
    attests the review without manufacturing synthetic findings.
    ``self_assessment`` stays advisory-only and is never an input here.
    """
    return (
        packet.agent_terminal_verdict == "approve"
        and packet.trajectory is not None
        and packet.trajectory.read_coverage
    )


def _trusted_positive_decision(packet: MergeEvidencePacket) -> bool:
    """True when the packet carries a trusted structural success verdict with no blockers."""
    decision = packet.decision
    if decision is None:
        return False
    if decision.decided_by != TRUSTED_PACKET_DECIDED_BY:
        return False
    if decision.verdict != "success":
        return False
    return not _packet_has_blockers(packet)


def _required_static_check_row_satisfied(status: str | None) -> bool:
    """True when a ``run_static_checks`` row explicitly satisfies the gate.

    Delegates to ``REQUIRED_CHECK_SATISFIED_STATUSES``, which ``analyzers/run.py``
    derives from ``PASSING_CHECK_STATUSES`` — one definition of "passing", one
    derivation for "satisfies a required gate". This function used to carry its
    own independent allowlist, which is how it came to omit ``satisfied-by-ci``
    and reject the terminal approve on evidence CI had already proved.
    """
    return status in REQUIRED_CHECK_SATISFIED_STATUSES


def has_failed_required_static_check(static_checks: list[dict[str, str]]) -> bool:
    """True when any required static check row is not explicitly satisfied.

    The terminal-verdict validator consults this for ``approve`` submissions.
    Only discovered Makefile gates may lack a verdict. Declared gates require
    explicit satisfaction. Failures, timeouts, unknown statuses and missing
    or unknown provenance always block.
    """
    for row in static_checks:
        provenance = row.get("provenance")
        if provenance not in ("declared", "discovered"):
            return True
        status = row.get("status")
        if provenance == "discovered" and status in NO_VERDICT_STATUSES:
            continue
        if not _required_static_check_row_satisfied(status):
            return True
    return False


@dataclass(frozen=True, slots=True)
class AcceptedVerdict:
    """The terminal review verdict a run accepted, bound to the commit it reviewed.

    ``commit_sha`` is ``None`` for a run that bound no revision (an offline CLI
    run publishes no check); two ``None`` values compare equal, so a packet that
    also names no reviewed head is satisfied by an unbound accepted approval.
    """

    verdict: Literal["approve", "request_changes"]
    commit_sha: str | None


@overload
def decide_approval(
    findings: list[Finding],
    *,
    run_succeeded: bool,
    tier: TrustTier,
    accepted_verdict: AcceptedVerdict | None = None,
    carry_over: ReapprovalSection | None = None,
    merge_group_proof: None = None,
) -> Conclusion: ...


@overload
def decide_approval(
    findings: MergeEvidencePacket,
    *,
    run_succeeded: bool,
    tier: TrustTier,
    accepted_verdict: AcceptedVerdict | None,
    carry_over: ReapprovalSection | None = None,
    merge_group_proof: None = None,
) -> PacketDecision: ...


@overload
def decide_approval(
    findings: None = None,
    *,
    run_succeeded: bool,
    merge_group_proof: list[str],
    tier: TrustTier = "untrusted",
    accepted_verdict: None = None,
    carry_over: None = None,
) -> Conclusion: ...


def decide_approval(
    findings: Union[list[Finding], MergeEvidencePacket, None] = None,  # noqa: UP007
    *,
    run_succeeded: bool,
    tier: TrustTier = "untrusted",
    accepted_verdict: AcceptedVerdict | None = None,
    carry_over: ReapprovalSection | None = None,
    merge_group_proof: list[str] | None = None,
) -> Union[Conclusion, PacketDecision]:  # noqa: UP007
    """Pure structural approval verdict - finding list or merge-evidence packet (D5, D12-D14, #41).

    The approval gate's wire-shape is a pure function of typed findings, the run's
    completion state, the trust tier and — on the packet overload only — the
    accepted terminal verdict. Narrative (``ApprovalRecord.would_approve``,
    ``result.output``, any model prose) is never an input — the agent's
    ``approved`` boolean is recorded separately as ``SelfAssessment`` on the
    packet (W2.1 / #41) and consulted by the trajectory / merge-evidence work,
    not by this gate.

    Two overloads (D5):

    - **Legacy / security-plan Batch D call sites** (positional ``list[Finding]``):
      returns a ``Conclusion`` literal (``"success"`` / ``"failure"`` /
      ``"neutral"``). ``report_status_checks`` consumes this for the
      ``mergecraft-approval`` check-run.
    - **Merge-evidence packet call sites** (positional ``MergeEvidencePacket``):
      returns a :class:`mergecraft.evidence.packet.Decision` row with
      ``verdict`` / ``reason`` / ``decided_by``. The packet's existing
      ``self_assessment`` row is **advisory only**, and any explicit
      ``Decision`` row the packet already carries is **ignored**: the verdict
      is always recomputed by the same monotone blocker logic against attested
      findings (change-scoped rows from ``packet.findings`` plus run-health rows
      for attestation only) and the result is wrapped in a :class:`Decision`
      (D9 / LR-1 — forged or permissive rows are never trusted).

    The decision is monotone in blockers:

    - Any ``Critical`` or ``Major`` finding ⇒ ``"failure"`` regardless of run
      state or tier. The narrative cannot outvote a blocker.
    - ``run_succeeded=False`` ⇒ ``"neutral"``. A crashed / timed-out run must
      not propagate a permissive outcome; the hardened enforce step blocks on
      ``neutral`` (W8.4 / D13). D3/W5.2 — every ``RunOutcome`` value except
      ``passed`` (``failed``, ``inconclusive``, ``infra_error``,
      ``timed_out``, ``configuration_error``) maps to ``run_succeeded=False``
      here via ``mergecraft.run_outcome.run_succeeded_for_outcome``; this
      function's monotone-in-blockers contract is unchanged; a caller with a
      typed ``RunOutcome`` simply derives the boolean before calling in.
    - ``tier="untrusted"`` ⇒ never ``"success"``. The gate is inert for fork PRs
      and ``pull_request_target`` regardless of ``prApproveEnabled`` and the
      agent's ``approved=True`` (D14). With no blockers the conclusion is
      ``"neutral"``; with a blocker the prior rule wins and yields ``"failure"``.
    - Otherwise (``tier="trusted"`` + ``run_succeeded=True`` + no blockers):
      ``"success"`` when the finding list contains at least one finding
      (attested structural evidence the review ran) **and** an accepted
      ``approve`` is bound to the packet's reviewed commit, ``"neutral"`` when
      either is missing (the run completed without findings to attest to, or
      with no verdict anybody accepted for this commit).
      The packet overload adds one more attestation (#1072): a validated
      terminal ``approve`` plus observed ``trajectory.read_coverage`` attest
      a clean review even with zero typed findings, yielding ``"success"`` —
      still subject to the accepted-verdict binding. The legacy list-only
      overload has no attestation metadata and keeps the empty-list
      ``"neutral"`` behaviour; it is the structural findings conclusion used
      by eval replay and is never a run path.

    #41 hard rule, enforced here: when the recorded self-assessment is the only
    positive signal, the verdict is **not** ``auto_merge``. With no findings,
    no passing deterministic checks, ``run_succeeded=True``, and ``tier="trusted"``
    the legacy path yields ``"neutral"``; the packet overload maps that to a
    ``Decision`` whose ``verdict`` is ``"neutral"``. A caller that needs the
    W9 closed-action vocabulary can then derive ``auto_merge`` only after
    further positive evidence (blast-radius lane, trajectory clean, …).

    A merge-group proof uses the third overload: ``merge_group_proof`` is the
    source-approval list :func:`mergecraft.merge_queue.prove_merge_group`
    returns. The verdict is ``success`` only when the proof holds and the run
    succeeded, and ``failure`` otherwise. A re-approval skip passes its
    :class:`ReapprovalSection` as ``carry_over``; the carry-over conditions live
    here so no other module writes an approval ``success``.

    The function is pure: no I/O, no logging, no module state. The merge-evidence
    plan's W2 (#41) and W9 (#46) call this function without re-shaping; the
    signature is the contract.
    """
    if merge_group_proof is not None:
        return _decide_merge_group_approval(
            merge_group_proof,
            run_succeeded=run_succeeded,
        )
    if findings is None:
        msg = "decide_approval requires findings, a packet or a merge_group_proof"
        raise TypeError(msg)
    if isinstance(findings, MergeEvidencePacket):
        return _decide_approval_from_packet(
            findings,
            run_succeeded=run_succeeded,
            tier=tier,
            accepted_verdict=accepted_verdict,
            carry_over=carry_over,
        )
    return _decide_approval_from_findings(findings, run_succeeded=run_succeeded, tier=tier)


def _decide_merge_group_approval(
    proof: list[str],
    *,
    run_succeeded: bool,
) -> Conclusion:
    """Merge-group approval: ``success`` only for a proven, completed queue layer."""
    if not run_succeeded or not proof:
        return "failure"
    return "success"


def _decide_approval_from_findings(
    findings: list[Finding],
    *,
    run_succeeded: bool,
    tier: TrustTier,
) -> Conclusion:
    """Legacy structural approval conclusion — typed findings input (D12, D13, D14)."""
    if _has_blocker(findings):
        return "failure"
    if not run_succeeded:
        return "neutral"
    if tier == "untrusted":
        return "neutral"
    if not _review_attesting_findings(findings):
        return "neutral"
    return "success"


def _decide_approval_from_packet(
    packet: MergeEvidencePacket,
    *,
    run_succeeded: bool,
    tier: TrustTier,
    accepted_verdict: AcceptedVerdict | None,
    carry_over: ReapprovalSection | None = None,
) -> PacketDecision:
    """Packet-aware structural approval decision (#41, W2.2, W2.3).

    Returns a :class:`mergecraft.evidence.packet.Decision` row. Any
    ``decision`` row the packet already carries is ignored: the legacy blocker
    logic always runs against :func:`_packet_attested_findings` (change-scoped
    rows block; ``run_health`` rows attest only per D2), with ``run_succeeded``
    and ``tier`` applied, and the ``Conclusion`` literal is wrapped in a
    ``Decision`` with a stable ``decided_by`` and a reason that names the
    signal the verdict came from.

    ``success`` additionally requires an accepted ``approve`` bound to the
    packet's reviewed commit: a hypothesis with no accepted verdict, or one
    recorded for another commit or attempt, is capped at ``neutral``. A blocker
    stays ``failure``.

    The function is pure: no I/O, no logging, no module state.
    """
    # The gate is the single authority for the decision, so a ``decision`` row
    # already on the packet is never an input: it is recomputed from the typed
    # findings, the run state and the tier every time (D9 / D13 / D14).
    conclusion = _decide_approval_from_findings(
        _packet_attested_findings(packet), run_succeeded=run_succeeded, tier=tier
    )
    # #1072 — a clean review's attestation is its validated terminal ``approve``
    # plus observed read coverage, not a non-empty findings list. When the
    # legacy conclusion is ``neutral`` only because the (blocker-free) finding
    # list is empty — the run succeeded, the tier is trusted, and a blocker
    # would already have yielded ``failure`` — terminal attestation upgrades it
    # to ``success``. The guard list restates the legacy preconditions rather
    # than inferring them from ``conclusion`` so the upgrade never silently
    # widens past a failed run or an untrusted tier (D13 / D14).
    if (
        conclusion == "neutral"
        and run_succeeded
        and tier == "trusted"
        and not _packet_has_blockers(packet)
        and _packet_terminal_attestation(packet)
    ):
        conclusion = "success"
    # An approval is a verdict a reviewer accepted for *this* commit. A
    # structural success without that verdict — Plan mode, no mode, an
    # incremental review that only wrote a summary, a shadow-protocol run, or a
    # verdict recorded for another commit or attempt — says the run produced
    # evidence, not that anyone approved. It is capped at ``neutral``; a
    # blocker above already returned ``failure`` and is never softened.
    verdict_accepted = (
        accepted_verdict is not None
        and accepted_verdict.verdict == "approve"
        and accepted_verdict.commit_sha == packet.reviewed_head_sha
    )
    verdict_missing = conclusion == "success" and not verdict_accepted
    if verdict_missing:
        conclusion = "neutral"
    # One-way ratchet (#619): the agent's own terminal ``submit_review_verdict``
    # call can bind the conclusion downward but never up. On PR #619 the
    # reviewing agent's verifier confirmed a blocking security finding and the
    # agent called the terminal tool with ``verdict="request_changes"`` — but
    # the confirmed finding never reached ``packet.findings`` (a separate
    # leak, closed in ``mcp/verdict.py``), so the blocker-only check above saw
    # nothing and returned ``"success"``. This ratchet is the second,
    # independent line of defense: a recorded ``request_changes`` verdict
    # alone is now enough to stop the check-run from reading ``success``,
    # regardless of whether a typed blocker survived into the findings list.
    # ``approve`` stays advisory exactly as before — it is never allowed to
    # raise a conclusion the typed evidence did not itself reach — which is
    # also why this is safe against prompt injection: untrusted PR content
    # can at most talk the agent into a stricter verdict (request_changes),
    # never into upgrading a computed ``neutral``/``failure`` to ``success``.
    if conclusion == "success" and packet.agent_terminal_verdict == "request_changes":
        conclusion = "neutral"
    triage_tier = packet.triage.tier if packet.triage is not None else None
    if triage_tier in {"skip", "lite"} and conclusion == "success":
        # No full review ran (none at all for ``skip``, one capped call for ``lite``), so
        # mergeCraft never grants approval for it; a human does. A ``failure`` is kept.
        lead = (
            "no LLM review ran (triage tier skip)"
            if triage_tier == "skip"
            else "a lite review is one capped LLM call, not a full review (triage tier lite)"
        )
        conclusion = "neutral"
        reason = f"{lead}; approval is left to a human"
    else:
        reason = _packet_decision_reason(
            conclusion, packet, tier=tier, verdict_missing=verdict_missing
        )
    # A successful process or a bound verdict cannot stand in for read evidence.
    # This applies even to a warning-only run. A trusted skip below carries its
    # own prior proof and does not purport to be a fresh review.
    if conclusion == "success" and (gap := fresh_approval_gap(packet.coverage)) is not None:
        conclusion = "neutral"
        reason = f"neutral: missing or incomplete changed-line coverage ({gap})"
    if (
        triage_tier == "skip"
        and carry_over is not None
        and conclusion != "failure"
        and run_succeeded
        and tier == "trusted"
        and packet.reviewed_head_sha == carry_over.head_sha
    ):
        # A re-approval (#1284) reuses a trusted pass on a head whose only PR-authored
        # change since is proven changelog prose. No new finding exists to attest to,
        # so the verdict is the prior one, carried over and stated as such. A
        # ``failure`` (any blocker) is never softened, and an untrusted, crashed or
        # unbound run falls through to the skip clamp above.
        conclusion = "success"
        reason = (
            f"re-approved: the mergeCraft pass on {carry_over.prior_head_sha} "
            f"carries over ({carry_over.prior_url})"
        )
    return PacketDecision(
        verdict=conclusion,
        reason=reason,
        decided_by="mergecraft.agents.gates.decide_approval",
    )


def _packet_decision_reason(
    conclusion: Conclusion,
    packet: MergeEvidencePacket,
    *,
    tier: TrustTier | None = None,
    verdict_missing: bool = False,
) -> str:
    """Render a short, evidence-attributed reason for a packet verdict (#41).

    Keeps the reason deterministic and grounded in what the packet actually
    carries, never in the agent's prose. The string is short — the full
    evidence lives in the packet itself and downstream consumers should
    read it from there.
    """
    if conclusion == "neutral" and tier == "untrusted":
        # #1078 — name the inertness so the fallback chain can skip a rung
        # that can never produce a permissive verdict (D14), instead of
        # spending a whole second review on the same structurally inert run.
        return (
            "neutral: untrusted tier — attestation is inert and a fallback rung "
            "cannot change the verdict"
        )
    if (
        conclusion == "neutral"
        and packet.agent_terminal_verdict == "request_changes"
        and not _packet_has_blockers(packet)
    ):
        # Read before the accepted-verdict branch: a run that requested changes
        # did accept a verdict, so naming one as missing would be false.
        return "neutral: agent terminal verdict request_changes; no structural blocker attested"
    if conclusion == "neutral" and verdict_missing:
        # The structural evidence attested the run but no reviewer accepted a
        # verdict for this commit, so the gate cannot say the change is approved.
        return "neutral: no accepted review verdict for this commit"
    if (
        conclusion == "success"
        and not _packet_attested_findings(packet)
        and _packet_terminal_attestation(packet)
    ):
        # #1072 — the findings list is empty *and* the review is attested by
        # its terminal verdict plus read coverage. Name that attestation so a
        # reader never mistakes the clean result for missing evidence. This
        # branch precedes the self_assessment line: the advisory row is never
        # the basis for the verdict, so it is never named as one.
        return f"{conclusion}: review attested by terminal verdict and read coverage; no findings"
    if packet.self_assessment is not None and packet.self_assessment.approved:
        # The agent said approved; the structural verdict is whatever the
        # evidence proved. Surface both so a human reader can see the
        # disagreement explicitly.
        return (
            f"{conclusion}: structural evidence — agent's self_assessment.approved=true "
            "is advisory only and did not override the verdict"
        )
    if not _packet_attested_findings(packet):
        return f"{conclusion}: no typed findings to attest to the review"
    return f"{conclusion}: derived from typed findings and run state"


def approval_decision_inputs(
    findings: list[Finding],
    *,
    run_succeeded: bool,
    tier: TrustTier,
) -> dict[str, object]:
    """Return the decision inputs so the check-run summary is reconstructible (#75 proposal item 4).

    Lightweight, dict-only payload — the full evidence packet lives in
    ``src/mergecraft/evidence/packet.py`` (merge-evidence plan's W1). This
    helper exists so the check-run summary lists severities / count / run state /
    tier alongside the conclusion, and a downstream consumer can reproduce the
    ``decide_approval`` decision from the stored summary without re-running the
    analysis path.
    """
    change_findings = [f for f in findings if f.scope != "run"]
    run_findings = [f for f in findings if f.scope == "run"]
    severities = sorted({f.severity for f in findings})
    return {
        "findings_count": len(findings),
        "change_findings_count": len(change_findings),
        "run_findings_count": len(run_findings),
        "severities": severities,
        "has_blocker": _has_blocker(findings),
        "run_succeeded": run_succeeded,
        "tier": tier,
    }


def decision_summary_lines(inputs: dict[str, object]) -> list[str]:
    """Render ``approval_decision_inputs`` as human-readable check-run summary lines (W8.6)."""
    change_count_raw = inputs.get("change_findings_count", inputs.get("findings_count", 0))
    run_count_raw = inputs.get("run_findings_count", 0)
    change_count = int(change_count_raw) if isinstance(change_count_raw, (int, float)) else 0
    run_count = int(run_count_raw) if isinstance(run_count_raw, (int, float)) else 0
    tier_raw = inputs.get("tier", "trusted")
    tier = str(tier_raw) if tier_raw is not None else "trusted"
    run_succeeded = bool(inputs.get("run_succeeded"))
    has_blocker = bool(inputs.get("has_blocker"))
    return [
        f"- Change findings: {change_count}",
        f"- Run-health findings: {run_count}",
        f"- Run succeeded: {run_succeeded}",
        f"- Trust tier: {tier}",
        f"- Has blocker: {has_blocker}",
    ]


def log_decision(
    findings: list[Finding],
    *,
    run_succeeded: bool,
    tier: TrustTier,
    conclusion: Conclusion,
) -> None:
    """Log the structural approval decision at info level. Kept separate from
    ``decide_approval`` so the pure function stays side-effect-free."""
    inputs = approval_decision_inputs(findings, run_succeeded=run_succeeded, tier=tier)
    logger.info(
        "approval decision: {} (findings={}, severities={}, run_succeeded={}, tier={})",
        conclusion,
        inputs["findings_count"],
        inputs["severities"],
        run_succeeded,
        tier,
    )


# ── gate-action map (W9.1, #46) ──────────────────────────────────────────────
#
# The thermostat replaces "verdict was typed, now what?" with a closed
# action vocabulary. ``decide_action`` consumes a packet — never re-derives
# evidence — and returns a named action from the seven-value vocabulary.
# It is pure: no I/O, no logging, no module state. The function is the
# single decision point for #46; the run_packet I/O shell is the only
# caller that *applies* the action (enforce mode), and the shadow
# recorder is the only caller that *records* it (shadow mode).


def _has_changed_unread_file(packet: MergeEvidencePacket) -> bool:
    """A trajectory finding flagged a file modified but never read."""
    return any(
        finding.rule_id == "changed-unread-file" for finding in _packet_attested_findings(packet)
    )


def _has_tool_loop(packet: MergeEvidencePacket) -> bool:
    """A trajectory finding flagged a repeated call loop."""
    return any(
        finding.rule_id == "repeated-tool-loop" for finding in _packet_attested_findings(packet)
    )


def _is_high_risk_migration(packet: MergeEvidencePacket) -> bool:
    """A packet whose blast radius lane is ``high`` and is migration-driven."""
    lane = packet.blast_radius.lane if packet.blast_radius else None
    categories = list(packet.blast_radius.categories) if packet.blast_radius else []
    # The plan's example policy is "high-risk migration" — a high-blast
    # radius *with* a migration category. A high-blast radius that is
    # only auth/security/payment would not be a "migration" per the
    # example text, even though it is still "forbidden" by the lane.
    return lane == "high" and "migrations" in categories


def _blast_radius_had_inputs(packet: MergeEvidencePacket) -> bool:
    """Whether the packet's blast-radius lane was measured from real inputs (#1056).

    Unknown is never green: a lane only counts toward ``auto_merge`` when the
    classification had inputs — changed paths on the packet and no
    ``signal_missing`` category. A hand-built or stale packet that claims a
    lane with nothing measured never reaches a merge-shaped rule.

    A packet that carries a checklist (schema ``1.18.0`` and later) must also
    have its ``inputs`` gate ``True``: ``False`` or ``None`` (not measured) is
    refused. An empty checklist is a packet written before the field existed,
    and keeps the category check alone.
    """
    blast_radius = packet.blast_radius
    if blast_radius is None or not packet.files_changed:
        return False
    if SIGNAL_MISSING_CATEGORY in blast_radius.categories:
        return False
    if not blast_radius.checklist:
        return True
    return any(gate.gate == "inputs" and gate.passed is True for gate in blast_radius.checklist)


def _checklist_all_passed(packet: MergeEvidencePacket) -> bool:
    """Whether every checklist gate passed (``True``); vacuously true for no checklist.

    An empty checklist is a packet written before the field existed (schema
    ``1.17.0``) and keeps the legacy route.
    """
    blast_radius = packet.blast_radius
    if blast_radius is None:
        return False
    return all(gate.passed is True for gate in blast_radius.checklist)


def _checklist_complete(packet: MergeEvidencePacket) -> bool:
    """Whether a checklist lists every gate in ``GATE_ORDER``; vacuously true for none.

    A classification that skipped a gate (a library caller that supplied no
    ``scope`` signal, or a packet written before the gate existed) never takes
    an approval route (#1056 part 3). An empty checklist is a packet written
    before the field existed (schema ``1.17.0``) and keeps the legacy route.
    """
    blast_radius = packet.blast_radius
    if blast_radius is None:
        return False
    if not blast_radius.checklist:
        return True
    return set(GATE_ORDER) <= {gate.gate for gate in blast_radius.checklist}


def _checklist_all_measured(packet: MergeEvidencePacket) -> bool:
    """Whether no checklist gate is ``None`` (not measured); a ``False`` gate is measured.

    Unknown is never green (#1056): ``clean_pass`` accepts a measured failure
    (every real ``medium`` lane has one) but never an unmeasured gate.
    """
    blast_radius = packet.blast_radius
    if blast_radius is None:
        return False
    return all(gate.passed is not None for gate in blast_radius.checklist)


def _is_low_risk_passing(packet: MergeEvidencePacket) -> bool:
    """True only for a blocker-free low-risk PR with an explicit positive verdict.

    Requires no *blocking* finding, a ``blast_radius.lane`` of ``low`` measured from
    real inputs (``_blast_radius_had_inputs``, #1056), and a trusted ``Decision`` row
    whose ``verdict`` is ``success``. A missing
    decision, forged ``decided_by``, ``neutral``, or ``failure`` verdict never
    satisfies this predicate — the structural approval gate must have attested
    success before ``auto_merge`` is eligible (D7 / MCB-15).

    It reads *blockers*, not emptiness, and that is load-bearing.
    ``_decide_approval_from_findings`` returns ``"neutral"`` for an empty
    finding list and ``"success"`` only for a non-empty one, because a
    non-empty list is the attestation that the review actually ran (the
    packet path adds terminal verdict + read coverage as a second
    attestation form — #1072). Requiring zero findings here therefore
    contradicted the verdict it also requires, and no packet built by
    ``build_run_packet`` could satisfy both — the ``low_risk_passing`` row
    was unreachable in production. Blocker-freedom is the condition that
    was meant: two ``Minor`` findings on a low-risk diff are still a clean
    low-risk PR, and ``_trusted_positive_decision`` already re-checks
    blockers, so this cannot widen past the gate's own verdict.

    When the packet carries a checklist, every gate must be ``True``: a
    ``low`` lane beside a gate that failed or was not measured is
    inconsistent, so it never takes the auto-merge route (#1056). The checklist
    must also list every gate in ``GATE_ORDER`` (``_checklist_complete``).
    """
    if _packet_has_blockers(packet):
        return False
    if not packet.blast_radius:
        return False
    if packet.blast_radius.lane != "low":
        return False
    if not _blast_radius_had_inputs(packet):
        return False
    if not _checklist_all_passed(packet):
        return False
    if not _checklist_complete(packet):
        return False
    return _trusted_positive_decision(packet)


def _is_clean_pass(packet: MergeEvidencePacket) -> bool:
    """True for a blocker-free packet with a trusted success verdict, any lane (#1076).

    ``low_risk_passing`` gates on ``lane == "low"``, so a clean packet on a
    ``medium`` lane used to match no named rule and fall into the
    ``schema_failure`` catch-all — a block label on a structurally complete
    packet. This rule is the lane-independent sibling: the trusted
    ``Decision`` row already proves the structural gate attested success
    (run succeeded, trusted tier, no blockers, findings or terminal
    attestation present — see ``decide_approval``), so the packet routes to
    the merge-shaped action. Two vetoes are kept explicit:

    - the blast-radius lane's own ``auto_merge_lane == "forbidden"`` (every
      ``high`` lane, per ``docs/blast-radius.md``) is respected — a clean
      high-lane packet escalates for a human instead of merging;
    - a missing ``blast_radius`` is an *unknown* lane, and unknown is never
      green (#1056) — it escalates too, as does a ``blast_radius`` that had no
      inputs (``_blast_radius_had_inputs``) or any checklist gate that was
      not measured (``None``). A ``False`` gate is a measured failure and is
      accepted on a ``medium`` lane: every real ``medium`` lane carries one.
      A ``low`` lane with any gate not ``True`` is inconsistent and is refused,
      and a checklist missing any gate of ``GATE_ORDER`` is refused too.

    Ordering: after the finding-driven rules so ``has_blockers`` /
    ``changed-unread-file`` / ``tool_loop`` keep winning when their findings
    coexist with a success verdict, and after ``high_risk_migration`` so a
    high-lane migration still asks for a human.
    """
    if packet.blast_radius is None:
        return False
    if packet.blast_radius.auto_merge_lane == "forbidden":
        return False
    if not _blast_radius_had_inputs(packet):
        return False
    if not _checklist_all_measured(packet):
        return False
    if not _checklist_complete(packet):
        return False
    if packet.blast_radius.lane == "low" and not _checklist_all_passed(packet):
        return False
    return _trusted_positive_decision(packet)


def _has_structural_evidence(packet: MergeEvidencePacket) -> bool:
    """True when the packet carries any section the gate routes on (#1076).

    ``schema_failure`` is reserved for a packet whose evidence is
    structurally absent: no decision row, no attested findings, no blast
    radius, no trajectory. A parsed, validated packet carrying any of these
    is complete — when no named rule matches it (a ``neutral`` verdict from
    an untrusted tier or failed run, nothing attested, or an attested clean
    packet on an auto-merge-forbidden lane) the honest label is
    ``needs_human_review``, never a schema failure: the packet is complete,
    the gate simply has no automated route for it, and unknown is never
    green (#1056).
    """
    return (
        packet.decision is not None
        or bool(_packet_attested_findings(packet))
        or packet.blast_radius is not None
        or packet.trajectory is not None
    )


# Ordered ``(predicate, rule_id, action)`` rows; first match wins.
# Keys and actions come from ``NAMED_GATE_POLICY_ROWS`` so
# ``DEFAULT_GATE_POLICIES`` cannot drift from this table.
# Catch-all ``schema_failure`` is not listed (see ``select_rule_id``).
# Tests pin ``has_blockers`` before ``changed-unread-file`` / ``tool_loop``,
# and the #1076 rows (``clean_pass``, ``needs_human_review``) last.
_PREDICATE_BY_RULE: Final[dict[str, Callable[[MergeEvidencePacket], bool]]] = {
    "high_risk_migration": _is_high_risk_migration,
    "low_risk_passing": _is_low_risk_passing,
    "has_blockers": _packet_has_blockers,
    "changed-unread-file": _has_changed_unread_file,
    "tool_loop": _has_tool_loop,
    "clean_pass": _is_clean_pass,
    "needs_human_review": _has_structural_evidence,
}
_RULE_PREDICATES: Final[
    tuple[tuple[Callable[[MergeEvidencePacket], bool], str, GateAction], ...]
] = tuple(
    (_PREDICATE_BY_RULE[rule_id], rule_id, action) for rule_id, action in NAMED_GATE_POLICY_ROWS
)


def select_rule_id(packet: MergeEvidencePacket) -> str:
    """Pick the rule key the policy engine should consult for ``packet``.

    Pure: returns the rule id that matches the most specific signal on
    the packet. ``"schema_failure"`` is the catch-all — after the #1076
    re-scope it fires only when the packet's evidence is structurally
    absent (no decision, findings, blast radius, or trajectory). A complete
    packet that matches no named rule lands on ``needs_human_review``, the
    last named row, instead.
    """
    for predicate, rule_id, _action in _RULE_PREDICATES:
        if predicate(packet):
            return rule_id
    # Catch-all only — do not also list ``schema_failure`` in the table;
    # that entry never changed the outcome.
    return "schema_failure"


def _validate_policy(policy: GateActionPolicy) -> None:
    """Reject policies whose values are outside the closed action vocabulary.

    A mis-spelled override (``"BANHAMMER"``) must not silently widen the
    gate. The validator runs once per ``decide_action`` call; the cost
    is small and the safety is the whole point of the closed vocabulary.
    """
    for rule_id, action in policy.items():
        if not isinstance(action, GateAction):
            msg = (
                f"gate policy {rule_id!r} maps to {action!r}, which is outside the closed "
                f"action vocabulary {sorted(a.value for a in GateAction)}"
            )
            raise ValueError(msg)


def decide_action(
    packet: MergeEvidencePacket,
    *,
    policy: GateActionPolicy | None = None,
    mode: str = "shadow",
) -> GateAction:
    """Map a packet to one named action from the closed vocabulary (#46, W9.1).

    Pure. The function consumes the packet's evidence — never re-derives
    it — and returns a :class:`GateAction` from the seven-value
    vocabulary. The first step is consulting the policy map; the second
    is selecting the rule key the packet matches. Both are deterministic.

    The eight named policies ``DEFAULT_GATE_POLICIES`` ships are
    ``schema_failure``, ``changed-unread-file``, ``has_blockers``,
    ``low_risk_passing``, ``tool_loop``, ``high_risk_migration``,
    ``clean_pass``, and ``needs_human_review``: a schema failure blocks, a
    changed-unread-file asks for changes, blockers request changes, a
    low-risk passing change merges, a tool-loop asks for more tests, a
    high-risk migration asks for human review, a clean attested pass on any
    auto-merge-eligible lane merges (#1076), and a complete packet with no
    automated route asks for a human (#1056: unknown is never green).
    Repositories override the mapping at the call site: the override is
    merged on top of the defaults and any value outside the closed
    vocabulary is rejected.

    ``mode`` is not consulted by this function — it is recorded on
    the resulting ``Decision`` row by the I/O shell. The gate's
    behaviour is the same in both modes; the *application* of the
    decision is what ``shadow`` / ``enforce`` controls.
    """
    chosen = policy if policy is not None else DEFAULT_GATE_POLICIES
    _validate_policy(chosen)
    rule_id = select_rule_id(packet)
    action = chosen.get(rule_id)
    if action is None:
        # Surface the gap explicitly rather than fall back to a default
        # — a policy that omits a rule the runner may reach is a policy
        # bug, not a runtime decision.
        msg = f"gate policy is missing the rule {rule_id!r} for this packet"
        raise KeyError(msg)
    # ``mode`` is consulted for shape only; the function's behaviour is
    # the same in both modes. The unused-variable guard here keeps the
    # typed signature honest.
    if mode not in {"shadow", "enforce"}:
        msg = f"unknown gate mode {mode!r} (expected 'shadow' or 'enforce')"
        raise ValueError(msg)
    return action


__all__ = [
    "BLOCKING_SEVERITIES",
    "GateAction",
    "approval_decision_inputs",
    "blocking_findings",
    "build_claude_native_fs_denies",
    "build_opencode_native_fs_permission",
    "decide_action",
    "decide_approval",
    "decision_summary_lines",
    "has_failed_required_static_check",
    "log_decision",
    "select_rule_id",
    "subagent_denied_tool_names",
]
