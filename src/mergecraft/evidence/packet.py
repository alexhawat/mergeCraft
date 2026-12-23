"""Merge Evidence Packet — the versioned, structured artifact emitted by every run (#47).

The packet composes the existing ``Finding`` model (D3) and is built from the
sources enumerated in the W0.5 mechanical-evidence inventory — analyzer
findings, deterministic checks, CI check outcomes, and agent metadata. It is
**not** a second finding model and contains **no** hand-written JSON Schema:
the schema is derived from the Pydantic models here, mirroring the precedent
in ``mergecraft.analyzers.finding.findings_output_schema`` (D3, D7).

W1 shipped the schema, the assembly, and the emitter. W2 (#41) splits the
recorded ``self_assessment`` from the computed ``decision`` verdict — the
agent's ``approved`` boolean is now carried as a dedicated ``SelfAssessment``
row alongside the ``Decision`` so the two signals are independently
inspectable and the verdict is never a function of the agent's prose alone.
W12 (#44) wires the Failure Memory and Eval Bank into the ``evals`` section:
a list of :class:`mergecraft.evals.eval_metadata.EvalMetadata` rows (lightweight
summaries; the full case lives under ``evals/cases/``).

Batches B / C extend the nullable-until-later sections (blast radius,
trajectory). W9 (#46) fills the thermostat's action vocabulary on the
``decision`` row.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.fields import FieldInfo

from mergecraft.analyzers.dispositions import (  # noqa: TC001 — pydantic field types
    DispositionCounts,
    DispositionEntry,
    SuppressionAuditRow,
)
from mergecraft.analyzers.finding import (
    Finding,  # noqa: TC001 — Pydantic resolves model fields at runtime
)
from mergecraft.classify import BlastRadiusClassification  # noqa: TC001
from mergecraft.evals.eval_metadata import (
    EvalMetadata,  # noqa: TC001 — Pydantic resolves model fields at runtime
)
from mergecraft.evidence.trajectory import (
    TrajectoryRecord,  # noqa: TC001 — Pydantic resolves model fields at runtime
)
from mergecraft.merge_attention.types import MergeAttentionSection  # noqa: TC001

# D7 — the packet is versioned from day one. Any field-level change (additive
# or otherwise) that is not accompanied by a bump of this literal must fail
# ``test_packet_schema_version_is_pinned`` at the gate. Bumps are mandatory,
# not optional.
#
# Version history:
# - 1.0.0 — W1 initial schema (#47)
# - 1.1.0 — W2 (#41) adds the ``self_assessment`` section as a sibling of
#   ``decision``. Additive (minor bump); the verdict function reads the
#   ``self_assessment`` field but the wire shape is backwards-compatible.
# - 1.2.0 — W5 (#42) replaces the untyped ``blast_radius`` placeholder with
#   ``BlastRadiusClassification``. The section remains optional, but populated
#   packets now carry a validated lane, reason, next action, and lane policy.
# - 1.3.0 — W12 (#44) promotes the ``evals`` section from ``dict[str, Any]``
#   to ``list[EvalMetadata]``. Additive (minor bump); a packet that
#   previously set ``evals`` to ``None`` continues to validate, and a
#   packet that previously set it to a dict is no longer wire-compatible
#   — no live consumer reads the legacy dict shape today, so the bump is
#   safe.
# - 1.4.0 — W7 (#43) fills the ``trajectory`` section. The shape is still
#   optional; the previous version permitted a dict of any shape, this
#   version asserts the typed ``TrajectoryRecord`` schema. The on-the-wire
#   JSON is unchanged because ``TrajectoryRecord`` was the implicit shape
#   the Batch C code already serialised; the field type is what moves.
# - 1.5.0 — W9 (#46) extends the ``decision`` row with a typed
#   ``action`` field (closed action vocabulary) and a ``decided_by_action``
#   attribution. The optional ``numeric_score`` field is intentionally
#   **absent** — a numeric score must never appear without findings and a
#   decision beside it (#46 "not a dashboard" criterion).
# - 1.6.0 — production-readiness W10 (#20) adds requested/executed model,
#   provider, and fallback index/occurrence fields on ``AgentMetadata`` so
#   every packet proves which model actually ran (not opt-in tracing only).
# - 1.7.0 — S5 (#145) adds the ``mode_prompt_versions`` section: one row per
#   mode that ran, carrying the mode name and its prompt version. Additive
#   (minor bump) — a packet that previously omitted the field still
#   validates, and the section's ``None`` default keeps it forward-
#   compatible with consumers that do not yet read it.
# - 1.8.0 — W5 (review convergence) records ``dispatched_lens_ids`` on
#   ``AgentMetadata`` so each run's evidence names which lenses actually
#   executed (RC7).
# - 1.9.0 — ``Decision.verdict`` is the GitHub check-run conclusion
#   (``success`` / ``failure`` / ``neutral``). Gate actions such as
#   ``block`` live on ``action``, not ``verdict``.
# - 1.10.0 — gate predicates consult the attached ``decision`` row before
#   ``decide_action`` runs; untrusted ``decided_by`` values are refused and
#   a missing or non-success verdict can no longer satisfy ``auto_merge``
#   (MCB-15 / D7 / D9).
# - 1.11.0 — W7 (plan 12) adds ``run_health``: run-scoped findings and their
#   advisory conclusion, partitioned out of the top-level ``findings`` list.
# - 1.12.0 — #619 adds ``agent_terminal_verdict``: the ``verdict`` value the
#   agent recorded via ``submit_review_verdict``, carried onto the packet so
#   ``decide_approval`` can apply the one-way ratchet (a ``request_changes``
#   terminal verdict can bind the structural conclusion downward, never up).
#   Optional and defaults to ``None`` — a packet built before this version
#   still validates.
# - 1.13.0 — run-bound review identity: ``reviewed_head_sha`` is the PR head the
#   trusted self-review run checked out, and ``progress_comment_id`` is the
#   sticky comment id that run owns. Both are written by the orchestrator from
#   the run's own checkout and sticky state — never agent-controlled — and
#   default to ``None``, so a packet built before this version still validates.
# - 1.14.0 — adds the optional ``analyzers`` section: where the analyzer settings
#   were resolved from (``resolved_from``) and the analyzer disposition ledger — one
#   terminal disposition per raw analyzer hit, per-stage counts, the persisted
#   baseline-suppression audit rows, and any orphaned hit ids. Additive; ``None``
#   for a run that executed no analyzer.
# - 1.15.0 — adds the optional ``run_metrics`` section (slice 7): tool-call count,
#   read-call count/turns, distinct files read, diff line counts, elapsed by
#   phase, and the last idle-watchdog diagnostic. Measurement only — it never
#   feeds a gate. Additive; ``None`` on packets built before this version.
# - 1.16.0 — #1073 adds ``"refused"`` to the trajectory ``failure_class``
#   vocabulary: a guard (allowlist, path confinement, config-flag, mode) that
#   stops a tool call before it runs is stamped from the typed
#   ``ToolRefusedError`` at the ``mcp/shared.py::execute`` seam, so the call
#   records ``ok=False`` instead of a phantom ``ok=True, error=null``.
#   Additive — a packet written before the value existed never carries it.
# - 1.17.0 — adds the optional ``coverage`` section: how many changed hunks and
#   lines reached the reviewer, which did not and why, and whether coverage was
#   ``complete`` — written by the orchestrator from the run's own checkout and
#   delivery state, never by an agent. Adds the optional ``triage`` section: the
#   tier (``skip`` / ``full``) the pre-dispatch gate chose, the recognizer behind
#   a skip, why, and the checks a skip relied on. Both default to ``None``, so a
#   packet built before this version still validates.
# - 1.18.0 — #1056 adds ``reasons`` and ``checklist`` to ``blast_radius``: coded
#   lane reasons (a stable dotted ``code``, the ``lane`` it forces after overrides
#   and the small isolated-source carve-out, a ``message``) and the fixed-order
#   gates whose ``passed`` is ``true`` / ``false`` / ``null`` (not measured).
#   Both default to an empty list, so a packet built before this version still
#   validates.
# - 1.19.0 — the ``triage`` section gains the ``lite`` tier (one capped LLM call)
#   and its accounting: ``token_cap`` (the configured cap), ``tokens_used`` (the
#   provider's reported usage, or an estimate), ``usage_estimated``, ``cap_hit``
#   and ``prompt_version``. Additive; every new field has a default, so a packet
#   built before this version still validates.
# - 1.20.0 — #1284 adds ``triage.reapproval``: when a trusted prior mergeCraft pass
#   carried over to a new head whose only PR-authored change is changelog prose, the
#   prior review link, the compared SHAs, the qualifying, preserved and inherited
#   paths, and the work that was skipped. Additive; ``None`` everywhere else.
# - 1.21.0 — #1381 adds optional run identity and recorded reviewer cost
#   with coverage and qualifiers. These measurements do not feed the gate.
# - 1.22.0 — #1517 adds ``coverage.added_lines_total`` and
#   ``coverage.added_lines_read``: the added lines an observed read covered, beside
#   the delivery counts, so "complete" cannot be mistaken for "every line was read".
#   Additive; both default to ``None``. ``run_metrics`` also records what the
#   verdict pre-flights did (#1516): ``coverage_preflight_refusals``,
#   ``unread_added_lines_at_first_verdict`` and ``depth_preflight_refused``.
# - 1.23.0 — #1609 adds optional ``merge_attention``: human-attention grade only;
#   it never feeds ``decide_approval``. Additive; defaults to ``None``.
# - 1.24.0 — #1623 adds ``draft_notes``: the reviewer's own claims from a review
#   that ended without a result (no recorded verdict, no review it published, no
#   structured output). They are partitioned out of ``findings`` at assembly, the
#   way run-scoped rows go to ``run_health``, so no gate, count or record reads a
#   claim from an unfinished review as a finding. Additive; defaults to ``[]``.
# - 1.25.0 — ``coverage.hunks_credited`` and ``coverage.credited_pulls``: on a promotion,
#   the hunks no read covered but a trusted review of the pull request that brought them
#   did (``review.promotionCredit``). Additive; default to ``0`` and ``[]``.
PACKET_SCHEMA_VERSION = "1.25.0"


class _PinnedRequiredFieldInfo(FieldInfo):  # type: ignore[misc]  # — FieldInfo.__init_subclass__ is not typed in pydantic stubs; subclassing is intentional
    """``FieldInfo`` whose ``default`` advertises the pinned version while the
    validator still treats the field as required.

    Pydantic v2 binds ``is_required()`` to ``default is PydanticUndefined``
    AND ``default_factory is None`` (see ``pydantic/fields.py``). The WA-T.3
    test pair asserts both ``is_required() is True`` (the field is required
    at validation) and ``fields["schema_version"].default == pinned`` (the
    pinned literal is discoverable on the field). A plain
    ``Field(default=...)`` is mutually exclusive with ``is_required() is
    True``; subclassing FieldInfo and pinning ``is_required()`` to True is
    the minimal way to satisfy both ends of that contract without
    duplicating the pinned literal.
    """

    def is_required(self) -> bool:
        return True


def _pinned_version_field() -> FieldInfo:
    """Return the ``FieldInfo`` carrying the pinned ``schema_version`` literal."""
    return _PinnedRequiredFieldInfo(default=PACKET_SCHEMA_VERSION)


class AgentMetadata(BaseModel):
    """Identifies the agent that produced the run.

    The carrying fields (``id``, ``version``, ``model``) are the minimum the
    packet needs to attribute findings and reproduce a run. W10 (#20) adds
    requested/executed/provider/fallback fields so operators can pin the
    reviewer model and prove which slug actually ran — always present on
    emitted packets, not only via opt-in tracing.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    version: str
    model: str
    # Additive defaults keep pre-1.6.0 constructors / fixtures valid while
    # ``build_packet`` / ``emit_run_packet`` always populate them.
    requested_model: str = ""
    executed_model: str = ""
    provider: str = ""
    fallback_index: int = 0
    fallback_occurred: bool = False
    # RC7 — lens ids actually dispatched this run (recommended set may differ).
    dispatched_lens_ids: list[str] = Field(default_factory=list)


class DeterministicCheck(BaseModel):
    """One decomposable mechanical check that ran (or was skipped) for the PR."""

    model_config = ConfigDict(extra="forbid")

    name: str
    status: str
    command: str


class Decision(BaseModel):
    """The evidence verdict (W2 surface; nullable in W1).

    W1 ships the shape so the packet round-trips end-to-end. W2 populates this
    from ``decide_approval()`` (D5). W9 (#46) fills ``action`` with the
    closed action vocabulary: ``auto_merge`` / ``block`` / ``request_changes``
    / ``require_human_review`` / ``require_more_tests`` / ``quarantine`` /
    ``escalate``. ``action`` is the structural successor to the legacy
    ``verdict`` string — every outcome now maps to a *named* action, never
    to a number.

    The Decision row is the *authoritative* verdict: when ``decide_approval()``
    is asked to consume a packet, an explicit ``Decision.verdict`` wins over
    every other signal — including the agent's recorded self-assessment. That
    is the #41 hard rule: the agent's prose cannot outvote the structural
    evidence verdict.

    ``action`` is a sibling of ``verdict`` and never derived from it. A
    packet produced before W9 carries a ``Decision`` without ``action``; the
    typed schema accepts both, and a downstream reader can read whichever
    field is populated. ``mode`` is the mode (``shadow`` / ``enforce``) the
    decision was rendered in. ``shadow`` records the prediction; ``enforce``
    applies the action as a gate.
    """

    model_config = ConfigDict(extra="forbid")

    verdict: Literal["success", "failure", "neutral"]
    reason: str
    decided_by: str
    action: str | None = None
    decided_by_action: str | None = None
    mode: str | None = None


class SelfAssessment(BaseModel):
    """The agent's recorded self-assessment — what it *said* (#41).

    Distinct from the evidence verdict. The agent calls
    ``create_pull_request_review(approved=...)`` during the run; that boolean
    is captured here as the agent's own statement about the PR, with the
    reviewed commit SHA so the recording is traceable.

    This row is **advisory**. It is never the sole positive input to a
    decision — when the ``Decision`` field on the same packet is absent and
    the only positive signal is ``self_assessment.approved == True``, the
    decision function refuses ``auto_merge``. The verdict is computed from
    structural evidence (typed findings, deterministic checks, run state,
    trust tier), not from this row.
    """

    model_config = ConfigDict(extra="forbid")

    approved: bool
    sha: str | None = None


class RunHealth(BaseModel):
    """Run-scoped findings and an advisory conclusion (plan 12 W7).

    Change-scoped findings live on ``findings``; trajectory and environment
    observations that never block merge land here instead.
    """

    model_config = ConfigDict(extra="forbid")

    findings: list[Finding]
    conclusion: Literal["clean", "advisory"]


class RunMetrics(BaseModel):
    """How a review spent its time and its reads (slice 7).

    Measurement only: none of these fields feeds a gate or a verdict. They
    exist so the next iteration can tell whether diff-first reads, batched
    tool calls, and the idle watchdog actually changed a run's shape.
    """

    model_config = ConfigDict(extra="forbid")

    tool_calls: int = Field(ge=0)
    read_tool_calls: int = Field(ge=0)
    read_tool_turns: int = Field(ge=0)
    """Runs of consecutive read-intent calls — the cheap batching signal."""
    distinct_files_read: int = Field(ge=0)
    diff_lines: int = Field(ge=0)
    diff_added_lines: int = Field(ge=0)
    diff_deleted_lines: int = Field(ge=0)
    phase_elapsed_s: dict[str, float] = Field(default_factory=dict)
    agent_diagnostic: str | None = None
    recorded_cost_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    cost_availability: Literal["available", "partial", "unavailable"] | None = None
    cost_notes: list[str] = Field(default_factory=list)
    coverage_preflight_refusals: int = Field(default=0, ge=0)
    """How many submissions the diff coverage pre-flight refused."""
    unread_added_lines_at_first_verdict: int | None = Field(default=None, ge=0)
    """Unread added lines at the first refused submission; ``None`` if none was refused."""
    depth_preflight_refused: bool = False
    """Whether the one-time review depth pre-flight refused a submission."""


class ModePromptVersion(BaseModel):
    """Identifies the prompt body that produced a run for one mode (#145).

    A run can carry multiple modes — built-ins, custom, future revisions —
    each with its own content identity. Without this row an archived verdict
    cannot be attributed to the prompt body that produced it, which is the
    same problem ``JudgePin`` solves for the verifier (see
    ``mergecraft.agents.verifier.JudgePin``).
    """

    model_config = ConfigDict(extra="forbid")

    mode_name: str
    prompt_version: str


UncoveredCause = Literal[
    "diff_truncated",
    "no_inline_patch",
    "excluded_generated",
    "not_delivered",
    "not_observed",
]


class UncoveredRange(BaseModel):
    """One changed range (or file) that never reached the reviewer, and why.

    ``start_line`` / ``end_line`` are new-side lines; both are ``0`` when the range is
    unknown — a file GitHub sent line counts for but no patch, or the files beyond the
    files-API page cap.
    """

    model_config = ConfigDict(extra="forbid")

    path: str
    start_line: int
    end_line: int
    cause: UncoveredCause


class CoverageSection(BaseModel):
    """Changed-line coverage: did every changed hunk reach the reviewer?

    ``complete`` ignores ``excluded_generated`` rows (policy exclusions are listed but
    do not count against completeness). ``hunks_total`` counts each unknown-range row as
    one unreviewed hunk. Delivery is what is proven, not comprehension.

    ``added_lines_total`` and ``added_lines_read`` are the other measure: how many
    added lines an observed read actually covered. ``complete`` can be true while
    they differ, because a hunk inside the delivered diff counts as covered once any
    read was observed. They are ``None`` when no read was observed, where the count
    is unknown rather than zero.

    ``hunks_credited`` counts the hunks of a promotion that this run did not read but
    the trusted review of one of ``credited_pulls`` did. They are never part of
    ``hunks_covered``, so a credited hunk cannot be mistaken for one read here.
    """

    model_config = ConfigDict(extra="forbid")

    hunks_total: int
    hunks_covered: int
    lines_total: int
    lines_covered: int
    uncovered: list[UncoveredRange]
    complete: bool
    added_lines_total: int | None = None
    added_lines_read: int | None = None
    hunks_credited: int = 0
    credited_pulls: list[int] = Field(default_factory=list)


class ReapprovalSection(BaseModel):
    """A trusted prior pass that carried over to this head (#1284).

    Written by the orchestrator from the re-approval proof, never by an agent.
    """

    model_config = ConfigDict(extra="forbid")

    prior_url: str
    prior_check_id: int
    prior_head_sha: str
    head_sha: str
    prior_merge_base: str
    merge_base: str
    qualifying_paths: list[str]
    preserved_paths: list[str] = Field(default_factory=list)
    inherited_paths: list[str] = Field(default_factory=list)
    skipped: list[str] = Field(default_factory=list)


class TriageSection(BaseModel):
    """The tier the deterministic pre-dispatch triage chose.

    ``skip`` runs no LLM review; ``lite`` runs one capped LLM call whose cap and usage
    are recorded here; ``full`` is the normal review. Neither ``skip`` nor ``lite``
    ever carries a ``success`` decision of its own; a ``reapproval`` skip carries the
    prior pass it reused, recorded in ``reapproval``.
    """

    model_config = ConfigDict(extra="forbid")

    tier: Literal["skip", "lite", "full"]
    recognizer: str | None = None
    reason: str
    relied_on_checks: list[str] = Field(default_factory=list)
    token_cap: int | None = None
    tokens_used: int | None = None
    usage_estimated: bool = False
    cap_hit: bool = False
    prompt_version: str | None = None
    reapproval: ReapprovalSection | None = None


class DispositionSection(BaseModel):
    """One source's disposition ledger: every raw hit, its terminal fate and why (#941)."""

    model_config = ConfigDict(extra="forbid")

    source: Literal["catalog", "ci_sarif"]
    counts: DispositionCounts
    entries: list[DispositionEntry]
    suppression_audit: list[SuppressionAuditRow] = Field(default_factory=list)
    orphaned_hit_ids: list[str] = Field(default_factory=list)


class AnalyzersEvidence(BaseModel):
    """What the deterministic analyzers did, and under whose settings (#941, #942).

    ``settings_resolved_from`` records where the analyzer settings came from, the same
    way ``TrustPolicy.resolved_from`` is recorded: ``base_snapshot``, ``base_sha``,
    ``run_start_snapshot``, ``defaults`` (a fail-closed fallback, with the reason in
    ``settings_detail``) or ``live_load``.
    """

    model_config = ConfigDict(extra="forbid")

    settings_resolved_from: str | None = None
    settings_detail: str | None = None
    dispositions: list[DispositionSection] = Field(default_factory=list)


class MergeEvidencePacket(BaseModel):
    """The versioned, structured record of one mergeCraft run.

    Top-level required fields are the ones every run can populate today.
    ``blast_radius`` and ``trajectory`` remain nullable until later
    batches land — they are *typed* ``| None`` here, not omitted, so the
    packet's downstream contract is fixed from W1 (D4). The ``evals``
    section is typed ``list[EvalMetadata] | None`` from W12 (#44): each
    row is a lightweight summary of a replay run attached to this
    packet's verdict; the full case continues to live under
    ``evals/cases/<case_id>.md``. ``mode_prompt_versions`` carries the
    S5 (#145) prompt-version rows so an archived verdict can be read
    against the prompt that produced it.
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: str = _pinned_version_field()  # type: ignore[assignment]  # — _pinned_version_field() returns FieldInfo; Pydantic resolves it to str at model-build time
    change_id: str
    agent: AgentMetadata
    files_changed: list[str]
    findings: list[Finding]
    # #1623 — the reviewer's claims from a review that reached no result. Kept
    # for diagnosis only: never an input to ``decide_approval``, a finding count
    # or a fix hand-off. Empty for every run whose review reached a result.
    draft_notes: list[Finding] = Field(default_factory=list)
    run_health: RunHealth | None = None
    deterministic_checks: list[DeterministicCheck]
    self_assessment: SelfAssessment | None = None
    decision: Decision | None = None
    blast_radius: BlastRadiusClassification | None = None
    trajectory: TrajectoryRecord | None = None
    evals: list[EvalMetadata] | None = None
    mode_prompt_versions: list[ModePromptVersion] | None = None
    # #619 — the agent's own terminal ``submit_review_verdict`` call, distinct
    # from ``self_assessment`` (the legacy ``create_pull_request_review``
    # ``approved`` boolean) and from ``decision`` (the structural verdict this
    # field feeds into as a one-way ratchet; see
    # ``mergecraft.agents.gates._decide_approval_from_packet``).
    agent_terminal_verdict: Literal["approve", "request_changes"] | None = None
    # HS8 — the run-bound review identity, written by the orchestrator from the
    # run's own checkout and sticky state, never from an agent. ``reviewed_head_sha``
    # is the PR head this run checked out; ``progress_comment_id`` is the sticky
    # comment id this run owns. Both default to ``None`` so a packet built before
    # the fields existed still validates.
    reviewed_head_sha: str | None = None
    progress_comment_id: int | None = None
    # Changed-line coverage (#940), written by the orchestrator from the run's own
    # checkout and delivery state. ``None`` when the run had no diff to account for.
    coverage: CoverageSection | None = None
    # Deterministic pre-dispatch triage (#890); ``None`` when ``review.fastPath`` is off.
    triage: TriageSection | None = None
    # #941/#942 — analyzer settings provenance and the disposition ledger.
    analyzers: AnalyzersEvidence | None = None
    # Slice 7 — measurement only: tool calls, distinct reads, diff size, and
    # elapsed time by phase. Never an input to ``decide_approval``.
    run_metrics: RunMetrics | None = None
    # Opaque identity for detecting multiple stored copies of one invocation.
    run_id: str | None = None
    # #1609 — merge-attention grade (human heuristic; never a gate input).
    merge_attention: MergeAttentionSection | None = None


__all__ = [
    "PACKET_SCHEMA_VERSION",
    "AgentMetadata",
    "AnalyzersEvidence",
    "CoverageSection",
    "Decision",
    "DeterministicCheck",
    "DispositionSection",
    "MergeEvidencePacket",
    "ModePromptVersion",
    "ReapprovalSection",
    "RunHealth",
    "RunMetrics",
    "SelfAssessment",
    "TriageSection",
    "UncoveredCause",
    "UncoveredRange",
]
