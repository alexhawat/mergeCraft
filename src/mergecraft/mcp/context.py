"""ToolContext dataclass shared by MCP tools and the HTTP server."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from mergecraft.mcp.reviewer_sessions import ReviewerSessions

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from mergecraft.config.settings_snapshot import RepoSettingsSnapshot
    from mergecraft.mcp.tool_state import ToolState
    from mergecraft.modes import Mode
    from mergecraft.review_checks import StaticCheckConfig
    from mergecraft.scm.protocol import ScmProvider
    from mergecraft.tracing.tracer import TraceParent
    from mergecraft.types import AgentId, XrepoConfig
    from mergecraft.utils.github import GitHubClient
    from mergecraft.utils.run_bounds import BudgetTracker


@dataclass(slots=True)
class RepoIdentity:
    owner: str
    name: str


@dataclass(slots=True)
class PayloadEvent:
    trigger: str = "unknown"
    issue_number: int | None = None
    is_pr: bool = False
    branch: str | None = None
    title: str | None = None
    body: str | None = None


@dataclass(slots=True)
class ResolvedPayload:
    """Minimal runtime payload; expanded as action wiring lands."""

    event: PayloadEvent = field(default_factory=PayloadEvent)
    shell: Literal["disabled", "restricted", "enabled"] = "restricted"
    push: Literal["disabled", "restricted", "enabled"] = "restricted"
    triggerer: str | None = None
    model: str | None = None
    cwd: str | None = None
    generate_summary: bool = False
    status_checks: bool = False
    suggest_eval_add: bool = False
    timeout: str | None = None
    prompt: str = ""
    xrepo: Any = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True, init=False)
class ToolContext:
    """Runtime context for MCP tools and the review harness.

    Production code must use :attr:`scm` (:class:`~mergecraft.scm.protocol.ScmProvider`).
    Tests may pass ``github=`` at construction or bind a client via
    ``tests.support.tool_context.bind_github_client``.
    """

    agent_id: AgentId
    repo: RepoIdentity
    payload: ResolvedPayload
    scm: ScmProvider
    github_installation_token: str
    git_token: str
    api_token: str
    modes: list[Mode]
    tool_state: ToolState
    reviewer_sessions: ReviewerSessions
    mcp_server_url: str
    mcp_auth_token: str
    mcp_orchestrator_auth_token: str
    tmpdir: str
    refresh_git_token: Callable[[str], Awaitable[str]] | None = None
    read_token: str | None = None
    xrepo: XrepoConfig | None = None
    prepush_script: str | None = None
    pr_approve_enabled: bool = False
    # ``True`` only for a local ``mergecraft review`` run. Hosted Action runs
    # keep their original git behavior and must never infer this from env vars.
    local_review: bool = False
    # ``review_event: comment`` — publish every review as COMMENT and resolve no
    # review threads, so an advisory reviewer can neither block nor unblock.
    comment_only_review: bool = False
    mode_instructions: dict[str, str] = field(default_factory=dict)
    static_checks: list[StaticCheckConfig] = field(default_factory=list)
    static_checks_enabled: bool = False
    ci_gate_checks: dict[str, str] = field(default_factory=dict)
    ci_sarif_artifacts: list[str] = field(default_factory=list)
    ci_coverage_artifacts: list[str] = field(default_factory=list)
    ci_mutation_artifacts: list[str] = field(default_factory=list)
    ci_revert_proof_artifacts: list[str] = field(default_factory=list)
    analyzers_mode: Literal["off", "auto", "full", "untrusted-only"] = "auto"
    trust_tier: Literal["trusted", "untrusted"] = "untrusted"
    authority_trust: Literal["trusted", "untrusted"] = "untrusted"
    analyzers_settings_enabled: bool = True
    sarif_upload_enabled: bool = False
    run_id: int | None = None
    job_id: str | None = None
    oss: bool = False
    resolved_model: str | None = None
    suggest_eval_add: bool = False
    budget_tracker: BudgetTracker | None = None
    repo_settings_snapshot: RepoSettingsSnapshot | None = None
    # The run's bound GitHub event (``RunContext.gh_event``) after
    # ``_resolve_credentials`` bound the target PR from the SCM API (TB-D2).
    # A tool that must compare against the run's bound PR reads this rather than
    # ``payload.event``: a comment-on-PR and a PR-naming ``workflow_dispatch``
    # carry no ``issue_number`` on the resolved payload, but the bound event
    # carries ``pull_request.number`` (TB-D4).
    gh_event: dict[str, Any] | None = None
    trace_parent: TraceParent | None = None
    # P-17 / TB-D7 — the expected-publisher logins for this run, built once by
    # ``mergecraft.review.authorship.expected_publisher_logins`` and cached here.
    # ``None`` means "not resolved yet"; an empty frozenset is a resolved answer
    # (no expected publisher), not a cache miss.
    publisher_logins: frozenset[str] | None = None

    def __init__(
        self,
        *,
        agent_id: AgentId,
        repo: RepoIdentity,
        payload: ResolvedPayload,
        github: GitHubClient | None = None,
        scm: ScmProvider | None = None,
        github_installation_token: str = "",
        git_token: str = "",
        api_token: str = "",
        modes: list[Mode] | None = None,
        tool_state: ToolState | None = None,
        mcp_server_url: str = "",
        mcp_auth_token: str = "",
        mcp_orchestrator_auth_token: str = "",
        tmpdir: str = "",
        refresh_git_token: Callable[[str], Awaitable[str]] | None = None,
        read_token: str | None = None,
        xrepo: XrepoConfig | None = None,
        prepush_script: str | None = None,
        pr_approve_enabled: bool = False,
        local_review: bool = False,
        comment_only_review: bool = False,
        mode_instructions: dict[str, str] | None = None,
        static_checks: list[StaticCheckConfig] | None = None,
        static_checks_enabled: bool = False,
        ci_gate_checks: dict[str, str] | None = None,
        ci_sarif_artifacts: list[str] | None = None,
        ci_coverage_artifacts: list[str] | None = None,
        ci_mutation_artifacts: list[str] | None = None,
        ci_revert_proof_artifacts: list[str] | None = None,
        analyzers_mode: Literal["off", "auto", "full", "untrusted-only"] = "auto",
        trust_tier: Literal["trusted", "untrusted"] = "untrusted",
        authority_trust: Literal["trusted", "untrusted"] | None = None,
        analyzers_settings_enabled: bool = True,
        sarif_upload_enabled: bool = False,
        run_id: int | None = None,
        job_id: str | None = None,
        oss: bool = False,
        resolved_model: str | None = None,
        suggest_eval_add: bool = False,
        budget_tracker: BudgetTracker | None = None,
        repo_settings_snapshot: RepoSettingsSnapshot | None = None,
        gh_event: dict[str, Any] | None = None,
        trace_parent: TraceParent | None = None,
    ) -> None:
        from mergecraft.scm.github import GitHubScmAdapter

        if scm is not None:
            resolved_scm = scm
        elif github is not None:
            resolved_scm = GitHubScmAdapter(github)
        else:
            msg = "ToolContext requires scm= or github=; empty GitHub fallback is not allowed"
            raise ValueError(msg)

        self.agent_id = agent_id
        self.repo = repo
        self.payload = payload
        self.scm = resolved_scm
        self.github_installation_token = github_installation_token
        self.git_token = git_token
        self.api_token = api_token
        self.modes = list(modes or [])
        if tool_state is None:
            msg = "tool_state is required"
            raise ValueError(msg)
        self.tool_state = tool_state
        self.mcp_server_url = mcp_server_url
        self.reviewer_sessions = ReviewerSessions()
        self.mcp_auth_token = mcp_auth_token
        self.mcp_orchestrator_auth_token = mcp_orchestrator_auth_token
        self.tmpdir = tmpdir
        self.refresh_git_token = refresh_git_token
        self.read_token = read_token
        self.xrepo = xrepo
        self.prepush_script = prepush_script
        self.pr_approve_enabled = pr_approve_enabled
        self.local_review = local_review
        self.comment_only_review = comment_only_review
        self.mode_instructions = dict(mode_instructions or {})
        self.static_checks = list(static_checks or [])
        self.static_checks_enabled = static_checks_enabled
        self.ci_gate_checks = dict(ci_gate_checks or {})
        self.ci_sarif_artifacts = list(ci_sarif_artifacts or [])
        self.ci_coverage_artifacts = list(ci_coverage_artifacts or [])
        self.ci_mutation_artifacts = list(ci_mutation_artifacts or [])
        self.ci_revert_proof_artifacts = list(ci_revert_proof_artifacts or [])
        self.analyzers_mode = analyzers_mode
        self.trust_tier = trust_tier
        self.authority_trust = authority_trust if authority_trust is not None else trust_tier
        self.analyzers_settings_enabled = analyzers_settings_enabled
        self.sarif_upload_enabled = sarif_upload_enabled
        self.run_id = run_id
        self.job_id = job_id
        self.oss = oss
        self.resolved_model = resolved_model
        self.suggest_eval_add = suggest_eval_add
        self.budget_tracker = budget_tracker
        self.repo_settings_snapshot = repo_settings_snapshot
        self.gh_event = gh_event
        self.publisher_logins = None
        if trace_parent is None:
            from mergecraft.tracing.tracer import current_trace_parent

            trace_parent = current_trace_parent()
        self.trace_parent = trace_parent
