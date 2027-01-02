"""Mutable per-run tool state (ported from toolState.ts)."""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from loguru import logger

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from mergecraft.analyzers.dispositions import DispositionLedger
    from mergecraft.ci.red_green import RedGreenEvidence
    from mergecraft.classify.blast_radius import BlastRadiusClassification, RuleSet
    from mergecraft.config.settings import RedGreenReceiptSettings, RiskSettings
    from mergecraft.config.trust_policy import AgentSandboxDecision
    from mergecraft.findings.ledger import FindingLedger
    from mergecraft.modes import Mode
    from mergecraft.prep.types import PrepResult
    from mergecraft.requirements.ingest import ScopeDeclaration
    from mergecraft.review.lens_routing import LensRoutingDecision
    from mergecraft.review.promotion_credit import PromotionCredit
    from mergecraft.scm.types import LinkedIssue
    from mergecraft.xrepo.review import BaseManifestLookup, XrepoReview

RepoAccess = Literal["primary", "write", "read"]


@dataclass(slots=True)
class BackgroundProcess:
    pid: int
    output_path: str
    pid_path: str


@dataclass(slots=True)
class StoredPushDest:
    remote_name: str
    remote_branch: str
    local_branch: str


@dataclass(slots=True)
class CommentableLines:
    RIGHT: set[int] = field(default_factory=set)
    LEFT: set[int] = field(default_factory=set)


@dataclass(slots=True)
class InitialHeadBranch:
    kind: Literal["branch"]
    name: str


@dataclass(slots=True)
class InitialHeadDetached:
    kind: Literal["detached"]
    sha: str


InitialHead = InitialHeadBranch | InitialHeadDetached


@dataclass(slots=True)
class RepoToolState:
    owner: str
    name: str
    dir: str
    access: RepoAccess
    default_branch: str | None = None
    push_url: str | None = None
    push_dest: StoredPushDest | None = None
    initial_head: InitialHead | None = None
    issue_number: int | None = None
    checkout_sha: str | None = None
    reviewed_merge_base: str | None = None
    commentable_lines_by_file: dict[str, CommentableLines] | None = None
    commentable_lines_pull_number: int | None = None
    commentable_lines_checkout_sha: str | None = None
    before_sha: str | None = None
    diff_coverage: Any = None
    # Full-PR unified diff written by ``checkout_pr``. Retained on the state
    # (not just returned to the agent as ``diffPath``) so end-of-run consumers
    # — the merge evidence packet's blast-radius classification, #96 — can
    # read the same authoritative patch the reviewer read.
    diff_path: str | None = None
    # Incremental review scope (C4): the commit mergeCraft last reviewed, the
    # patch covering everything since it, and that patch's changed paths. All
    # three stay ``None`` when no prior review is recoverable.
    last_reviewed_sha: str | None = None
    incremental_diff_path: str | None = None
    incremental_changed_paths: list[str] | None = None
    # Every path the pull request changes, recorded by ``checkout_pr`` before the
    # review diff loses files to the ignore globs or the diff-line budget: both
    # images of every ``diff --git`` header of the full merge-base diff, plus the
    # paths the files API could not deliver. Policy rules judge this list; the
    # reviewer's diff stays exactly as it was. ``None`` means the checkout did not
    # record one (a caller-supplied scope, the CLI, an older state).
    full_changed_paths: list[str] | None = None


@dataclass(slots=True)
class CoverageRecord:
    """What the run knows about which changed hunks reached the reviewer.

    Written by the orchestrator (``checkout_pr``, the post-run loop), never by an agent.
    ``authoritative_diff`` is the PR diff the checkout built; ``None`` means the run
    had no checkout of its own, so the diff the reviewer was handed is the universe.
    ``unreviewable_paths`` and ``diff_truncated`` record what the files API could not
    deliver. Coverage is accounted at packet time from the delivered diff and the
    observed reads; nothing here tracks a follow-up, because the pre-submit nudge
    hands the unread ranges back before the verdict is accepted.
    ``promotion_credit`` is the :class:`~mergecraft.review.promotion_credit.PromotionCredit`
    a promotion earned from its own pull requests' reviews, else ``None``.
    """

    authoritative_diff: str | None = None
    delivered_diffs: dict[str, str] = field(default_factory=dict)
    opaque_files: list[str] = field(default_factory=list)
    unreviewable_paths: list[str] = field(default_factory=list)
    diff_truncated: bool = False
    promotion_credit: PromotionCredit | None = None
    # A failed checkout check invalidates source reads until the next checkout.
    checkout_changed: bool = False


@dataclass(slots=True)
class ProgressComment:
    id: str
    type: Literal["issue", "review"]


@dataclass(slots=True)
class TerminalSubmission:
    """Recorded terminal review verdict for a run (VP1).

    Findings are ``AgentFinding`` instances at runtime; typed as ``Any`` here
    to keep this module free of the verifier import cycle.
    """

    id: str
    verdict: Literal["approve", "request_changes"]
    summary: str
    findings: list[Any]
    payload_hash: str
    submitted_at: str
    attempt_id: int
    reviewed_sha: str | None = None


@dataclass(slots=True)
class ReviewRecord:
    """Receipt for the one GitHub review this run published.

    ``verdict`` and ``payload_hash`` bind the receipt to what was published:
    ``payload_hash`` is ``sha256(verdict + "\n" + "\n".join(sorted(fingerprints)))``
    over the ``mergecraft-finding:v1`` markers in the published body and inline
    comments, and ``inline_fingerprints`` holds the markers GitHub shows inline.
    The deterministic record's diagnostic review leaves all three unset. A review
    recovered after its create response was lost is bound from what GitHub shows:
    ``verdict`` from its state (``APPROVED`` / ``CHANGES_REQUESTED``; any other
    state proves no verdict and leaves it unset), and ``inline_fingerprints`` from
    its listed inline comments, or ``None`` when that list could not be read (the
    inline set is unknown, so no publication gap is claimed from it).

    ``requested_event`` and ``published_event`` name the review event this run
    asked GitHub for and the one GitHub accepted. When they differ, the receipt
    is not a receipt for the recorded verdict: ``verdict`` holds the verdict the
    published event proves (``None`` for a ``COMMENT``), and the run reads
    ``inconclusive``.
    """

    id: int
    node_id: str
    reviewed_sha: str | None
    verdict: str | None = None
    payload_hash: str | None = None
    inline_fingerprints: tuple[str, ...] | None = ()
    requested_event: str | None = None
    published_event: str | None = None
    author_login: str | None = None


@dataclass(slots=True)
class ApprovalRecord:
    """Advisory record of what the agent asked ``create_pull_request_review``
    to do.

    ``would_approve`` is the agent's *self-assessment*, captured as a side
    effect of the ``create_pull_request_review`` tool call. It is **never the
    sole positive input** to the approval gate — that gate is computed
    structurally by ``mergecraft.agents.gates.decide_approval`` from the typed
    ``Finding`` list, the run's completion state, and the trust tier (D12).

    W2 of the merge-evidence plan (#41) split this signal from the evidence
    verdict: ``build_packet()`` translates the legacy ``ApprovalRecord`` into
    the packet's ``self_assessment`` row, and the structural ``Decision``
    lives in its own sibling field. The legacy ``tool_state.approval``
    surface stays for backward compatibility with consumers that still
    read ``would_approve`` directly; new code should consume the packet's
    ``self_assessment`` row instead.

    The field exists for the trajectory / merge-evidence plan (#41) so the
    recorded "self-assessment" can be compared against the structural
    conclusion after the fact. It is not consulted by ``report_status_checks``
    or ``create_pull_request_review``'s wire-call layer — both are pinned to
    structural inputs by W7.3 / W7.4 / W7.5 of the security-trust-boundary
    plan (#75).
    """

    would_approve: bool
    sha: str | None


@dataclass(slots=True)
class ReviewReplyRecord:
    comment_id: int
    url: str | None
    body_with_footer: str


@dataclass(slots=True)
class DependencyInstallationState:
    status: Literal["not_started", "in_progress", "completed", "failed"]
    promise: Any = None
    results: list[PrepResult] | None = None


@dataclass(slots=True)
class AnalyzerStatusRow:
    id: str
    status: str
    reason: str | None = None
    finding_count: int = 0
    could_not_run: bool = False


@dataclass(frozen=True, slots=True)
class AnalyzerRunKey:
    """Identity of the inputs one analyzer-pipeline run was computed from.

    An offline ``mergecraft review`` runs the catalog pipeline twice over the
    same inputs: once as a pre-pass (``review/offline_stages.py``, whose result
    feeds the structured findings and the exit code) and once when the
    reviewing agent calls the ``run_analyzers`` MCP tool. Recording the pre-pass
    inputs lets the tool reuse that result instead of provisioning and
    executing every analyzer a second time.

    Every field is an input that can change what the pipeline returns:
    ``repo_root`` and ``changed_files`` decide which manifests are selected,
    ``tier`` / ``shell`` / ``mode`` decide which of those may execute,
    ``inline_budget`` decides the inline/mechanical split, ``offline`` gates
    base-comparison work, ``base_ref`` picks the base for the differential
    analyzers, and ``diff_digest`` covers the diff the findings are scoped to.
    Anything not listed here must not differ between the two call sites.
    """

    repo_root: str
    changed_files: tuple[str, ...]
    tier: str
    shell: str
    mode: str
    inline_budget: int
    offline: bool
    base_ref: str | None
    diff_digest: str

    def matches(self, request: AnalyzerRunKey) -> bool:
        """Return True when ``request`` may reuse the run recorded under self.

        ``request`` is the incoming ``run_analyzers`` call. Every field must be
        equal, with one asymmetry: a ``request`` that omits ``base_ref``
        (``None``) is compatible with a recorded run that named one. ``None`` is
        the tool's "resolve a base yourself" sentinel, not a value — and because
        ``diff_digest`` already had to match, the recorded ``base_ref`` is the
        base of the very diff being scoped. A ``request`` that names a
        *different* base is not compatible.
        """
        if request.base_ref is not None and request.base_ref != self.base_ref:
            return False
        return (
            self.repo_root == request.repo_root
            and self.changed_files == request.changed_files
            and self.tier == request.tier
            and self.shell == request.shell
            and self.mode == request.mode
            and self.inline_budget == request.inline_budget
            and self.offline == request.offline
            and self.diff_digest == request.diff_digest
        )


def analyzer_run_key(
    *,
    repo_root: Path | str,
    changed_files: list[str],
    tier: str,
    shell: str,
    mode: str,
    inline_budget: int,
    offline: bool,
    base_ref: str | None,
    diff_text: str,
) -> AnalyzerRunKey:
    """Build an :class:`AnalyzerRunKey` from one pipeline call's inputs.

    Both call sites go through this helper so the normalisation stays identical:
    ``repo_root`` is resolved, ``changed_files`` is de-duplicated and sorted
    (order never changes the selected manifests), and the diff is reduced to a
    SHA-256 digest rather than carried whole.
    """
    return AnalyzerRunKey(
        repo_root=str(Path(repo_root).resolve()),
        changed_files=tuple(sorted({str(path) for path in changed_files})),
        tier=tier,
        shell=shell,
        mode=mode,
        inline_budget=inline_budget,
        offline=offline,
        base_ref=base_ref,
        diff_digest=hashlib.sha256(diff_text.encode("utf-8")).hexdigest(),
    )


@dataclass(slots=True)
class AnalyzerRunState:
    ran: bool = False
    reason: str | None = None
    analyzers: list[AnalyzerStatusRow] = field(default_factory=list)
    findings: list[dict[str, Any]] = field(default_factory=list)
    inline: list[dict[str, Any]] = field(default_factory=list)
    mechanical_section: str | None = None
    deferred_section: str | None = None
    deferred_findings: list[dict[str, Any]] = field(default_factory=list)
    pre_merge_summary: str | None = None
    lockfile_digest: str | None = None
    verified_ids: set[str] = field(default_factory=set)
    # Inputs this run was computed from, when they were recorded. Set only by
    # the offline pre-pass (``review/offline_stages.py``); ``None`` everywhere
    # else — including on the GitHub Action path, which has no pre-pass — so an
    # unkeyed run is never reused by ``run_analyzers``.
    key: AnalyzerRunKey | None = None
    # N2 / D9 — the covered file selection this run's evidence belongs to.
    # ``run_analyzers`` stamps it from the request key; the offline pre-pass
    # leaves it ``None`` and records the same identity in ``key``. Evidence is
    # retained per covered scope, so a partial rerun cannot erase a finding
    # produced for a file it did not cover.
    covered_scope: AnalyzerRunKey | None = None
    # #941 — the closed disposition ledger for this run's raw hits. ``None`` for a run
    # that never executed an analyzer (disabled, nothing matched).
    dispositions: DispositionLedger | None = None
    # #942 — where the analyzer settings this run used were resolved from
    # (``base_snapshot`` / ``base_sha`` / ``run_start_snapshot`` / ``defaults`` /
    # ``live_load``), and why when that was a fail-closed fallback.
    settings_resolved_from: str | None = None
    settings_detail: str | None = None

    def all_rows(self) -> list[dict[str, Any]]:
        """Return every dict-shaped finding row held on this analyzer run."""
        rows: list[dict[str, Any]] = []
        for collection in (self.findings, self.deferred_findings, self.inline):
            rows.extend(row for row in collection if isinstance(row, dict))
        return rows


@dataclass(slots=True)
class CiEvidenceState:
    """Evidence normalised from the consumer's *already-finished* CI (#36).

    Kept separate from ``AnalyzerRunState`` on purpose: ``run_analyzers``
    replaces its run state wholesale on every call, so anything merged into it
    would silently vanish if the reviewing agent re-ran the analyzers after
    reading CI. CI evidence outlives that.

    ``findings`` holds ``Finding.model_dump()`` rows — the same dict shape
    ``AnalyzerRunState.findings`` uses, so the packet's loader reads one shape.
    ``substitutions`` records every gate outcome a declared CI check run
    changed, so a reader can audit *why* a gate stopped saying ``unavailable``.
    ``run_notes`` / ``skip_reasons`` carry coverage and mutation ingest
    tokens (for example ``coverage_undeclared`` vs ``coverage_clean``) when
    no finding row would otherwise explain the outcome.
    """

    findings: list[dict[str, Any]] = field(default_factory=list)
    substitutions: list[dict[str, Any]] = field(default_factory=list)
    run_notes: list[str] = field(default_factory=list)
    skip_reasons: list[str] = field(default_factory=list)
    # #941 — the disposition ledger for SARIF ingested via ``ciEvidence.sarifArtifacts``.
    sarif_dispositions: DispositionLedger | None = None
    # #891 — the base-branch runs the CI-intelligence producer used to attribute failures.
    base_branch_runs: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class ToolState:
    repos: dict[str, RepoToolState]
    primary_repo_key: str
    evidence_run_id: str = field(default_factory=lambda: uuid4().hex, init=False)
    codex_login_source: str | None = field(default=None, repr=False, compare=False)
    prepush_failure_count: int = 0
    # Offloaded checkout/analysis operations must not race on this run's tree or state.
    checkout_operation_lock: asyncio.Lock = field(
        default_factory=asyncio.Lock, repr=False, compare=False
    )
    # #942 — cache for ``analyzers.settings_pin.resolve_pinned_analyzer_settings``:
    # a ``(key, PinnedAnalyzerSettings)`` pair, so ``git`` reads the PR base once.
    pinned_analyzer_settings: Any = None
    background_processes: dict[str, BackgroundProcess] = field(default_factory=dict)
    selected_mode: str | None = None
    # Built-in + custom ``Mode`` objects resolved at ``main()`` time
    # (#145). ``main()`` stamps the resolved list here so the publish-span
    # ``attrs_source`` can spread ``trace_attrs_for_mode(m)`` per mode
    # without re-computing the renderer at span-close time. ``None`` is
    # intentional only for tests that build ``ToolState`` directly; the
    # live path always sets this.
    modes: list[Mode] = field(default_factory=list)
    review: ReviewRecord | None = None
    # D10 / VP4 — closed ``ReviewPhase`` vocabulary; advanced by checkout and
    # verdict tools (``mcp/verdict.py``). Empty default means the run has not
    # yet pinned INIT after a scope-guard refusal (plan 13 W5).
    review_phase: str = ""
    # Stashed ``create_pull_request_review`` params for ``publish_pull_request_review``.
    pending_review_publication: dict[str, Any] | None = None
    # Lane A W3 — which publication entrypoint won and whether 422 recovery demoted inline.
    review_publication_entrypoint: str | None = None
    # #1078 — a non-terminal fallback rung whose decision is neutral records its
    # run in the sticky progress comment instead of posting a formal review.
    # The finalize path reads this so it does not create the formal review the
    # publish seam deliberately skipped.
    review_publication_sticky_only: bool = False
    review_inline_comments_demoted: bool = False
    # #619 Task 4b — set when every targeted 422 recovery (comments-anchor
    # demotion, APPROVE->COMMENT) failed and the last-resort bare COMMENT
    # retry (no inline comments) is what actually landed the review.
    review_comment_fallback_applied: bool = False
    # #619 Task 4c — set when the review body exceeded GitHub's
    # 65536-character cap and was truncated before posting.
    review_body_truncated: bool = False
    # #619 Task 3a / #822 — set in the exception path of
    # ``mcp/review_publish.py::create_github_review_with_anchor_recovery`` when
    # every 422 recovery attempt, including the last resort, still failed:
    # the terminal verdict was recorded but never published to GitHub.
    # ``main_outcome.py`` maps this to ``RunOutcome.inconclusive`` rather
    # than ``passed`` so a lost review cannot read as a clean run. A later
    # confirmed receipt or matching scope-checked replay clears the flag;
    # trajectory records retain the failed-attempt history.
    terminal_publication_failed: bool = False
    # D11 — the last terminal publication exception, including a rate-limit
    # reset time in UTC, so the run record and step summary name why it stopped.
    terminal_publication_failure: str | None = None
    # Set when this run's receipt on the current head carries a different
    # verdict than the recorded terminal submission (a fallback attempt
    # changed its mind after an earlier attempt published). GitHub cannot
    # un-publish and a second review would duplicate every inline thread, so
    # nothing is posted; ``main_outcome.py`` reads the run as inconclusive,
    # naming both verdicts. Cleared by a matching receipt.
    terminal_publication_mismatch: bool = False
    # Fingerprints of recorded submission findings that GitHub does not show
    # inline on the published review (sorted). Specific, not a mismatch: the
    # published verdict is the recorded one.
    publication_incomplete: list[str] = field(default_factory=list)
    terminal_submission: TerminalSubmission | None = None
    terminal_submission_conflict: bool = False
    reviewer_dispatch_errors: dict[str, str] = field(default_factory=dict)
    # D7 / #574 — per-reviewer findings recorded before terminal submission.
    reviewer_dispatch_runs: list[Any] = field(default_factory=list)
    # A bound reviewer's running position: agent id -> slug of the attempt in
    # flight. Per run and per agent id, so concurrent peers never share it.
    reviewer_running_models: dict[str, str] = field(default_factory=dict)
    # One lock per provider target variable, created only when the run's
    # registry has at least one bound reviewer. Peers that share a target
    # variable take the same lock for the length of one attempt.
    slot_credential_locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    # File-group fan-out: group agent ids dispatched right now, and which group
    # recorded each finding row (fingerprint -> ``file-group/<group-id>``).
    active_file_groups: list[str] = field(default_factory=list)
    file_group_row_owners: dict[str, str] = field(default_factory=dict)
    approval: ApprovalRecord | None = None
    # Retained from the run-start ``mergecraft-approval`` in-progress post so the
    # final status check PATCHes that same check-run instead of leaving it pending.
    approval_check_run_id: int | None = None
    approval_check_run_head: str | None = None
    review_replies: dict[int, ReviewReplyRecord] = field(default_factory=dict)
    dependency_installation: DependencyInstallationState | None = None
    progress_comment: ProgressComment | Literal[False] | None = None
    # HS8 — the sticky comment id read from the newest trusted workflow run's
    # evidence artefact. Written by ``checkout_pr`` from that run's own record
    # (never an agent), and consumed by HS1's run-bound sticky selection
    # (``findings.ledger._run_bound_sticky_id``). ``None`` on a run whose
    # trusted checkpoint was unavailable.
    run_bound_progress_comment_id: int | None = None
    # None = unset, ProgressComment = active, False = deliberately deleted (TS uses null)
    had_progress_comment: bool = False
    last_progress_body: str | None = None
    was_updated: bool = False
    final_summary_written: bool = False
    existing_plan_comment_id: int | None = None
    previous_plan_body: str | None = None
    summary_file_path: str | None = None
    summary_seed: str | None = None
    summary_persist_attempted: bool = False
    learnings_file_path: str | None = None
    learnings_seed: str | None = None
    learnings_persist_attempted: bool = False
    learnings_review_delta: str | None = None
    # The base-pinned operator inputs (``.mergecraft/learnings.md``,
    # ``xrepo-*.md``, ``memory.json``, ``feedback.json``) resolved at run start.
    # ``None`` means the run has no pinned copy (the CLI/offline path), which
    # reads its own workspace instead.
    operator_inputs_root: Path | None = None
    # The instruction and review-skill paths this pull request added or changed,
    # relative to the repository root, or ``"*"`` when the run cannot prove which
    # files it changed. Listed files are rendered as fenced evidence on every tier.
    pr_untrusted_instruction_paths: frozenset[str] | str = frozenset()
    # Working directories of the Gemini CLI runs in progress, each with the
    # number of runs using it (roster peers share this state). mergeCraft's own
    # tools that would change such a tree check the result against the Gemini
    # context-file rule first (``mcp/gemini_tree_guard.py``).
    gemini_tree_guards: dict[str, int] = field(default_factory=dict)
    # Operations that may write into the checkout and are running now (a peer's
    # in-place gates or analyzers, a checkout, a shell command). A Gemini run
    # waits for them before its pre-run check.
    in_place_operations: int = 0
    # Why a Gemini run was refused by a check during or after the run; once set,
    # every later Gemini attempt of this run is refused too.
    gemini_tree_refusal: str | None = None
    # D10 / W6.2 — provenance + quarantine gate for new learning entries.
    # New entries land in a ``## Staging`` section by default; only entries
    # whose provenance chain contains an ``OWNER``/``MEMBER``/``COLLABORATOR``
    # author may be promoted, and promotion is opt-in via
    # ``autopromote_learnings`` (D10, #74).
    autopromote_learnings: bool = False
    # Run identity (GitHub Actions run id) for provenance records.
    run_id: str | None = None
    # Read-only review tree baseline (``security/review_integrity.TreeBaseline``);
    # set by agents that gate on it, re-pinned by ``checkout_pr``.
    review_tree_baseline: Any = None
    # PR number the run is acting on (None for non-PR runs).
    pr_number: int | None = None
    # Author login of the triggerer / comment author (provenance source).
    author: str | None = None
    # GitHub ``author_association`` of the triggering comment / event.
    author_association: str | None = None
    # HS2 — ``MERGECRAFT_CAPTURE_VERDICTS`` read once at run start. When set,
    # every saved verifier verdict is appended to ``<evidence_dir>/judge-verdicts.jsonl``
    # for offline judge calibration. Off by default so ordinary reviews write
    # nothing new; operator-controlled, never agent-controlled.
    capture_verdicts: bool = False
    # ``derive_trust_tier()``'s execution-trust value for this run (trusted|untrusted).
    trust_tier: str | None = None
    # Authority axis — whether terminal approval semantics may apply (plan 13 D13).
    authority_trust: str | None = None
    # Resolved ``trust.selfReview`` level from the base snapshot (plan 13 W9).
    trust_self_review_level: str | None = None
    # Trust policy fields for evidence run manifest (plan 13 W9).
    run_manifest_trust: dict[str, str] = field(default_factory=dict)
    # Lane B / #553 — resolved agent sandbox decision from the base snapshot.
    agent_sandbox_decision: AgentSandboxDecision | None = None
    # #620 — Copilot-style review skills and read-only consumer MCP attached
    # to this run (attribution in the sticky record).
    review_skill_paths: tuple[str, ...] = ()
    review_skills_ledger: tuple[str, ...] = ()
    review_mcp_names: tuple[str, ...] = ()
    # The resolved server objects behind ``review_mcp_names``. Agents must build
    # their mcpServers block from this rather than re-reading config.yaml: a
    # second derivation bypasses apply_trust_tier_to_repo_settings, so a server
    # that trust-tier filtering dropped would still be attached while the run
    # record — which reports the names above — omitted it.
    review_mcp_servers: tuple[Any, ...] = ()
    # Lane B / #552 — loud roster slots skipped for missing credentials (D10).
    credential_degradations: tuple[str, ...] = ()
    # When ``setup_script`` is skipped on an untrusted tier (W1.2), the reason
    # string is recorded here for harness/tests and later RunOutcome mapping.
    setup_script_skip_reason: str | None = None
    # S1 / D5 / D6 / F6 — when a trusted-tier ``setup_script`` exits non-zero
    # or hits the configured timeout, the redacted reason is recorded here so
    # ``main.py`` can wire it into the agent prompt at both call sites and
    # into the outcome resolution path. Empty string = no failure.
    setup_hook_failure: str = ""
    xrepo_learnings_file_path: str | None = None
    xrepo_learnings_seed: str | None = None
    xrepo_learnings_persist_attempted: bool = False
    output: str | None = None
    # First-finding stream for ``mergecraft review --agent`` (#378).
    on_finding: Callable[[dict[str, Any]], None] | None = None
    # Per-attempt ``AgentUsage`` token counts, appended once per run by
    # ``main.py``. Despite what the merge-evidence plan assumed, this is *not*
    # a tool-call log — the trajectory record (#43) keeps its own field below.
    usage_entries: list[Any] = field(default_factory=list)
    # Precomputed blast-radius / risk grade for the evidence packet (#1489).
    risk_classification: BlastRadiusClassification | None = None
    risk_settings: RiskSettings | None = None
    blast_rule_set: RuleSet | None = None
    # Code-measured LLM review generation timing (#983 task 6).
    llm_review_timing: Any | None = None
    # Every MCP tool call this run made, in order (#43, D8). Appended by
    # ``mcp/server.py``'s ``tools/call`` handler — the single door every agent
    # tool call goes through — and read at end of run by
    # ``evidence/trajectory.py::build_trajectory_record``. Typed ``list[Any]``
    # rather than ``list[ToolCallRecord]`` only to keep this module free of an
    # import cycle back into ``evidence``.
    tool_calls: list[Any] = field(default_factory=list)
    # Earlier calls remain in the audit trail but cannot prove a new checkout was read.
    review_scope_tool_call_start: int = 0
    checkout_scope_invalidated: bool = False
    # One-time diff line-range coverage nudge (review scope). Set the first
    # time ``submit_review_verdict`` refuses with unread ranges so the second
    # submission is accepted regardless; the nudge is guidance, never a gate.
    diff_coverage_nudge_sent: bool = False
    # How many times the pre-flight has refused so far. It repeats, up to a cap,
    # while a large share of the change is still unread (#1516).
    diff_coverage_nudge_count: int = 0
    # Unread added lines when the pre-flight first refused; ``None`` if it never did.
    diff_coverage_unread_at_first_refusal: int | None = None
    # One-time depth pre-flight: a high-lane or large change reviewed from the
    # diff alone is sent back to read the code the change depends on (#1516).
    review_depth_nudge_sent: bool = False
    # True while the running driver reports its native reads on ``tool_calls``, so
    # a reviewer told to read the diff can clear an unobserved run by doing it. Set
    # by the driver, cleared before each chain attempt.
    driver_reports_reads: bool = False
    # Slice 7 — measured wall time by phase (setup / analyzers / agent / judge /
    # publish). Measurement only: the run record and packet read it, no gate.
    phase_elapsed_s: dict[str, float] = field(default_factory=dict)
    # Agent deadline behind the ⏱ notice on review-agent tool results:
    # ``time.monotonic()`` at dispatch and the budget in seconds. Both stay
    # ``None`` when the run has no timeout, and no notice is added.
    agent_started_monotonic: float | None = None
    agent_deadline_s: float | None = None
    model: str | None = None
    # W10.2 / #20 — requested vs executed model evidence (always populated on
    # the live path so the packet can prove which model actually ran).
    requested_model: str | None = None
    fallback_index: int = 0
    attempt_id: int = 0
    fallback_occurred: bool = False
    unselected_proxy_default: bool | None = None
    model_clamped: dict[str, str] | None = None
    sha_pinned: bool | None = None
    # A skip gate could not bind the commit it judged. The checks are not posted
    # at all rather than attached to whatever head the pull request has now.
    skip_unbound: bool = False
    oss: bool | None = None
    todo_tracker: Any = None
    agent_diagnostic: Any = None
    browser_daemon: Any = None
    analyzer_run: AnalyzerRunState | None = None
    # N2 / D9 — analyzer evidence retained per covered scope. ``analyzer_run``
    # is the merged view over these segments; a rerun supersedes only the
    # segment(s) whose covered scope is equivalent to the request, so evidence
    # for files the rerun did not cover survives. The key is the analyzer
    # request key (immutable run inputs + covered file selection), or ``None``
    # for a run that recorded no scope.
    analyzer_evidence: dict[AnalyzerRunKey | None, AnalyzerRunState] = field(default_factory=dict)
    # Session-scoped verifier confirms. ``analyzer_run`` is rebuilt from the
    # retained segments on every ``run_analyzers`` call, so confirmations must
    # not live only there.
    verified_ids: set[str] = field(default_factory=set)
    # Fingerprints a verifier ``drop`` retired during this run. This set is
    # authoritative within the run — only canonical fingerprints survive the
    # learnings round trip, so the live set is what makes the drop valve
    # reliable here. The learnings file the refutation is also written to is the
    # cross-run memory of the same decision; the approve gate unions both
    # (``verdict.withdrawn_fingerprints_for_state``).
    withdrawn_fingerprints: set[str] = field(default_factory=set)
    # Lens routing snapshot (RC7, W5) — recommended vs actually-dispatched lenses.
    lens_routing_decision: LensRoutingDecision | None = None
    dispatched_lens_ids: tuple[str, ...] = ()
    # Open-PR finding ledger (RC4, D4) — hydrated from the sticky progress comment.
    finding_ledger: FindingLedger | None = None
    finding_ledger_loaded: bool = False
    # RC12 — 1-based review round, set by ``checkout_pr`` from prior PR reviews.
    review_round_index: int = 1
    # #1166 — server injected the round-cap finding once this run.
    review_round_cap_announced: bool = False
    # Plan 13 W4 — ``api-only`` when the PR diff is authoritative but the head
    # ref is not checked out locally; ``None`` means full local scope.
    review_scope: str | None = None
    # How review scope was established (``checkout_pr`` api fallback,
    # ``establish_review_scope``, or the offline ``local-diff`` path).
    # ``get_commit_info`` is deliberately not a value (N3 / D10): a metadata
    # read may not register canonical scope.
    scope_provenance: Literal["api", "checkout", "local-diff"] | None = None
    # Set only by ``establish_offline_review_scope`` (``mergecraft review``): an
    # offline run never commits. ``local-diff`` provenance alone does not say so,
    # because ``establish_review_scope`` records it on PR runs too.
    offline_review: bool = False
    # Memoized ``git show <rev>:<path>`` output paths keyed ``rev\\0path``.
    git_show_cache: dict[str, str] = field(default_factory=dict)
    confirmed_findings: list[dict[str, Any]] = field(default_factory=list)
    agent_findings: list[dict[str, Any]] = field(default_factory=list)
    # The policy population this run computed, if any: a ``PolicyEvaluation``
    # keyed by the diff it was computed from (``policy/review.py``). ``None``
    # means policy has not been evaluated yet. Typed ``Any`` only to keep this
    # module free of an import cycle back into ``policy.review``.
    policy_evaluation: Any = None
    # The issues this pull request closes (GraphQL ``closingIssuesReferences``),
    # read once at run start. ``()`` means it closes none; ``None`` means they
    # were not (fully) read — no pull request, a failed, partial or malformed
    # read — which is never the same as "closes no issue".
    linked_issues: tuple[LinkedIssue, ...] | None = None
    # The linked-repo manifest as ``checkout_pr`` read it from the base, and the
    # ``review_linked_repos`` result it recorded. ``None`` means not read / not
    # reviewed in this run. The policy evidence producers read these instead of
    # walking git again.
    linked_repo_base_manifest: BaseManifestLookup | None = None
    linked_repo_review: XrepoReview | None = None
    # LLM-judge verdicts recorded this run (``record_finding_verdict``). Each
    # row is the ``JudgeVerdict`` dump plus the ``VerdictOutcome`` routing
    # fields. Rendered advisory-only into the deterministic review record and
    # step summary — the merge gate never reads this list.
    judge_verdicts: list[dict[str, Any]] = field(default_factory=list)
    # Evidence normalised from the consumer's finished CI (#36). ``None`` until
    # a CI source is actually read, so a run that consulted no CI records
    # nothing rather than an empty section.
    ci_evidence: CiEvidenceState | None = None
    # The ``Scope paths:`` declaration read once at run start (#1056 part 3): the
    # pull request body first, then each closing issue's body; the first source
    # with a block wins. ``None`` means it was not read (or the read failed); the
    # blast-radius ``scope`` gate is then unknown, never green.
    scope_declaration: ScopeDeclaration | None = None
    # D7 — single evidence-packet snapshot for the review preamble and sticky
    # record; assembled once via ``resolve_prepared_run_packet`` and reused.
    prepared_run_packet: Any | None = None
    # True once ``run_static_checks`` has been called this session. Read by the
    # verification tools (D14): an LLM judge may not evaluate a finding before
    # the deterministic checks it is meant to supplement have had their turn.
    static_checks_ran: bool = False
    # Last ``run_static_checks`` report — ``{name, status}`` rows, replaced (not
    # appended) on each call. Read by ``validation_state_from_tool_context`` so
    # ``approve`` is rejected when a required gate recorded ``status: failed``.
    static_checks: list[dict[str, Any]] = field(default_factory=list)
    # Plan 13 W5 — typed refusal from the last terminal tool attempt
    # (``submit_review_verdict`` / ``create_pull_request_review``).
    last_terminal_rejection: str | None = None
    # Phase 4 — the specific reason ``finalize_agent_result`` failed
    # (``finalize_failed: <ExceptionType>``). ``None`` when finalize ran clean.
    # The run fails closed on it; the record names it instead of the generic
    # missing-verdict reason.
    finalize_failure: str | None = None
    # Changed-line coverage (#940): which hunks reached the reviewer, and the follow-up state.
    coverage: CoverageRecord = field(default_factory=CoverageRecord)
    # Sticky omission reason: a bounded diff can never silently grant approval.
    diff_budget_reason: str | None = None
    # Pre-dispatch triage (#890): the ``TriageDecision`` when ``review.fastPath`` was
    # evaluated for this run; ``None`` when the fast path is off.
    triage: Any = None
    # The ``supersededHead`` ``TriageDecision`` when ``checkout_pr`` refused because the
    # pull request moved past the head this run was started for (#1704), else ``None``.
    # The orchestrator turns it into the superseded skip once the agent returns.
    superseded_at_checkout: Any = None
    # The ``LiteOutcome`` of the triage ``lite`` tier's single capped call (#1010);
    # ``None`` unless that call ran. Its usage is copied onto the packet's ``triage``.
    lite_review: Any = None
    # Re-approval (#1284): the ``ReapprovalRecord`` when a trusted prior pass carried
    # over to this head (triage ``skip`` / ``reapproval``), else ``None``.
    reapproval: Any = None
    # The ``ReviewStamp`` (pull request, target branch, review-policy digest) this run's
    # ``mergecraft-approval`` check states, so a later run can re-approve from it.
    # ``None`` when ``review.fastPath.reapproval`` is off or the digest was unreadable.
    review_stamp: Any = None
    # Review path ignoring (#1109): the run's ``ReviewIgnore`` matcher (``None`` when it
    # was never resolved, so ``checkout_pr`` filters nothing) and the changed files kept
    # out of the reviewer's diff, which the review body lists as not reviewed.
    review_ignore: Any = None
    ignored_review_paths: list[str] = field(default_factory=list)
    # Fail-then-pass receipt (#1056 part 5): what the run read for the declared
    # ``ciEvidence.redGreen`` on the head SHA, or ``not-declared`` when the base
    # declares none. ``None`` means no receipt was read (CI ingest did not run); a
    # fix pull request is then ``fix.no-receipt``, never proven.
    red_green: RedGreenEvidence | None = None
    # The base-side ``ciEvidence.redGreen`` resolved at run start
    # (``review_policy.red_green``); ``None`` when the base declares none or could
    # not be read. A pull request's own config never declares its receipt.
    red_green_declaration: RedGreenReceiptSettings | None = None
    # ``review.fixLabels`` resolved at run start from the operator's side of the pull
    # request only (``review_policy.fix_labels``); ``None`` until resolved. A pull
    # request's own config can never switch off label-based fix detection.
    fix_labels: tuple[str, ...] | None = None
    # The pull request's own label names, read through the SCM at run start when the
    # bound event carries none (the comment trigger, a PR-naming ``workflow_dispatch``
    # bind a ``pull_request`` without ``labels``). ``None`` until read; the raw
    # event's labels are used then. Labels only ever add the fix requirement.
    pull_request_labels: tuple[str, ...] | None = None
    # The pull request's own title, read the same way: a bound ``pull_request`` has
    # no ``title`` and a PR-naming ``workflow_dispatch`` payload has none either, so
    # without this read a ``fix:``-titled pull request would pass as not a fix there.
    pull_request_title: str | None = None
    # Pull request description cached for ``uiProof`` scanning.
    pull_request_body_cached: str | None = None
    # Issue-comment bodies scanned for ``Evidence`` blocks when ``uiProof`` is enabled.
    pull_request_comment_bodies: tuple[str, ...] = ()
    # Cached UI proof evaluation for this checkout; keyed implicitly by ``checkout_sha``.
    ui_proof_evaluation: Any | None = None

    def iter_finding_rows(self) -> list[dict[str, Any]]:
        """Return every dict-shaped finding row across analyzer and agent lanes."""
        rows: list[dict[str, Any]] = []
        if self.analyzer_run is not None:
            rows.extend(self.analyzer_run.all_rows())
        rows.extend(row for row in self.agent_findings if isinstance(row, dict))
        rows.extend(row for row in self.confirmed_findings if isinstance(row, dict))
        return rows


def loaded_review_skills_for_ledger(tool_state: ToolState) -> list[str]:
    """Review skills for the sticky record, preferring the honest ledger."""
    if tool_state.review_skills_ledger:
        return list(tool_state.review_skills_ledger)
    return list(tool_state.review_skill_paths)


def record_lens_routing_decision(
    tool_state: ToolState,
    routing_decision: LensRoutingDecision,
) -> None:
    """Persist a lens routing decision before any lens subagent runs (RC7)."""
    tool_state.lens_routing_decision = routing_decision


def record_lens_execution(
    tool_state: ToolState,
    *,
    routing_decision: LensRoutingDecision,
    dispatched_lens_ids: Sequence[str],
) -> None:
    """Persist the routing decision and the lenses that actually ran (RC7)."""
    record_lens_routing_decision(tool_state, routing_decision)
    tool_state.dispatched_lens_ids = tuple(dispatched_lens_ids)


def record_reviewer_dispatch_error(
    tool_state: ToolState,
    *,
    agent_id: str,
    reason: str,
) -> None:
    """Record one reviewer subagent that produced no findings (D15)."""
    key = agent_id.strip()
    text = reason.strip()
    if not key or not text:
        return
    tool_state.reviewer_dispatch_errors[key] = text


def record_reviewer_dispatch_run(
    tool_state: ToolState,
    *,
    agent_id: str,
    findings: list[dict[str, Any]],
    model_slug: str | None = None,
) -> None:
    """Record one reviewer subagent's findings before terminal submission (D7)."""
    from mergecraft.review.terminal_submission import ReviewerRun

    key = agent_id.strip()
    if not key:
        return
    stamped_findings = [dict(row) for row in findings if isinstance(row, dict)]
    tool_state.reviewer_dispatch_runs.append(
        ReviewerRun(agent_id=key, findings=stamped_findings, model_slug=model_slug),
    )


def append_dispatched_lens(tool_state: ToolState, agent_id: str) -> None:
    """Append one lens id when a lens subagent completes (RC7)."""
    from mergecraft.review.lens_routing import lens_id_from_agent_id

    lens_id = lens_id_from_agent_id(agent_id)
    if not lens_id:
        return
    current = tuple(tool_state.dispatched_lens_ids)
    if lens_id in current:
        return
    decision = tool_state.lens_routing_decision
    if decision is None:
        tool_state.dispatched_lens_ids = (*current, lens_id)
        return
    record_lens_execution(
        tool_state,
        routing_decision=decision,
        dispatched_lens_ids=(*current, lens_id),
    )


def repo_key(owner: str, name: str) -> str:
    return f"{owner}/{name}".lower()


def init_tool_state(
    *,
    owner: str,
    name: str,
    dir: str,
    progress_comment: ProgressComment | None = None,
) -> ToolState:
    if progress_comment:
        logger.info(
            "using pre-created progress comment: {} ({})",
            progress_comment.id,
            progress_comment.type,
        )
    primary = repo_key(owner, name)
    repos = {
        primary: RepoToolState(owner=owner, name=name, dir=dir, access="primary"),
    }
    return ToolState(
        repos=repos,
        primary_repo_key=primary,
        progress_comment=progress_comment,
        had_progress_comment=progress_comment is not None,
    )


def primary_repo_state(tool_state: ToolState) -> RepoToolState:
    state = tool_state.repos.get(tool_state.primary_repo_key)
    if state is None:
        msg = "primary repo state not initialized"
        raise RuntimeError(msg)
    return state


def require_repo_state(tool_state: ToolState, owner: str, name: str) -> RepoToolState:
    key = repo_key(owner, name)
    state = tool_state.repos.get(key)
    if state is None:
        msg = f"repo {key} is not a registered checkout — use checkout_repo first"
        raise RuntimeError(msg)
    return state


def ensure_repo_state(
    tool_state: ToolState,
    *,
    owner: str,
    name: str,
    dir: str,
    access: RepoAccess,
) -> RepoToolState:
    key = repo_key(owner, name)
    existing = tool_state.repos.get(key)
    if existing is not None:
        return existing
    created = RepoToolState(owner=owner, name=name, dir=dir, access=access)
    tool_state.repos[key] = created
    return created
