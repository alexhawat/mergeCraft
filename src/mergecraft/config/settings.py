"""Local repo settings, learnings TOC, and run-context assembly (no mergecraft.com API)."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Annotated, Any, Final, Literal

from loguru import logger
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeInt,
    ValidationError,
    field_validator,
    model_serializer,
    model_validator,
)

from mergecraft.classify import RuleSet
from mergecraft.config.compat import CONFIG_SCHEMA_VERSION, migrate_config
from mergecraft.config.validation_errors import note_config_files
from mergecraft.enterprise.controls import EnterpriseSettings
from mergecraft.types import PushPermission, ShellPermission  # noqa: TC001

HeadingDepth = Literal[1, 2, 3, 4, 5, 6]
CliTrustOverride = Literal["trusted", "untrusted"]
TrustTier = Literal["trusted", "untrusted"]

# TS2 / D4 — executable repo-declared keys that may run only on trusted tier.
TIER_GATED_EXECUTABLE_FIELDS: frozenset[str] = frozenset(
    {"setup_script", "prepush_script", "stop_script"}
)

# The four documented ``trust.agentSandbox`` tiers. An unrecognised value is a
# configuration error, never a silent fall-back to ``dispatch``.
_AGENT_SANDBOX_TIERS: Final[frozenset[str]] = frozenset(
    {"never", "merged-only", "dispatch", "same-repo"}
)


def _tier_gated_field(*, default: Any = None, alias: str | None = None, **kwargs: Any) -> Any:
    extra = dict(kwargs.pop("json_schema_extra", {}) or {})
    extra["tier_gated"] = True
    return Field(default=default, alias=alias, json_schema_extra=extra, **kwargs)


# D4 / D8 / W6.2 — security/runtime and optional-feature models both use
# ``extra="forbid"``. The optional-feature one-release warning shim has ended
# (D8 flipped at pre-0.0.1; see ``docs/config-failure-policy.md``).
_SECURITY_RUNTIME_EXTRA: Literal["forbid"] = "forbid"
_OPTIONAL_FEATURE_EXTRA: Literal["forbid"] = "forbid"

_CREDENTIAL_ENV_NAME_RE: Final = re.compile(r"^[A-Z][A-Z0-9_]{0,100}$")
_REFUSED_CREDENTIAL_ENV_PREFIXES: Final = (
    "GITHUB_",
    "ACTIONS_",
    "RUNNER_",
    "INPUT_",
    "MERGECRAFT_",
)


class CredentialEnvError(ValueError):
    """Raised when an ``agents:`` entry's ``credentialEnv`` list is invalid."""


def _refused_credential_env_reason(name: str) -> str | None:
    """Return why *name* may not be a bound credential variable, or ``None``."""
    from mergecraft.utils.secrets import ALWAYS_STRIP_FROM_AGENT_ENV, is_safe_env_var

    if name in ALWAYS_STRIP_FROM_AGENT_ENV:
        return "it is a runner credential"
    if name.startswith(_REFUSED_CREDENTIAL_ENV_PREFIXES):
        return "it is reserved by the runner or mergeCraft"
    if is_safe_env_var(name):
        return "it is a non-secret passthrough variable"
    return None


def validate_credential_env(
    credential_env: object,
    model_chain: object,
    model: object,
    *,
    role: object = None,
) -> None:
    """Validate one ``credentialEnv`` list against its ``modelChain`` (D1, D10).

    A name must match ``^[A-Z][A-Z0-9_]{0,100}$``, must not be a runner
    credential or a safe passthrough, and the list must be present only beside
    a ``modelChain`` of the same length. Names may repeat. Only a reviewer
    binding dispatches a slot-bound chain, so any other role is refused.

    Raises:
        CredentialEnvError: The list is malformed, refused, or does not match.
    """
    if credential_env is None:
        return
    if role is not None and str(role).strip().lower() != "reviewer":
        raise CredentialEnvError(
            "credentialEnv is only supported on a reviewer binding: "
            f"role {str(role)!r} does not dispatch a bound model chain"
        )
    if model is not None:
        raise CredentialEnvError("credentialEnv cannot be combined with model: — remove one")
    if model_chain is None:
        raise CredentialEnvError("credentialEnv requires modelChain on the same agent entry")
    if not isinstance(credential_env, list):
        raise CredentialEnvError(
            f"credentialEnv must be a list of variable names, got {type(credential_env).__name__}"
        )
    if not isinstance(model_chain, (list, tuple)):
        raise CredentialEnvError("credentialEnv requires modelChain to be a list")
    if len(credential_env) != len(model_chain):
        raise CredentialEnvError(
            "credentialEnv must have the same length as modelChain: "
            f"got {len(credential_env)} credentialEnv names and "
            f"{len(model_chain)} modelChain models"
        )
    # A name that does not match the pattern can be a pasted credential: say where
    # it is, not what it is.
    for position, raw in enumerate(credential_env, start=1):
        if not isinstance(raw, str):
            raise CredentialEnvError(f"credentialEnv entry {position} must be a string")
        if not _CREDENTIAL_ENV_NAME_RE.match(raw):
            raise CredentialEnvError(
                f"credentialEnv entry {position} must match pattern ^[A-Z][A-Z0-9_]{{0,100}}$"
            )
        reason = _refused_credential_env_reason(raw)
        if reason is not None:
            raise CredentialEnvError(f"credentialEnv name {raw!r} is refused: {reason}")


class _OptionalFeatureModel(BaseModel):
    """Optional-feature config models: ``extra="forbid"`` (D8)."""

    model_config = ConfigDict(extra=_OPTIONAL_FEATURE_EXTRA, populate_by_name=True)


class ModeDefinition(_OptionalFeatureModel):
    """Custom / built-in mode selectable via ``select_mode``."""

    id: str = Field(description="Identifier used to select the mode.")
    name: str = Field(description="Display name for this mode.")
    description: str = Field(description="Explain when to use the mode.")
    prompt: str = Field(default="", description="Prompt text for this mode.")


class LearningsHeading(_OptionalFeatureModel):
    """TOC entry for a learnings markdown body (1-indexed line ranges)."""

    depth: HeadingDepth = Field(description="Markdown heading level.")
    title: str = Field(description="Text of the heading.")
    start_line: int = Field(
        description="First line of the section, counting from one.", alias="startLine"
    )
    end_line: int = Field(
        description="Last line of the section, counting from one.", alias="endLine"
    )


class StaticCheckDefinition(_OptionalFeatureModel):
    """A mechanical gate the repo declares for reviewers to run.

    ``command`` may contain a ``{files}`` token, replaced with the diff's changed
    paths. ``suffixes`` restricts the gate to diffs that touch matching files.
    """

    name: str = Field(description="Display name of the check.")
    command: str = Field(
        description="Command to run, optionally using {files} for changed paths.",
        json_schema_extra={"tier_gated": True},
    )
    suffixes: list[str] = Field(
        description="Run only when changed files have these suffixes.", default_factory=list
    )


class ProviderModelEntry(_OptionalFeatureModel):
    """One model registered on an operator provider (#479 / BC)."""

    id: str = Field(description="Model identifier accepted by the provider.")
    model_index: int = Field(
        description="Index of this model in the provider registry.", alias="modelIndex"
    )


class ProviderRegistryEntry(_OptionalFeatureModel):
    """One operator-registered LLM provider (#477 / BA)."""

    label: str = Field(description="Local name for this provider.")
    url: str | None = Field(default=None, description="Base URL of the provider API.")
    harness: str = Field(description="Runtime that connects to this provider.")
    env_index: int = Field(
        description="Index used to locate provider credentials.", alias="envIndex"
    )
    auth_kind: str | None = Field(
        description="Authentication method for this provider.", default=None, alias="authKind"
    )
    region: str | None = Field(default=None, description="Region used for provider policy checks.")
    models: list[ProviderModelEntry] = Field(
        description="Models registered with this provider.", default_factory=list
    )


class RedGreenReceiptSettings(_OptionalFeatureModel):
    """``ciEvidence.redGreen``: where a fix pull request's fail-then-pass receipt comes from.

    ``artifact`` is the workflow artifact that holds the receipt
    (``docs/red-green-receipts.md``); ``workflow`` is the repo-relative workflow file
    (``.github/workflows/…``) that is the only allowed uploader. The receipt counts
    only when a run of exactly that file, from this repository (never a fork),
    completed with ``success`` on the reviewed head commit and the pull request does
    not change that file. Honoured only from the pull request base (#1056).
    """

    artifact: str = Field(
        description="Artifact containing the fail-then-pass receipt.", min_length=1
    )
    workflow: str = Field(description="Workflow allowed to publish the receipt.", min_length=1)

    @field_validator("workflow")
    @classmethod
    def _repo_relative(cls, value: str) -> str:
        path = value.strip().removeprefix("./")
        if not path or path.startswith("/") or ".." in path.split("/"):
            msg = "workflow must be a repo-relative workflow file path"
            raise ValueError(msg)
        return path


class CiEvidenceSettings(_OptionalFeatureModel):
    """Which of the repo's *own* CI results mergeCraft may treat as evidence (#36).

    Both fields default empty, so a repo that declares no ``ciEvidence`` block
    sees identical behaviour and makes zero extra API calls (convention 9).

    ``gates`` maps a mergeCraft gate name — a ``staticChecks`` entry's ``name``,
    or a discovered Makefile target — to the exact GitHub check-run name that
    proves it. The mapping is explicit on purpose (D10): mergeCraft never infers
    that a check run *called* ``lint`` proves the ``lint`` gate, because a PR
    could add a workflow with any name it likes.

    ``sarifArtifacts`` lists workflow artifact names whose SARIF the reviewer may
    ingest as CI findings.

    ``coverageArtifacts`` lists workflow artifact names whose coverage reports
    (coverage.py JSON, lcov, or Cobertura) the reviewer may ingest as CRAP
    findings. Empty means no ingest and no extra API call (C-D2).

    ``mutationArtifacts`` lists workflow artifact names whose mutation reports
    (mutmut or Stryker JSON) the reviewer may ingest as survivor findings.
    Empty means no ingest and no extra API call (C-D2).

    ``revertProofArtifacts`` lists workflow artifact names whose revert-proof
    JSON receipts the reviewer may ingest as weak-test findings. Empty means
    no ingest and no extra API call (C-D2).

    Both attribute to changed functions, which resolves Python only: a report
    for a diff with no Python change records ``changed_function_language_unsupported``.

    ``redGreen`` declares the fail-then-pass receipt (:class:`RedGreenReceiptSettings`:
    the artifact and the one workflow allowed to upload it). Unset means no ingest and
    no extra API call; a fix pull request then has no proof (#1056). It is honoured
    only from the pull request base (``review_policy.red_green``).
    """

    gates: dict[str, str] = Field(
        description="Map local gate names to exact CI check names.", default_factory=dict
    )
    sarif_artifacts: list[str] = Field(
        description="Artifacts containing SARIF analyzer reports.",
        default_factory=list,
        alias="sarifArtifacts",
    )
    coverage_artifacts: list[str] = Field(
        description="Artifacts containing coverage reports.",
        default_factory=list,
        alias="coverageArtifacts",
    )
    mutation_artifacts: list[str] = Field(
        description="Artifacts containing mutation results.",
        default_factory=list,
        alias="mutationArtifacts",
    )
    revert_proof_artifacts: list[str] = Field(
        description="Artifacts containing revert proof receipts.",
        default_factory=list,
        alias="revertProofArtifacts",
    )
    red_green: RedGreenReceiptSettings | None = Field(
        description="Declare where to find fail-then-pass evidence.", default=None, alias="redGreen"
    )


class AnalyzerOverride(_OptionalFeatureModel):
    """Per-analyzer config override.

    ``rules`` and ``ignore`` are consumed only by the ``antislop`` in-process
    analyzer; other analyzers ignore those fields. ``landmines`` is consumed only
    by the ``oxlint`` analyzer when mergeCraft injects ``@interfere/landmines``.
    """

    enabled: bool | None = Field(default=None, description="Override whether this analyzer runs.")
    rules: dict[str, str] | None = Field(
        default=None, description="Override individual rules by identifier."
    )
    ignore: list[str] | None = Field(default=None, description="Paths this analyzer should ignore.")
    landmines: bool | None = Field(
        default=None, description="Override landmine detection for this analyzer."
    )

    @model_validator(mode="before")
    @classmethod
    def _normalize_yaml_rule_tokens(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        rules = data.get("rules")
        if not isinstance(rules, dict):
            return data
        normalized: dict[str, str] = {}
        for key, value in rules.items():
            if value is False:
                normalized[str(key)] = "off"
            elif value is not None:
                normalized[str(key)] = str(value)
        return {**data, "rules": normalized}


# W10.1 — every gate this plan introduces defaults to ``shadow`` (D12).
# The two-mode vocabulary is closed: ``shadow`` records the prediction
# without enforcing; ``enforce`` applies the action as a gate. D12
# exists to prevent a brand-new gate from blocking on day one; the
# default mode is the single switch that prevents it.
GateMode = Literal["shadow", "enforce"]
"""Whether a gate this plan introduced runs in shadow (predict+record)
or enforce (apply the action as a gate). Every gate introduced by this
plan defaults to ``shadow`` (D12)."""


class CoverageBandSettings(_OptionalFeatureModel):
    """Inclusive-lower CRAP band thresholds. ``severe`` has no exclusive upper bound."""

    watch: float = Field(default=5, description="Minimum score for the watch band.")
    elevated: float = Field(default=15, description="Minimum score for the elevated band.")
    crap: float = Field(default=30, description="Minimum score for the CRAP band.")
    severe: float = Field(default=50, description="Minimum score for the severe band.")


class CoverageSettings(_OptionalFeatureModel):
    """CRAP coverage evidence. Ships in ``shadow`` so scores never reach ``has_blockers`` (C-D5)."""

    mode: GateMode = Field(default="shadow", description="Record or enforce coverage evidence.")
    bands: CoverageBandSettings = Field(
        description="Set inclusive lower bounds for CRAP scores.",
        default_factory=CoverageBandSettings,
    )
    timeout_seconds: int = Field(
        description="Time limit for the coverage command in seconds.",
        default=300,
        alias="timeoutSeconds",
        gt=0,
    )


class MutationSettings(_OptionalFeatureModel):
    """Mutation survivor evidence. Ships in ``shadow`` so survivors never reach ``has_blockers`` (C-D5)."""

    mode: GateMode = Field(default="shadow", description="Record or enforce mutation evidence.")
    survivor_threshold: int = Field(
        description="Threshold for surviving mutants.", default=0, alias="survivorThreshold", ge=0
    )
    timeout_seconds: int = Field(
        description="Time limit for mutation testing in seconds.",
        default=300,
        alias="timeoutSeconds",
        gt=0,
    )
    max_mutants: int = Field(
        description="Maximum number of mutants to test.", default=50, alias="maxMutants", ge=1
    )
    path_allowlist: list[str] = Field(
        description="Restrict mutation testing to matching paths.",
        default_factory=list,
        alias="pathAllowlist",
    )


class RevertProofSettings(_OptionalFeatureModel):
    """Revert-proof weak-test evidence. Ships in ``shadow`` so rows never reach ``has_blockers`` (C-D5)."""

    mode: GateMode = Field(
        default="shadow", description="Record or enforce evidence from reverting the fix."
    )


UiProofSeverity = Literal["advisory", "blocking"]


class UiProofSettings(_OptionalFeatureModel):
    """Require visual proof when user-facing UI paths change (#ui-proof gate).

    Opt-in: ``enabled`` defaults to ``false``. When enabled, mergeCraft scans the
    pull request description and issue comments for a documented ``Evidence``
    block; see ``docs/ui-proof-evidence.md``.
    """

    enabled: bool = Field(
        default=False,
        description="Require visual proof for UI file changes.",
    )
    paths: list[str] = Field(
        default_factory=list,
        description="Globs for paths that count as UI (built-in defaults apply when empty).",
    )
    severity: UiProofSeverity = Field(
        default="advisory",
        description="``advisory`` is a Minor finding; ``blocking`` is Major.",
    )
    exempt_labels: list[str] = Field(
        default_factory=list,
        alias="exemptLabels",
        description="Pull request labels that skip the UI proof gate.",
    )


class GatesSettings(BaseModel):
    """Per-gate mode + override config (#46, #50, D12).

    The block is opt-in: a repo that does not declare one sees
    identical behaviour, and every gate runs in ``shadow`` by default.
    Enforcement is gated behind an explicit flip.

    The override is a rule-key -> action mapping that is layered on top
    of ``DEFAULT_GATE_POLICIES`` at the gate. Keys and values are both
    validated where the policy is resolved: a rule id that is not
    shipped is rejected, and a mis-spelled value is outside the closed
    action vocabulary. Neither silently widens the gate (W9.2).

    D4/W6.2 — ``extra="forbid"``: unknown keys are configuration errors.
    """

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    gate_action: GateMode = Field(default="shadow", description="Record or enforce gate actions.")
    thermostat: GateMode = Field(
        default="shadow",
        description=(
            "Reserved — no effect. The standalone runtime does not consume a "
            "gate thermostat today; setting it only logs a warning."
        ),
    )
    terminal_verdict: GateMode = Field(
        default="enforce", description="Record or enforce the final verdict policy."
    )
    jev: GateMode = Field(default="shadow", description="Record or enforce JEV decisions.")
    override: dict[str, str] = Field(
        description="Map gate rule identifiers to alternative actions.", default_factory=dict
    )


class AnalyzerPatternSettings(_OptionalFeatureModel):
    """Pattern backend selection for analyzer detection."""

    backend: str | None = Field(default=None, description="Engine to use for pattern analysis.")


DispatchMode = Literal["single", "ensemble", "shadow"]
RiskBand = Literal["low", "medium", "high"]


class LensTriggerOverride(BaseModel):
    """Declarative routing triggers for a registry lens entry (AP4)."""

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    categories: list[str] = Field(
        description="Change categories that activate this lens.", default_factory=list
    )
    min_risk_band: RiskBand | None = Field(
        description="Lowest risk band that activates this lens.", default=None, alias="minRiskBand"
    )


class AgentBindingOverride(BaseModel):
    """Partial override for one agent entry under ``agents:`` in config (AP1)."""

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    role: str | None = Field(default=None, description="Agent role for this binding.")
    lens: str | None = Field(default=None, description="Specialist perspective to apply.")
    after: str | None = Field(default=None, description="Agent that must run first.")
    model: str | None = Field(default=None, description="Preferred model for this agent.")
    model_chain: list[str] | None = Field(
        description="Ordered models to try for this agent.", default=None, alias="modelChain"
    )
    credential_env: list[str] | None = Field(
        default=None,
        alias="credentialEnv",
        description=(
            "One environment variable name per ``modelChain`` position. Position i "
            "runs with its provider's API-key variable taken from NAME[i], for that "
            "attempt only."
        ),
    )
    prompt_id: str | None = Field(
        description="Prompt template identifier.", default=None, alias="promptId"
    )
    prompt_version: str | None = Field(
        description="Version of the selected prompt.", default=None, alias="promptVersion"
    )
    budget: int | None = Field(default=None, description="Budget allocated to the agent.")
    timeout_s: int | None = Field(
        description="Timeout for this agent in seconds.", default=None, alias="timeoutS"
    )
    dispatch: DispatchMode | None = Field(default=None, description="When to dispatch the agent.")
    triggers: LensTriggerOverride | None = Field(
        default=None, description="Conditions that activate the lens."
    )
    required: bool = Field(
        default=False,
        description=(
            "Mark a secondary reviewer as required. Read only when "
            "``review.rosterRequired`` is ``marked``: a required reviewer that fails "
            "or times out makes the run inconclusive."
        ),
    )

    @field_validator("role", mode="before")
    @classmethod
    def _normalize_role(cls, value: object) -> object:
        if isinstance(value, str):
            from mergecraft.config.agent_roster import validate_role

            return validate_role(value)
        return value

    @model_validator(mode="after")
    def _check_credential_env(self) -> AgentBindingOverride:
        validate_credential_env(
            self.credential_env,
            self.model_chain,
            self.model,
            role=self.role,
        )
        return self


class AnalyzersSettings(BaseModel):
    """Catalog analyzer configuration block.

    D4/W6.2 — ``extra="forbid"``: unknown keys are configuration errors.
    """

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    enabled: bool = Field(default=True, description="Run static analyzers.")
    inline_budget: int = Field(
        description="Maximum number of inline analyzer findings.", default=8, alias="inlineBudget"
    )
    base_comparison: str = Field(
        description="How to compare against the base revision.",
        default="diff",
        alias="baseComparison",
    )
    overrides: dict[str, AnalyzerOverride] = Field(
        description="Settings keyed by analyzer name.", default_factory=dict
    )
    pattern: AnalyzerPatternSettings = Field(
        description="Select the pattern analysis engine.", default_factory=AnalyzerPatternSettings
    )
    # #39 / D13 — opt-in upload of analyzer findings to GitHub code scanning.
    # Off by default: a code-scanning alert is permanent and externally
    # visible, and the workflow also has to grant `security-events: write`
    # before the upload can succeed. The `sarif_upload` action input overrides
    # this in both directions when it is set (`resolve_sarif_upload_enabled`).
    sarif_upload: bool = Field(
        description="Upload analyzer results to GitHub code scanning.",
        default=False,
        alias="sarifUpload",
    )
    # #94 / S6 — change-impact extraction (impactPath), default off.
    # Produces a declaration-level reference-lead table for the diff at
    # review time. Off by default until the eval-bank corpus (#140) measures
    # its cost-to-benefit ratio.
    impact: bool = Field(
        description="Extract declaration references for change impact analysis.",
        default=False,
        alias="impact",
    )


class RoundBudgetsSettings(BaseModel):
    """Per-round budget multipliers for token, cost, tool-call, and subagent ceilings (RC12).

    Each entry is a multiplier applied to the resolved run bounds and subagent
    budget for that review round (1-based index). When the round index exceeds
    the list length, the final multiplier is reused. Default ``[1.0]`` preserves
    today's flat behaviour for consumers who do not opt in.
    """

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    multipliers: list[Annotated[float, Field(gt=0, le=10)]] = Field(
        description="Scale token, cost, tool and subagent ceilings for each round.",
        default_factory=lambda: [1.0],
        min_length=1,
    )


class ReviewCoverageSettings(BaseModel):
    """Changed-line coverage policy (``review.coverage``).

    ``onIncomplete`` decides what a run does when any changed hunk never reached the
    reviewer: ``inconclusive`` (the default) ends the run ``inconclusive`` (a ``neutral``
    check) even if the agent submitted a verdict; ``warn`` keeps the run's outcome and
    reports the gap. Under either value a fresh approval needs every changed hunk read:
    with a gap the ``mergecraft-approval`` check is ``neutral`` and an ``approve``
    verdict is published as a comment, not as an APPROVE review. Blockers win either way.
    """

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    on_incomplete: Literal["inconclusive", "warn"] = Field(
        description="How to report a review that missed changed hunks.",
        default="inconclusive",
        alias="onIncomplete",
    )


FastPathRecognizer = Literal["pinBump", "prose", "whitespace", "generated", "commentOnly"]


class FastPathPinBumpSettings(BaseModel):
    """``review.fastPath.pinBump``: which checks must have passed before a pin bump skips.

    ``requireChecks`` names the check runs; ``trustedCheckApps`` names the GitHub Apps
    whose runs may satisfy them. A check-run name is chosen by whatever created the run,
    so a name is only verification when the run's ``app.slug`` is one the operator
    trusts. Without at least one trusted App the pin bump never skips.
    ``github-actions`` is refused on purpose: the job names in a ``pull_request``
    workflow come from the head ref, which the pull request author controls.
    """

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    require_checks: list[str] = Field(
        description="Checks that must pass before skipping a pin update.",
        default_factory=list,
        alias="requireChecks",
    )
    trusted_check_apps: list[str] = Field(
        description="GitHub Apps trusted to report the required checks.",
        default_factory=list,
        alias="trustedCheckApps",
    )


class FastPathLiteSettings(BaseModel):
    """``review.fastPath.lite``: one capped LLM call for a matched-but-not-skipped diff.

    Off by default. When ``enabled`` (in the operator's base-side config), a diff a
    recognizer matched but that is not in ``skipLlm``, or a pin bump whose verifying
    checks have not passed from a trusted App, gets a single non-streaming
    ``chat/completions`` call to the operator-registered OpenAI-compatible
    ``provider`` instead of the full review. ``provider`` is a registry label (or a
    ``label/model`` slug; ``model`` wins for the model). The cap is checked before
    the call: an upper-bound prompt estimate plus ``maxOutputTokens`` over
    ``tokenCap`` downgrades the run to a full review. A ``lite`` run never grants
    approval.
    """

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    enabled: bool = Field(
        default=False, description="Allow a single capped review call on qualifying changes."
    )
    provider: str = Field(default="", description="Registered provider for the lightweight call.")
    model: str = Field(default="", description="Model for the lightweight call.")
    token_cap: int = Field(
        description="Maximum combined prompt and output token estimate.",
        default=50_000,
        ge=4_000,
        le=200_000,
        alias="tokenCap",
    )
    max_output_tokens: int = Field(
        description="Maximum response length in tokens.",
        default=4_000,
        ge=1,
        alias="maxOutputTokens",
    )


def _default_reapproval_paths() -> list[str]:
    return ["CHANGELOG.md"]


class FastPathReapprovalSettings(BaseModel):
    """``review.fastPath.reapproval``: carry a trusted pass forward over changelog prose.

    Off by default, and only honoured with ``review.fastPath.enabled`` from the
    operator's base-side config. When the newest mergeCraft review of the pull request
    passed on an earlier head, and every PR-authored change since then is a prose edit
    to one of ``paths`` (a merge of the base branch included, as long as the base's own
    changes do not touch a reviewed file), the run issues the prior verdict for the new
    head with no LLM call. The prior pass only counts as a ``mergecraft-approval`` check
    run on that head published by a GitHub App named in ``trustedCheckApps``, for the
    same pull request, target branch and review policy. ``github-actions`` is refused:
    a ``pull_request`` workflow on the head ref can publish under that name.

    Args:
        enabled: Turn re-approval on. Default ``False``.
        paths: Exact repository-relative paths whose prose edit may be carried over.
            Default ``["CHANGELOG.md"]`` (the root changelog only).
        trusted_check_apps: GitHub App slugs whose ``mergecraft-approval`` check runs
            are a trusted prior pass. Empty means re-approval never applies.
    """

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    enabled: bool = Field(
        default=False, description="Allow reuse of an earlier approval for eligible changes."
    )
    paths: list[str] = Field(
        description="Paths eligible for reapproval.", default_factory=_default_reapproval_paths
    )
    trusted_check_apps: list[str] = Field(
        description="GitHub Apps trusted to publish prior checks.",
        default_factory=list,
        alias="trustedCheckApps",
    )


class FastPathSettings(BaseModel):
    """Deterministic pre-dispatch triage (``review.fastPath``), off by default.

    When ``enabled`` and read from the operator's **base** config, a diff that one of
    the opted-in recognizers (``skipLlm``) matches end to end skips the LLM review: the
    run posts the ``mergecraft`` check with the tier stated and leaves approval to a
    human. Anything else, and any doubt, is a full review. A pin bump additionally
    needs every ``pinBump.requireChecks`` check to have passed on the head SHA from a
    ``pinBump.trustedCheckApps`` GitHub App. With ``lite.enabled``, a matched diff that
    is not opted in (or an unverified pin bump) gets one capped LLM call instead of the
    full review; see :class:`FastPathLiteSettings`.
    """

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    enabled: bool = Field(default=False, description="Classify simple changes before full review.")
    skip_llm: list[FastPathRecognizer] = Field(
        description="Recognizers allowed to skip the model call.",
        default_factory=list,
        alias="skipLlm",
    )
    pin_bump: FastPathPinBumpSettings = Field(
        description="Verification policy for dependency pin updates.",
        default_factory=FastPathPinBumpSettings,
        alias="pinBump",
    )
    lite: FastPathLiteSettings = Field(
        description="Use one capped call for eligible changes.",
        default_factory=FastPathLiteSettings,
    )
    reapproval: FastPathReapprovalSettings = Field(
        description="Set when an earlier approval may be reused.",
        default_factory=FastPathReapprovalSettings,
    )


class FileGroupFanoutSettings(BaseModel):
    """Bounded read-only file-group fan-out on large diffs (``review.fileGroupFanout``).

    Off by default. When ``enabled``, a diff with at least ``min_files`` changed
    files **or** at least ``min_diff_lines`` added lines is split into at most
    ``max_groups`` balanced file groups, and mergeCraft dispatches one read-only
    reviewer per group server-side, after the primary reviewer and before the
    secondary roster. A failed group is a run-health note, never a failed review.

    Args:
        enabled: Turn the fan-out on. Default ``False``.
        max_groups: Upper bound on the group count, ``1``..``12``. Default ``6``.
        min_diff_lines: Added-line threshold that triggers the fan-out. Default ``800``.
        min_files: Changed-file threshold that triggers the fan-out. Default ``20``.
        binding: Registry agent id whose binding reviews each group; ``None``
            reuses the primary reviewer's binding.
        concurrency: Groups in flight at once, ``1``..``6``. Default ``1``
            (sequential).
        per_group_timeout_s: Seconds one group may run, ``1``..``900``, further
            capped by the binding's ``timeoutS`` and the remaining run budget; no
            bound can turn the cap off. Default ``600``.
        budget_share: Share of the run budget left when the fan-out starts that
            the whole fan-out may spend (above ``0``, at most ``0.9``; no minimum
            duration), so the secondary roster keeps the rest. Default ``0.5``.
    """

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    enabled: bool = Field(
        default=False, description="Enable parallel read-only reviews of file groups."
    )
    max_groups: int = Field(
        description="Maximum number of file groups.", default=6, alias="maxGroups", ge=1, le=12
    )
    min_diff_lines: int = Field(
        description="Minimum diff size in lines to consider grouping.",
        default=800,
        alias="minDiffLines",
        ge=0,
    )
    min_files: int = Field(
        description="Minimum number of files for grouping.", default=20, alias="minFiles", ge=0
    )
    binding: str | None = Field(default=None, description="Agent binding to use for group reviews.")
    concurrency: int = Field(
        description="Maximum simultaneous group reviews.", default=1, ge=1, le=6
    )
    per_group_timeout_s: int = Field(
        description="Time limit per group in seconds.",
        default=600,
        alias="perGroupTimeoutS",
        ge=1,
        le=900,
    )
    budget_share: float = Field(
        description="Fraction of the run budget available for group reviews.",
        default=0.5,
        alias="budgetShare",
        gt=0,
        le=0.9,
    )


class SplitReviewThreshold(BaseModel):
    """Only consider automatic planning above this many changed hunks."""

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    hunks: int = Field(
        description="Hunk count used to decide when to split.",
        default=400,
        strict=True,
        ge=1,
        le=50_000,
    )


class SplitReviewSettings(BaseModel):
    """Base-branch split policy, independent of advisory file-group fan-out.

    Only an explicit non-off mode permits manual split requests. The run ceiling
    need never exceed two attempts per part plus one integration review.
    """

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    mode: Literal["off", "manual", "shadow", "auto"] = Field(
        default="off", description="Choose how review splitting is activated."
    )
    threshold: SplitReviewThreshold = Field(
        description="Size at which to consider splitting a review.",
        default_factory=SplitReviewThreshold,
    )
    max_parts: int = Field(
        description="Maximum number of parts.",
        default=20,
        alias="maxParts",
        strict=True,
        ge=2,
        le=20,
    )
    concurrency: int = Field(
        description="Maximum parts reviewed at once.", default=2, strict=True, ge=1, le=20
    )
    max_runs: int = Field(
        description="Total run limit including retries and integration.",
        default=24,
        alias="maxRuns",
        strict=True,
        ge=1,
        le=41,
    )
    carry: Literal["off", "unchangedFiles"] = Field(
        default="off", description="Reuse evidence for unchanged files across revisions."
    )
    sizing: str = Field(
        default=".mergecraft/split-sizing.json",
        description="Repository-relative path to split sizing data.",
    )

    @field_validator("mode", "carry", mode="before")
    @classmethod
    def _yaml_off(cls, value: object) -> object:
        # PyYAML parses an unquoted off as False. Never coerce true or 0.
        return "off" if value is False else value

    @field_validator("sizing")
    @classmethod
    def _relative_sizing_path(cls, value: str) -> str:
        if (
            value != value.strip()
            or value.startswith("~")
            or not value.isprintable()
            or "\\" in value
            or ":" in value
            or any(part in {"", ".", ".."} for part in value.split("/"))
        ):
            raise ValueError("sizing must be a repository-relative file path")
        return value


class ReviewTriggerSettings(BaseModel):
    """Frequency of automatic pull-request reviews."""

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    frequency: Literal["everyPush", "oncePerPr", "onRequest"] = Field(
        default="everyPush", description="When to start automatic pull request reviews."
    )


class PathInstruction(_OptionalFeatureModel):
    """Extra review guidance for changed paths matching one glob."""

    glob: str = Field(description="Path pattern that selects the instruction.", min_length=1)
    text: str = Field(description="Instruction to apply to matching files.", min_length=1)

    @field_validator("glob")
    @classmethod
    def _relative_glob(cls, value: str) -> str:
        value = value.strip()
        if (
            not value
            or value.startswith("/")
            or "\\" in value
            or "\x00" in value
            or re.match(r"^[A-Za-z]:", value)
            or ".." in value.split("/")
        ):
            raise ValueError("glob must be repository-relative")
        return value

    @field_validator("text")
    @classmethod
    def _nonblank_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("instruction text must not be blank")
        return value


class MergeQueueSettings(BaseModel):
    """Dedicated GitHub Apps allowed to vouch for pull requests in a merge group."""

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    trusted_check_apps: list[str] = Field(
        description="GitHub Apps trusted to report component checks.",
        default_factory=list,
        alias="trustedCheckApps",
    )


class PromotionCreditSettings(BaseModel):
    """``review.promotionCredit``: do not re-read what a promotion's pull requests had reviewed.

    Off by default, and only honoured from the operator's base-side config. On a pull
    request whose head is one of ``headBranches`` in this repository, a changed file
    counts toward the coverage gate without being read again when every merge that
    touched it is a clean two-parent merge of a head that carries a passing
    ``mergecraft-approval`` check from a ``trustedCheckApps`` GitHub App, stamped for
    that branch. Any other file must still be read. The review itself always runs.

    Args:
        enabled: Turn promotion credit on. Default ``False``.
        head_branches: Integration branches whose promotion may earn credit.
        trusted_check_apps: GitHub App slugs whose approval checks vouch. Empty means
            no credit; ``github-actions`` is refused.
    """

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    enabled: bool = Field(
        default=False, description="Reuse review evidence for eligible promotions."
    )
    head_branches: list[str] = Field(
        description="Source branches eligible for promotion credit.",
        default_factory=list,
        alias="headBranches",
    )
    trusted_check_apps: list[str] = Field(
        description="GitHub Apps trusted to report prior checks.",
        default_factory=list,
        alias="trustedCheckApps",
    )


class RiskSettings(BaseModel):
    """PR risk grade mode (#1489). Resolved from the PR base, not the head."""

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    mode: Literal["deterministic", "jev"] = Field(
        default="deterministic", description="Choose the risk assessment mode."
    )


class ReviewBudgetTargetSettings(BaseModel):
    """Advisory review cost targets (#1494). All fields optional."""

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    tokens_p50: int | None = Field(
        description="Target median token count.", default=None, alias="tokensP50", gt=0
    )
    cost_usd_p50: float | None = Field(
        description="Target median cost in US dollars.", default=None, alias="costUsdP50", gt=0
    )
    wall_seconds_p50: float | None = Field(
        description="Target median elapsed time in seconds.",
        default=None,
        alias="wallSecondsP50",
        gt=0,
    )


class ReviewBudgetSettings(BaseModel):
    """Rolling trend checks against review spend (#1494)."""

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    target: ReviewBudgetTargetSettings = Field(
        description="Median targets for review resource use.",
        default_factory=ReviewBudgetTargetSettings,
    )
    window_size: int = Field(
        description="Number of runs in the measurement window.",
        default=20,
        alias="windowSize",
        ge=1,
    )


class MergeAttentionSettings(_OptionalFeatureModel):
    """Merge-attention grade display (#1609). Never affects gating."""

    enabled: bool = Field(
        default=True,
        description=(
            "Compute and show the merge-attention grade on the review summary and run "
            "record. Does not change approval, checks, or exit codes."
        ),
    )
    include_in_packet: bool = Field(
        default=True,
        alias="includeInPacket",
        description="Persist the grade on the merge evidence packet.",
    )
    display_in_summary: bool = Field(
        default=True,
        alias="displayInSummary",
        description="Append the grade block to the published review summary.",
    )
    user_facing_globs: list[str] = Field(
        default_factory=list,
        alias="userFacingGlobs",
        description=(
            "Extra path globs treated as user-facing for end-to-end proof (#1611). "
            "Merged with built-in defaults for UI, CLI, and public API paths."
        ),
    )
    perf_sensitive_globs: list[str] = Field(
        default_factory=list,
        alias="perfSensitiveGlobs",
        description=(
            "Extra globs for performance-sensitive changes requiring benchmark or "
            "profiling proof. Merged with built-in perf defaults."
        ),
    )


class PrecedentSettings(BaseModel):
    """Whether a finished review records earlier findings like the ones it published.

    ``shadow`` writes a file for the operator. No value shows precedent to the
    reviewer or the author, or lets it change a finding or a verdict.
    """

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    mode: Literal["off", "shadow"] = Field(
        default="off",
        description=(
            "Record earlier findings like the published ones in an artifact after the "
            "review. No review reads it. Honoured only from the PR base."
        ),
    )
    limit: int = Field(
        default=3,
        strict=True,
        ge=1,
        le=10,
        description="Maximum earlier findings recorded for each published finding.",
    )

    @field_validator("mode", mode="before")
    @classmethod
    def _yaml_off(cls, value: object) -> object:
        """Read YAML 1.1's bare ``off``, which arrives as ``False``."""
        return "off" if value is False else value


class ReviewSettings(BaseModel):
    """Review-depth knobs that are separate from analyzer placement (RC3, D2)."""

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    drafts: Literal["skip", "lite", "full"] = Field(
        default="skip", description="Choose how deeply to review draft pull requests."
    )
    triggers: ReviewTriggerSettings = Field(
        description="Control automatic review frequency.", default_factory=ReviewTriggerSettings
    )

    # RC3 / D2 — how many Critical/Major findings earn a verifier dispatch per run.
    # ``0`` means verify every eligible finding (no cap).
    verification_budget: int = Field(
        description="Maximum eligible findings to verify per run, or zero for all.",
        default=24,
        alias="verificationBudget",
        ge=0,
    )
    # Operator pin for the LLM judge (``mergecraft-verifier``) model identity.
    # ``None`` keeps the harness-keyed ``PINNED_JUDGE_MODELS`` default;
    # ``MERGECRAFT_JUDGE_MODEL`` in the environment wins over this value, so a
    # multi-rung CI workflow can pin the judge per rung. Recorded with every
    # verdict (``model_pinned=True``) and used as the verifier's default chain
    # head — it is advisory identity, never a gate.
    judge_model: str | None = Field(
        description="Default model for the verifier.", default=None, alias="judgeModel"
    )
    # RC10 / D7 — optional adversarial recall pass after aggregation (default off).
    recall_pass: bool = Field(
        description="Run an extra adversarial pass after aggregation.",
        default=False,
        alias="recallPass",
    )
    # Changed-line coverage gate (default: an incomplete run is ``inconclusive``).
    coverage: ReviewCoverageSettings = Field(
        description="Handle changed lines the reviewer did not read.",
        default_factory=ReviewCoverageSettings,
    )
    # Deterministic triage before dispatch (default off; base-side config only).
    fast_path: FastPathSettings = Field(
        description="Configure shortcuts for recognized changes.",
        default_factory=FastPathSettings,
        alias="fastPath",
    )
    merge_queue: MergeQueueSettings = Field(
        description="Set the trust policy for merge queue evidence.",
        default_factory=MergeQueueSettings,
        alias="mergeQueue",
    )
    # Files a promotion's own pull requests already had reviewed (default off; base-side only).
    promotion_credit: PromotionCreditSettings = Field(
        description="Reuse previous reviews during promotion.",
        default_factory=PromotionCreditSettings,
        alias="promotionCredit",
    )
    # Bounded read-only file-group fan-out on large diffs (default off).
    file_group_fanout: FileGroupFanoutSettings = Field(
        description="Split advisory work across groups of files.",
        default_factory=FileGroupFanoutSettings,
        alias="fileGroupFanout",
    )
    split_review: SplitReviewSettings = Field(
        description="Control review of large changes in parts.",
        default_factory=SplitReviewSettings,
        alias="splitReview",
    )
    precedent: PrecedentSettings = Field(
        description="Record earlier findings like the published ones.",
        default_factory=PrecedentSettings,
    )
    roster_required: Literal["all", "marked"] = Field(
        default="all",
        alias="rosterRequired",
        description=(
            "Which secondary reviewers the run needs. ``all`` (default): every configured "
            "reviewer is required, and any one that fails or times out makes the run "
            "inconclusive. ``marked``: only reviewers with ``required: true`` under "
            "``agents:`` count; any other failure is recorded as a degradation note."
        ),
    )
    # Globs whose changed files are kept out of the reviewer's diff (#1109). Read only
    # from the operator's side of a pull request (``mergecraft.review.ignore_paths``),
    # and merged with the ``ignore_paths`` Action input.
    ignore_paths: list[str] = Field(
        default_factory=list,
        alias="ignorePaths",
        description=(
            "Globs (``**`` supported) whose changed files are left out of the diff the "
            "reviewer sees and listed as not reviewed. Honoured only from the PR base."
        ),
    )
    ignore_path_defaults: bool = Field(
        default=True,
        alias="ignorePathDefaults",
        description=(
            "Also ignore changelogs, known dependency lockfiles (uv.lock, poetry.lock, "
            "Cargo.lock, yarn.lock, Gemfile.lock, composer.lock, pnpm-lock.yaml, "
            "package-lock.json, Pipfile.lock, go.sum) "
            "and minified files. An entirely ignored change containing a dependency "
            "lockfile blocks approval for human review. ``false`` disables these defaults. "
            "A ``generated/`` directory is "
            "reviewed unless an ``ignorePaths`` glob names it."
        ),
    )
    # #1056 part 5 — labels that mark a pull request as a fix, which then needs a
    # fail-then-pass receipt (``ciEvidence.redGreen``). A conventional ``fix``
    # title is a fix whatever this lists; a configured list replaces the default.
    fix_labels: list[str] = Field(
        default_factory=lambda: ["bug", "fix"],
        alias="fixLabels",
        description=(
            "Label names (case-insensitive) that mark a pull request as a fix. A fix "
            "needs a proven fail-then-pass receipt to reach the low lane."
        ),
    )
    # RC12 — optional per-round budget taper (default flat).
    round_budgets: RoundBudgetsSettings = Field(
        description="Adjust resource budgets by round.",
        default_factory=RoundBudgetsSettings,
        alias="roundBudgets",
    )
    max_review_rounds: int = Field(
        default=3,
        alias="maxReviewRounds",
        ge=0,
        description=(
            "After this many mergeCraft review rounds on one PR, post one "
            "'reconsider the approach' finding and keep reviewing only the "
            "new diff. Never auto-approves because of the cap; 0 disables."
        ),
    )
    mcp_servers: list[dict[str, Any]] = Field(
        default_factory=list,
        alias="mcpServers",
        description=(
            "Optional read-only consumer MCP servers attached during trusted review "
            "(#620). Local stdio only; OAuth remotes, URL remotes, and write tools "
            "are rejected. Dropped on the untrusted tier."
        ),
    )
    instruction_bundle_byte_cap: int = Field(
        default=65536,
        alias="instructionBundleByteCap",
        ge=0,
        description=(
            "Maximum UTF-8 byte size for the rendered review instruction bundle "
            "(review skills, references, and repo instructions). Review skills and "
            "their references are retained first when truncation is required."
        ),
    )
    path_instructions: list[PathInstruction] = Field(
        default_factory=list,
        alias="pathInstructions",
        description="Additional review guidance scoped to changed repository paths.",
    )
    instruction_extra_filenames: list[str] = Field(
        default_factory=list,
        alias="instructionExtraFilenames",
        description=(
            "Additional repo-root filenames to treat as discovered instruction "
            "sources during review-context rendering (for example TEAM.md)."
        ),
    )
    budget: ReviewBudgetSettings = Field(
        description="Measure review costs against targets.", default_factory=ReviewBudgetSettings
    )
    merge_attention: MergeAttentionSettings = Field(
        description="Configure merge attention reporting.",
        default_factory=MergeAttentionSettings,
        alias="mergeAttention",
    )
    # Prototype: publish the review as a GitHub Pull Request Artifact (public
    # preview). Off by default; the ``review_artifacts`` Action input overrides
    # this in both directions. Publishing is best effort and never a gate.
    artifacts: bool = Field(
        default=False,
        alias="artifacts",
        description=(
            "Publish each completed review as a self-contained HTML artifact in "
            "the pull request's Artifacts tab, pinned to the reviewed commit. "
            "GitHub public preview; needs the Pull Request Artifacts feature "
            "preview and pull-requests: write. Best effort: failures never fail "
            "the review. The review_artifacts Action input overrides this."
        ),
    )


# Evidence keys a repository may declare a proof for under ``policy.evidence``.
# ``requirements`` and ``xrepo`` have their own in-run producers and take no
# declaration; any other key has no producer at all.
DECLARABLE_EVIDENCE_KEYS: Final[frozenset[str]] = frozenset(
    {"health_check", "rollback_plan", "contract_schema"}
)

# The Actions app posts the check runs of ``pull_request`` workflows, whose job
# names come from the head ref the pull request author controls.
_REFUSED_EVIDENCE_APPS: Final[frozenset[str]] = frozenset({"github-actions"})


class CheckRunProof(BaseModel):
    """``policy.evidence.<key>.checkRun``: a check run that proves an evidence key.

    The run counts only when it is completed with conclusion ``success``, carries
    exactly ``name``, is bound to the reviewed head commit and was posted by a
    GitHub App whose slug is in ``trustedApps``. ``github-actions`` is refused: the
    job names in a ``pull_request`` workflow come from the head ref, which the pull
    request author controls.
    """

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    name: str = Field(description="Check run that proves the requirement.", min_length=1)
    trusted_apps: list[str] = Field(
        description="GitHub Apps trusted to publish the check.", min_length=1, alias="trustedApps"
    )

    @field_validator("trusted_apps")
    @classmethod
    def _refuse_actions_app(cls, value: list[str]) -> list[str]:
        refused = sorted({app for app in value if app.strip().lower() in _REFUSED_EVIDENCE_APPS})
        if refused:
            msg = (
                "github-actions cannot be a trusted App for policy evidence: a "
                "pull_request workflow names its own jobs from the head ref, so its "
                f"check runs prove nothing about the pull request (got {', '.join(refused)})"
            )
            raise ValueError(msg)
        return value


class ArtifactProof(BaseModel):
    """``policy.evidence.<key>.artifact``: a workflow artifact holding a proof document.

    ``workflow`` is the repo-relative workflow file (``.github/workflows/…``) that is
    the only allowed uploader. The artifact counts only when a run of exactly that
    file, from this repository (never a fork), completed with ``success`` on the
    reviewed head commit, the pull request does not change that file, and the
    artifact holds one ``policy-evidence.json`` member of at most 64 KiB that names
    this key and that commit with ``status: ok``.
    """

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    name: str = Field(description="Name of the evidence artifact.", min_length=1)
    workflow: str = Field(description="Workflow allowed to produce the evidence.", min_length=1)

    @field_validator("workflow")
    @classmethod
    def _repo_relative(cls, value: str) -> str:
        path = value.strip().removeprefix("./")
        if not path or path.startswith("/") or ".." in path.split("/"):
            msg = "workflow must be a repo-relative workflow file path"
            raise ValueError(msg)
        return path


class EvidenceProducerSettings(BaseModel):
    """One ``policy.evidence.<key>`` declaration: exactly one of ``checkRun`` or ``artifact``."""

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    check_run: CheckRunProof | None = Field(
        description="Accept a check run as evidence.", default=None, alias="checkRun"
    )
    artifact: ArtifactProof | None = Field(
        default=None, description="Accept a workflow artifact as evidence."
    )

    @model_validator(mode="after")
    def _exactly_one_proof(self) -> EvidenceProducerSettings:
        if (self.check_run is None) == (self.artifact is None):
            msg = "declare exactly one proof: either checkRun or artifact"
            raise ValueError(msg)
        return self


class PolicySettings(BaseModel):
    """``policy``: how a repository proves the evidence its policy rules require.

    ``evidence`` maps an evidence key (``health_check``, ``rollback_plan``,
    ``contract_schema``) to the proof that satisfies it. Declarations are read from
    the base side, like the policy rules: the operator-owned settings snapshot, else
    ``.mergecraft/config.yaml`` at the base commit, never the pull request's own
    configuration; see ``docs/policy-evidence.md``.
    """

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    evidence: dict[str, EvidenceProducerSettings] = Field(
        description="Declare trusted evidence producers for policy requirements.",
        default_factory=dict,
    )

    @field_validator("evidence")
    @classmethod
    def _known_keys(
        cls, value: dict[str, EvidenceProducerSettings]
    ) -> dict[str, EvidenceProducerSettings]:
        unknown = sorted(set(value) - DECLARABLE_EVIDENCE_KEYS)
        if unknown:
            allowed = ", ".join(sorted(DECLARABLE_EVIDENCE_KEYS))
            msg = (
                f"no declared producer exists for {', '.join(unknown)}; "
                f"policy.evidence accepts {allowed}"
            )
            raise ValueError(msg)
        return value


# D5 / D9 / D15 — `tracing` block on `RepoSettings`. Additive-only, default off.
# The block is opt-in: a repo that does not declare one sees identical behaviour,
# identical performance, and zero egress (convention 9). See docs/TRACING.md.
# D15: no trust-related field; the doc states plainly that enabling a remote sink
# exports reviewed-repo content (W2.9 / W8.7).


class TraceSinkEntry(_OptionalFeatureModel):
    """One sink entry in ``tracing.sinks``.

    The ``_drop_unset`` serializer keeps the round-trip output identical to the
    YAML input: fields the operator never set are dropped from the dump (W1.1).
    Pydantic v2 only honours ``exclude_defaults`` from the outer
    ``model_dump(..., exclude_defaults=True)`` call, not from a nested model's
    ``model_config`` — so the filter is applied here at serialization time.

    The dump key may be an alias (when ``by_alias=True``) or the field name; the
    filter checks against ``__pydantic_fields_set__`` in both forms.
    """

    type: str = Field(description="Destination type for exported traces.")
    path: str | None = Field(default=None, description="Output path for local traces.")
    token_ref: str | None = Field(
        description="Reference to the authentication token.", default=None, alias="tokenRef"
    )
    project: str | None = Field(default=None, description="Destination tracing project.")
    region: Literal["us", "eu"] = Field(
        description="Destination region for traces.", default="us", alias="region"
    )
    endpoint: str | None = Field(default=None, description="URL to receive exported traces.")
    headers: dict[str, str] | None = Field(
        default=None, description="Additional headers sent to the destination."
    )

    @model_serializer(mode="wrap")
    def _drop_unset(self, handler: Any) -> dict[str, Any]:
        """Drop fields that were not explicitly set on this model instance."""
        fields_set = self.__pydantic_fields_set__
        return {
            key: value
            for key, value in handler(self).items()
            if key in fields_set or _field_name_for(self, key) in fields_set
        }


_SHORTHAND_LOCAL_FILES_DEFAULT_PATH = ".mergecraft/traces/"


def _field_name_for(model: BaseModel, alias_or_name: str) -> str:
    """Map a serialized key (alias or field name) to the underlying field name.

    ``__pydantic_fields_set__`` tracks field names, but ``model_dump(by_alias=True)``
    emits aliases. This helper translates either back to the field name so the
    "drop unset fields" filter works in both cases.
    """
    fields = type(model).model_fields
    if alias_or_name in fields:
        return alias_or_name
    for name, info in fields.items():
        if info.alias == alias_or_name:
            return name
    return alias_or_name


class TracingSettings(BaseModel):
    """Tracing configuration block — sinks, retention, redaction.

    The shorthand form ``tracing: {enabled: true, to: local_files}`` is parsed
    into the canonical ``sinks`` list at validation time (D9); only the list
    shape exists downstream.

    D4/W6.2 — ``extra="forbid"``. W6.4 — ``enabled`` is tri-state
    (``None`` = unset / defer; the tracer treats unset as off).

    OB2 / D6 — ``content`` selects the model-payload capture level
    (``off`` / ``metadata`` / ``redacted`` / ``full``, default
    ``redacted``). It is deliberately a plain ``str``: the closed vocabulary
    and the D7 untrusted cap live in
    ``tracing.content.resolve_content_capture`` so an invalid value fails
    safe to the default at resolution time rather than rejecting the whole
    config block, and ``MERGECRAFT_TRACING_CONTENT`` overrides it (env →
    configured → default). The D7 untrusted cap still applies unless an
    operator-owned ``exportUntrustedContent`` source is explicitly true
    (env ``MERGECRAFT_TRACING_EXPORT_UNTRUSTED_CONTENT``, Action input, or
    trusted / base YAML — not fork HEAD YAML).
    ``exclude_if`` keeps the W1.1 round-trip contract (cf.
    ``TraceSinkEntry._drop_unset``): a config that never mentions
    ``content`` dumps exactly as before — the field only serializes when it
    differs from the default.
    """

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    enabled: bool | None = Field(default=None, description="Collect review traces.")
    retention_days: int = Field(
        description="Number of days to retain traces.", default=30, alias="retentionDays", gt=0
    )
    sinks: list[TraceSinkEntry] = Field(
        description="Destinations for exported traces.", default_factory=list
    )
    redaction: bool = Field(
        default=True,
        description=(
            "Reserved — no effect. Export paths redact reviewed content before it "
            "leaves the runner regardless of this value; setting it only logs a warning."
        ),
    )
    content: str = Field(
        description="Choose which content to include in traces.",
        default="redacted",
        exclude_if=lambda value: value == "redacted",
    )
    export_untrusted_content: bool = Field(
        description="Permit export of content from untrusted runs.",
        default=False,
        alias="exportUntrustedContent",
        exclude_if=lambda value: value is False,
    )

    @model_validator(mode="before")
    @classmethod
    def _normalize_shorthand(cls, data: object) -> object:
        """Expand the ``to: <shorthand>`` form into the canonical ``sinks`` list.

        ``local_files`` expands to ``[{"type": "jsonl_file", "path": ".mergecraft/traces/"}]``;
        unknown shorthand values raise. The shorthand key is consumed and not
        preserved on the model — exactly one shape exists downstream.
        """
        if not isinstance(data, dict):
            return data
        shorthand = data.pop("to", None)
        if shorthand is None:
            return data
        if data.get("sinks"):
            return data
        if shorthand == "local_files":
            data["sinks"] = [{"type": "jsonl_file", "path": _SHORTHAND_LOCAL_FILES_DEFAULT_PATH}]
            return data
        msg = "unknown tracing shorthand: expected local_files"
        raise ValueError(msg)


SelfReviewLevel = Literal["off", "analyzers", "full"]
AgentSandboxLevel = Literal["never", "merged-only", "dispatch", "same-repo"]


class TrustSettings(BaseModel):
    """Operator trust knobs for same-repo ``pull_request_target`` (plan 13 D14, lane B D1)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    self_review: SelfReviewLevel = Field(
        default="off",
        alias="selfReview",
        description=(
            "off — default untrusted posture; analyzers — trusted-tier analyzers only; "
            "full — authority trust too (requires explicit CLI confirmation at write time)"
        ),
    )
    agent_sandbox: AgentSandboxLevel = Field(
        default="dispatch",
        alias="agentSandbox",
        description=(
            "never — always keep Codex sandboxed; merged-only — head SHA on default branch; "
            "dispatch (default) — workflow_dispatch on a non-fork head; "
            "same-repo — any non-fork head (fork heads always refuse)"
        ),
    )
    sandbox_trusted_authors: list[str] = Field(
        default_factory=list,
        alias="sandboxTrustedAuthors",
        description=(
            "Empty (default) — no additional author gate; agentSandbox tier alone decides "
            "whether the sandbox override is honoured. Non-empty — every commit in the PR "
            "head range must have both its author and committer email in this list "
            "(case-insensitive) or the override is refused, even on a tier that would "
            "otherwise grant it. Additive only — never widens what a tier grants."
        ),
    )

    @field_validator("agent_sandbox", mode="before")
    @classmethod
    def _coerce_agent_sandbox(cls, value: object) -> str:
        """Normalize a valid tier; refuse anything else (fail closed).

        A value an operator wrote to *remove* privilege (``off``, ``false``, a
        typo) must not be read as the default ``dispatch`` tier, which grants
        more than they asked for. Only the four documented tiers validate; the
        error names all four so the correction is obvious.
        """
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in _AGENT_SANDBOX_TIERS:
                return normalized
        msg = "trust.agentSandbox must be one of 'never', 'merged-only', 'dispatch', 'same-repo'"
        raise ValueError(msg)

    @field_validator("sandbox_trusted_authors", mode="before")
    @classmethod
    def _normalize_sandbox_trusted_authors(cls, value: object) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list):
            msg = "trust.sandboxTrustedAuthors must be a list of email strings"
            raise ValueError(msg)
        normalized: list[str] = []
        for entry in value:
            if not isinstance(entry, str):
                msg = "trust.sandboxTrustedAuthors entries must be strings"
                raise ValueError(msg)
            stripped = entry.strip().lower()
            if stripped:
                normalized.append(stripped)
        return normalized


class RunBoundsSettings(BaseModel):
    """Per-run budget and degradation ceilings (CC3 / N-05, R-08)."""

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    token_budget: int = Field(
        description="Token ceiling for the run.", default=2_000_000, alias="tokenBudget", gt=0
    )
    token_budget_tolerance: float = Field(
        default=0.10,
        alias="tokenBudgetTolerance",
        ge=0.0,
        description=(
            "Fraction above tokenBudget defining the advisory ceiling (default 10%). "
            "Token overages are reported without failing the review or stopping later reviewers, "
            "including at 0."
        ),
    )
    cost_budget_usd: float = Field(
        description="Cost ceiling for the run in US dollars.",
        default=3.0,
        alias="costBudgetUsd",
        gt=0,
    )
    tool_call_budget: int = Field(
        description="Maximum number of tool calls.", default=500, alias="toolCallBudget", gt=0
    )
    max_diff_lines: int = Field(
        description="Maximum number of diff lines.", default=50_000, alias="maxDiffLines", gt=0
    )
    context_retrieval_timeout_s: int = Field(
        description="Time allowed to retrieve context in seconds.",
        default=30,
        alias="contextRetrievalTimeoutS",
        gt=0,
    )
    cache_max_bytes: int = Field(
        description="Maximum cache size in bytes.",
        default=512 * 1024 * 1024,
        alias="cacheMaxBytes",
        gt=0,
    )


_JEV_PINNED_MODEL: Final[str] = "jev-1.13.0"
_JEV_FLOATING_ALIASES: Final[frozenset[str]] = frozenset({"jev-latest", "jev-preview"})
# Registered floors that no runtime call site reads; config may not set them.
_JEV_RETIRED_THRESHOLD_KEYS: Final[tuple[str, ...]] = (
    "align/v1.same_defect",
    "align/v1.is_withdrawn_reraise",
)
_JEV_PACK_IDS: Final[tuple[str, ...]] = (
    "unit/v1",
    "evidence/v1",
    "claim/v1",
    "align/v1",
    "lens/v1",
    # Retained criterion / repro pack ids.
    "criterion/v1",
    "repro/v1",
    "risk/v1",
)
_JEV_DEFAULT_BUDGET_TOKENS: Final[int] = 250_000


def _default_jev_packs() -> dict[str, bool]:
    return {pack_id: True for pack_id in _JEV_PACK_IDS}


class AdjudicatorSettings(BaseModel):
    """One adjudicator kind: whether it may run, and how independent it is.

    ``enabled`` is the approval gate — an adjudicator that is not enabled
    cannot assign corpus labels. ``independence`` describes how far the
    adjudicator stands from the labels it scores, and feeds the calibration
    bar; it never grants permission by itself.
    """

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    enabled: bool = Field(default=False, description="Allow this adjudicator to assign labels.")
    independence: Literal["independent", "model", "none"] = Field(
        default="none", description="How independent the adjudicator is from the labels it scores."
    )


def _default_adjudicators() -> dict[str, AdjudicatorSettings]:
    """Human approved and independent; model adjudicators off until opted in."""
    return {
        "human": AdjudicatorSettings(enabled=True, independence="independent"),
        "jev": AdjudicatorSettings(enabled=False, independence="model"),
        "llm": AdjudicatorSettings(enabled=False, independence="model"),
    }


class AdjudicationSettings(BaseModel):
    """Who may adjudicate eval corpus labels, and what that entitles (#736).

    Approval and claim strength are separate on purpose. Enabling ``jev`` or
    ``llm`` lets those adjudicators label cases, but
    ``require_for_calibration`` still decides whether the resulting labels can
    back a calibration claim. Self-adjudication is refused by
    ``mergecraft.evals.adjudication`` regardless of what this block says.
    """

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    adjudicators: dict[str, AdjudicatorSettings] = Field(
        description="Set approval and independence per adjudicator.",
        default_factory=_default_adjudicators,
    )
    # ``none`` is deliberately not offered: a bar of "no independence" would
    # let the existing agent-seeded corpus be published as calibrated, which is
    # exactly the claim this block exists to prevent configuration from making.
    require_for_calibration: Literal["independent", "model"] = Field(
        description="Minimum independence needed for calibration claims.",
        default="independent",
        alias="requireForCalibration",
    )

    @field_validator("adjudicators")
    @classmethod
    def _known_kinds_only(
        cls, value: dict[str, AdjudicatorSettings]
    ) -> dict[str, AdjudicatorSettings]:
        unknown = sorted(set(value) - {"human", "jev", "llm"})
        if unknown:
            msg = f"unknown adjudicator kind(s): {', '.join(unknown)}"
            raise ValueError(msg)
        filled = _default_adjudicators()
        filled.update(value)
        return filled


class JevSettings(BaseModel):
    """Opt-in Jev / System One block. Off by default (D4, D8).

    No credential, no config, and the default ``enabled: false`` change no
    review behaviour and make no network call. Thresholds default to the
    J1-calibrated ``unit/v1`` floors (D15).
    """

    model_config = ConfigDict(extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True)

    enabled: bool = Field(default=False, description="Enable JEV evaluation.")
    model: str = Field(default=_JEV_PINNED_MODEL, description="Model used for JEV evaluation.")
    budget_tokens: int = Field(
        description="Token budget for JEV evaluation.",
        default=_JEV_DEFAULT_BUDGET_TOKENS,
        alias="budgetTokens",
        gt=0,
    )
    packs: dict[str, bool] = Field(
        description="Evaluation packs to apply.", default_factory=_default_jev_packs
    )
    # D15 — floors recorded beside pack version and the J1 corpus rows.
    # Source of truth for corpus ids is ``jev.policy.iter_thresholds``.
    thresholds: dict[str, Annotated[float, Field(ge=0, le=1)]] = Field(
        description="Decision thresholds by category.",
        default_factory=lambda: {
            "unit/v1.certain": 0.9,
            "unit/v1.likely": 0.6,
            "lens/v1.likely": 0.6,
            "evidence/v1.relation": 0.5,
        },
    )
    # Per decision-model overrides of the floors above, keyed by versioned
    # model id. Empty by default, so every model reads ``thresholds``. No
    # entry is calibrated until it is fit and checked on human-adjudicated
    # labels (issues #1645, #736).
    thresholds_by_model: dict[str, dict[str, Annotated[float, Field(ge=0, le=1)]]] = Field(
        description="Model-specific threshold overrides.",
        default_factory=dict,
        alias="thresholdsByModel",
    )

    @field_validator("thresholds", mode="before")
    @classmethod
    def _discard_unwired_alignment_floors(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        result = dict(value)
        for key in _JEV_RETIRED_THRESHOLD_KEYS:
            if key in result:
                result.pop(key)
                logger.warning(
                    "retired Jev threshold {!r} has no runtime consumer and is ignored", key
                )
        return result

    @field_validator("thresholds")
    @classmethod
    def _validate_runtime_thresholds(cls, value: dict[str, float]) -> dict[str, float]:
        from mergecraft.jev.pack_registry import DEFAULT_THRESHOLDS

        unknown = sorted(set(value) - DEFAULT_THRESHOLDS.keys())
        if unknown:
            raise ValueError(f"unknown Jev threshold(s): {', '.join(unknown)}")
        certain = value.get("unit/v1.certain", DEFAULT_THRESHOLDS["unit/v1.certain"])
        likely = value.get("unit/v1.likely", DEFAULT_THRESHOLDS["unit/v1.likely"])
        if certain < likely:
            raise ValueError("unit/v1.certain must be greater than or equal to unit/v1.likely")
        return value

    @field_validator("thresholds_by_model")
    @classmethod
    def _validate_model_thresholds(
        cls, value: dict[str, dict[str, float]]
    ) -> dict[str, dict[str, float]]:
        from mergecraft.jev.pack_registry import DEFAULT_THRESHOLDS

        settable = DEFAULT_THRESHOLDS.keys() - set(_JEV_RETIRED_THRESHOLD_KEYS)
        for model, overrides in value.items():
            if not model or model != model.strip():
                raise ValueError("jev.thresholdsByModel keys must be non-empty model ids")
            if model in _JEV_FLOATING_ALIASES:
                raise ValueError(
                    f"jev.thresholdsByModel.{model}: use a versioned model id, not a floating alias"
                )
            unknown = sorted(set(overrides) - settable)
            if unknown:
                raise ValueError(
                    f"jev.thresholdsByModel.{model}: unknown Jev threshold(s): {', '.join(unknown)}"
                )
        return value

    @model_validator(mode="after")
    def _model_unit_floors_stay_ordered(self) -> JevSettings:
        from mergecraft.jev.pack_registry import DEFAULT_THRESHOLDS

        def effective(key: str, model: str) -> float:
            configured = self.threshold(key, model=model)
            return DEFAULT_THRESHOLDS[key] if configured is None else configured

        for model in self.thresholds_by_model:
            if effective("unit/v1.certain", model) < effective("unit/v1.likely", model):
                raise ValueError(
                    f"jev.thresholdsByModel.{model}: unit/v1.certain must be greater "
                    "than or equal to unit/v1.likely"
                )
        return self

    def threshold(self, key: str, *, model: str | None = None) -> float | None:
        """Return the configured floor for ``key`` as seen by one decision model.

        Lookup order: the ``thresholdsByModel`` entry for ``model``, then the
        shared ``thresholds`` map. A model with no entry, or an entry that does
        not name ``key``, reads the shared value, so an empty
        ``thresholdsByModel`` leaves every floor where it is today.

        Args:
            key: ``{pack_id}.{name}`` threshold key, e.g. ``unit/v1.certain``.
            model: Decision-model id. Defaults to the running ``jev.model``.

        Returns:
            float | None: The configured floor, or ``None`` when neither map
            names ``key`` and the caller should use its built-in default.
        """
        overrides = self.thresholds_by_model.get(self.model if model is None else model, {})
        if key in overrides:
            return overrides[key]
        return self.thresholds.get(key)

    @field_validator("model")
    @classmethod
    def _require_pinned_model(cls, value: str) -> str:
        pinned = value.strip()
        if pinned in _JEV_FLOATING_ALIASES:
            msg = "jev.model must be a versioned id (jev-1.13.0), not a floating alias"
            raise ValueError(msg)
        if pinned != _JEV_PINNED_MODEL:
            msg = f"jev.model must be the pinned id {_JEV_PINNED_MODEL}"
            raise ValueError(msg)
        return pinned

    @field_validator("packs")
    @classmethod
    def _fill_known_packs(cls, value: dict[str, bool]) -> dict[str, bool]:
        filled = _default_jev_packs()
        filled.update(value)
        return filled


class RepoSettings(BaseModel):
    """Per-repo runtime settings — local equivalent of upstream ``RepoSettings``.

    D4/W6.2 — ``extra="forbid"``: unknown top-level keys are configuration errors.
    A mistyped key can hold a credential, so an error never prints its input.
    """

    model_config = ConfigDict(
        extra=_SECURITY_RUNTIME_EXTRA, populate_by_name=True, hide_input_in_errors=True
    )

    @model_validator(mode="before")
    @classmethod
    def _discard_retired_preview_settings(cls, value: Any) -> Any:
        """Load old scaffolds without retaining retired runtime capabilities."""
        if not isinstance(value, dict):
            return value
        result = dict(value)
        for key in (
            "signedCommits",
            "signed_commits",
            "autoMergeEnabled",
            "auto_merge_enabled",
            "operatorPipeline",
            "operator_pipeline",
            "orchestrator",
            "pipeline",
            "verifyBehavior",
            "verify_behavior",
        ):
            if key not in result:
                continue
            retired = result.pop(key)
            if retired is not None and retired is not False and retired != "llm":
                logger.warning("retired config key {!r} has no effect and is ignored", key)
        return result

    schema_version: str = Field(
        description="Version used to interpret the configuration.",
        json_schema_extra={"internal": True},
        default=CONFIG_SCHEMA_VERSION,
        alias="schemaVersion",
    )
    # HA3 / D11 — explicit harness selection. When unset, ``utils/agent_resolve``
    # infers the runtime from the model slug (today's behaviour).
    harness: Literal["agents-sdk", "opencode", "codex", "claude", "gemini", "cursor"] | None = (
        Field(default=None, description="Runtime to use instead of inferring it from the model.")
    )
    # Slice 6 — fail an attempt that stops emitting stream events for this many
    # seconds. Distinct from the wall-clock attempt budget: a silent provider is
    # diagnosed as a stall (infra_error), not as a review that ran out of time.
    # ``0`` disables the watchdog. Fifteen minutes is well inside the 25-minute
    # per-attempt cap and far above any normal inter-event gap.
    agent_idle_timeout_s: int = Field(
        description="Seconds without stream events before a stall, or zero to disable.",
        default=900,
        alias="agentIdleTimeout",
        ge=0,
    )
    model: str | None = Field(default=None, description="Preferred model for a review.")
    models: list[str] | None = Field(default=None, description="List of available models.")
    model_fallbacks: dict[str, list[str]] | None = Field(
        description="Fallback chains keyed by model.", default=None, alias="modelFallbacks"
    )
    # #37 / W4 / D8 — ``model_pin`` opts into the "use exactly this model"
    # semantics: when ``True``, supplying ``model:`` (or ``MERGECRAFT_MODEL``)
    # collapses the chain to a single entry instead of prepending it as the
    # chain head. Default ``False`` keeps the chain-preserving behaviour the
    # wave introduces — see ``agents/resolution/chain.py::effective_model_chain``.
    model_pin: bool = Field(
        description="Restrict selection to the requested model.", default=False, alias="modelPin"
    )
    # W10.1 / #20 — when ``False``, a retryable failure of the primary model
    # is a ``configuration_error`` instead of silently advancing the chain.
    # Default ``True`` preserves today's fallback behaviour.
    allow_fallback: bool = Field(
        description="Try another model after a retryable failure.",
        default=True,
        alias="allowFallback",
    )
    modes: list[ModeDefinition] = Field(description="Custom review modes.", default_factory=list)
    setup_script: str | None = _tier_gated_field(
        description="Command to prepare the trusted workspace.", default=None, alias="setupScript"
    )
    prepush_script: str | None = _tier_gated_field(
        description="Command to run before pushing changes.", default=None, alias="prepushScript"
    )
    stop_script: str | None = _tier_gated_field(
        default=None,
        alias="stopScript",
        description=(
            "Reserved — no effect. Declared for trusted-tier gating but never "
            "executed by the standalone runtime; setting it only logs a warning."
        ),
    )
    # S1 / D10 — ``setup_failure_policy`` decides what a trusted-tier
    # ``setup_script`` failure means. Closed vocabulary
    # (``inconclusive`` | ``fail`` | ``warn``); default ``inconclusive``
    # matches D5 — the run maps to ``RunOutcome.inconclusive`` rather than
    # passing a review of an under-provisioned tree. Unknown values fail
    # closed via the action-input resolver (``apply_setup_overrides``).
    setup_failure_policy: Literal["inconclusive", "fail", "warn"] = Field(
        description="How to handle a failed setup command.",
        default="inconclusive",
        alias="setupFailurePolicy",
    )
    # S1 / F6 — wall-clock budget for ``setup_script`` in seconds.
    # Always applied (even with ``--notimeout``); never consumes the whole
    # run deadline. Resolved from ``INPUT_SETUP_TIMEOUT`` via
    # ``action.inputs.apply_setup_overrides`` so the same parser the
    # ``timeout`` input uses covers both.
    setup_timeout_s: int = Field(
        description="Time limit for setup in seconds.", default=600, alias="setupTimeout", gt=0
    )
    push: PushPermission = Field(
        default="restricted", description="Permission for push operations."
    )
    shell: ShellPermission = Field(
        default="restricted", description="Permission for shell commands."
    )
    pr_approve_enabled: bool = Field(
        description="Allow formal pull request approvals.", default=False, alias="prApproveEnabled"
    )
    # Login of the bot that publishes formal reviews. The Action sets
    # MERGECRAFT_REVIEWER_BOT_LOGIN per run; local ``findings ledger`` and
    # ``findings carryover`` have no such env and read this instead. Unset
    # means the job-token bot, ``github-actions[bot]``.
    reviewer_bot_login: str | None = Field(
        description="Bot login used to identify published reviews.",
        default=None,
        alias="reviewerBotLogin",
    )
    blast_radius_override: RuleSet = Field(
        default_factory=RuleSet,
        alias="blastRadiusOverride",
        description=(
            "Per-category blast-radius lane overrides and optional ``flagFileGlobs`` "
            "for feature-flag detection (#1489). Honoured from the PR base only."
        ),
    )
    risk: RiskSettings = Field(
        description="Configure risk assessment.", default_factory=RiskSettings
    )
    mode_instructions: dict[str, str] = Field(
        description="Additional instructions keyed by mode.",
        default_factory=dict,
        alias="modeInstructions",
    )
    static_checks: list[StaticCheckDefinition] = Field(
        description="Mechanical checks reviewers should run.",
        default_factory=list,
        alias="staticChecks",
    )
    # #36 / D10 — declared-only reuse of the repo's finished CI. Default empty:
    # no declaration, no substitution, no extra API call.
    ci_evidence: CiEvidenceSettings = Field(
        description="Map existing CI results to review evidence.",
        default_factory=CiEvidenceSettings,
        alias="ciEvidence",
    )
    coverage: CoverageSettings = Field(
        description="Configure coverage and complexity analysis.", default_factory=CoverageSettings
    )
    mutation: MutationSettings = Field(
        description="Configure mutation testing.", default_factory=MutationSettings
    )
    revert_proof: RevertProofSettings = Field(
        description="Configure evidence from reverting a fix.",
        default_factory=RevertProofSettings,
        alias="revertProof",
    )
    ui_proof: UiProofSettings = Field(
        description="Require visual proof when UI paths change.",
        default_factory=UiProofSettings,
        alias="uiProof",
    )
    analyzers: AnalyzersSettings = Field(
        description="Select static analysis behavior.", default_factory=AnalyzersSettings
    )
    review: ReviewSettings = Field(
        description="Configure review depth and scheduling.", default_factory=ReviewSettings
    )
    agents: dict[str, AgentBindingOverride] = Field(
        description="Override agent bindings by name.", default_factory=dict
    )
    learnings: str | None = Field(
        default=None, description="Repository learning notes in Markdown."
    )
    learnings_headings: list[LearningsHeading] = Field(
        description="Generated section index for repository learning notes.",
        json_schema_extra={"internal": True},
        default_factory=list,
        alias="learningsHeadings",
    )
    # D10 / W6.5 — opt-in auto-promote flag for new learning entries.
    # Default ``False`` (fail-closed): new entries land in the staging
    # section and only promote after an explicit approval call. Setting
    # this to ``True`` restores the legacy auto-promote behaviour for
    # trusted maintainer authors. See ``utils/learnings.py`` and #74.
    autopromote_learnings: bool = Field(
        description="Automatically promote eligible maintainer learning entries.",
        default=False,
        alias="autopromoteLearnings",
    )
    # W10.1 — gate-mode block. Every gate this plan introduces defaults
    # to ``shadow`` (D12). The override is layered on top of the default
    # policy at the gate; a mis-spelled value is rejected there.
    gates: GatesSettings = Field(
        description="Choose which gate decisions to enforce.",
        default_factory=GatesSettings,
        alias="gates",
    )
    # How the evidence policy rules require is proved (base-side only).
    policy: PolicySettings = Field(
        description="Set evidence requirements for policy decisions.",
        default_factory=PolicySettings,
    )
    trust: TrustSettings = Field(
        description="Configure trust boundaries.", default_factory=TrustSettings
    )
    env_allowlist: str | None = Field(
        description="Newline-separated variable names to pass to subprocesses, excluding credentials.",
        default=None,
        alias="envAllowlist",
    )
    # Extra GitHub logins (comma-separated) permitted to invoke mergeCraft by
    # comment even when ``comment.author_association`` is outside the trusted
    # set (D5 / W2.3). Default is empty = association gate only. Names are
    # matched case-insensitively against ``comment.user.login``.
    comment_invocation_allowlist: str | None = Field(
        description="Additional GitHub logins allowed to invoke reviews by comment, separated by commas.",
        default=None,
        alias="commentInvocationAllowlist",
    )
    xrepo_brief: str | None = Field(
        description="Context shared across repositories.", default=None, alias="xrepoBrief"
    )
    xrepo_learnings: str | None = Field(
        description="Learning notes shared across repositories.",
        default=None,
        alias="xrepoLearnings",
    )
    xrepo_learnings_headings: list[LearningsHeading] = Field(
        description="Generated section index for shared learning notes.",
        json_schema_extra={"internal": True},
        default_factory=list,
        alias="xrepoLearningsHeadings",
    )
    tracing: TracingSettings = Field(
        description="Configure trace collection and export.", default_factory=TracingSettings
    )
    jev: JevSettings = Field(description="Configure JEV evaluation.", default_factory=JevSettings)
    adjudication: AdjudicationSettings = Field(
        description="Set label approval and calibration rules.",
        default_factory=AdjudicationSettings,
    )
    run_bounds: RunBoundsSettings = Field(
        description="Limit resource use during a run.",
        default_factory=RunBoundsSettings,
        alias="runBounds",
    )
    enterprise: EnterpriseSettings = Field(
        description="Configure network and enterprise policies.", default_factory=EnterpriseSettings
    )
    # #477 / BA — operator provider registry (structure only; secrets in ``.env``).
    providers: list[ProviderRegistryEntry] = Field(
        description="Providers registered for this repository.", default_factory=list
    )
    providers_seeded: bool = Field(
        description="Track whether the initial providers have been seeded.",
        json_schema_extra={"internal": True},
        default=False,
        alias="providersSeeded",
    )
    # Highest ``envIndex`` freed by ``provider delete``; allocation never reuses it (D3).
    providers_env_index_high_water: NonNegativeInt = Field(
        description="Highest released credential index, retained to prevent reuse.",
        json_schema_extra={"internal": True},
        default=0,
        alias="providersEnvIndexHighWater",
    )

    @field_validator("push", "shell", mode="before")
    @classmethod
    def _normalize_permission(cls, value: object) -> object:
        if isinstance(value, str):
            return value.lower()
        return value


def _executable_drop_reason(field: str, source_label: str) -> str:
    if field == "setup_script":
        return f"skipped setup_script on untrusted tier ({source_label})"
    return f"dropped {field} on untrusted tier ({source_label})"


def build_executable_config_skip_reason(drops: dict[str, str]) -> str:
    """Combine per-key drop reasons for prompt threading (TS2 / F3 shape)."""
    if not drops:
        return ""
    if "setup_script" in drops:
        return drops["setup_script"]
    return "; ".join(sorted(drops.values()))


def apply_trust_tier_to_repo_settings(
    settings: RepoSettings,
    tier: TrustTier | str,
    *,
    source_label: str,
) -> tuple[RepoSettings, dict[str, str]]:
    """Drop tier-gated executable config when the review source is untrusted (D4)."""
    if tier == "trusted":
        return settings, {}

    drops: dict[str, str] = {}
    updates: dict[str, Any] = {}

    for field_name in TIER_GATED_EXECUTABLE_FIELDS:
        value = getattr(settings, field_name)
        if value is not None:
            drops[field_name] = _executable_drop_reason(field_name, source_label)
            updates[field_name] = None

    if settings.static_checks:
        stripped_checks: list[StaticCheckDefinition] = []
        for check in settings.static_checks:
            if check.command:
                key = f"static_checks.{check.name}.command"
                drops[key] = _executable_drop_reason(key, source_label)
                stripped_checks.append(check.model_copy(update={"command": ""}))
            else:
                stripped_checks.append(check)
        updates["static_checks"] = stripped_checks

    ent = settings.enterprise
    if ent.https_proxy or ent.no_proxy or ent.ca_file:
        drops["enterprise.network"] = (
            f"dropped enterprise proxy/CA on untrusted tier ({source_label})"
        )
        updates["enterprise"] = ent.model_copy(
            update={"https_proxy": "", "no_proxy": "", "ca_file": None}
        )

    from mergecraft.tracing.sink_trust import scrub_sink_destinations

    # Remote trace sink credentials and destinations are not executable config,
    # so they are logged here rather than reported in ``drops`` (which feeds the
    # agent's setup-skip reason).
    scrubbed_tracing, tracing_drops = scrub_sink_destinations(settings.tracing)
    if tracing_drops:
        logger.warning(
            "ignored repository tracing sink {} on untrusted tier ({})",
            ", ".join(tracing_drops),
            source_label,
        )
        updates["tracing"] = scrubbed_tracing

    if settings.review.mcp_servers:
        drops["review.mcp_servers"] = _executable_drop_reason("review.mcp_servers", source_label)
        review_update = updates.get("review", settings.review)
        updates["review"] = review_update.model_copy(update={"mcp_servers": []})

    if settings.review.artifacts:
        # Artifact publishing is an outward GitHub write configured by the
        # operator. A fork-controlled config must not switch it on; an explicit
        # ``review_artifacts: enabled`` Action input (operator-owned workflow)
        # still can.
        drops["review.artifacts"] = f"dropped review.artifacts on untrusted tier ({source_label})"
        review_update = updates.get("review", settings.review)
        updates["review"] = review_update.model_copy(update={"artifacts": False})

    if not updates:
        return settings, drops

    return settings.model_copy(update=updates), drops


class RepoInfo(BaseModel):
    """GitHub repository identity plus raw ``repos.get`` payload."""

    model_config = ConfigDict(extra="ignore")

    owner: str
    name: str
    data: dict[str, Any] = Field(default_factory=dict)


class RunContextData(BaseModel):
    """Local run context — settings from disk + GitHub ``repos.get`` (no API token mint)."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    repo: RepoInfo
    repo_settings: RepoSettings = Field(alias="repoSettings")
    api_token: str = Field(default="", alias="apiToken")
    oss: bool = False
    db_secrets: dict[str, str] | None = Field(default=None, alias="dbSecrets")


_DEFAULT_CONFIG_REL = Path(".mergecraft") / "config.yaml"
_LEARNINGS_REL = Path(".mergecraft") / "learnings.md"
_XREPO_LEARNINGS_REL = Path(".mergecraft") / "xrepo-learnings.md"
_XREPO_BRIEF_REL = Path(".mergecraft") / "xrepo-brief.md"

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")


def default_settings() -> RepoSettings:
    """Return upstream-matching default ``RepoSettings``."""
    return RepoSettings.model_validate(
        {
            "model": None,
            "models": None,
            "model_fallbacks": None,
            "modes": [],
            "setup_script": None,
            "prepush_script": None,
            "stop_script": None,
            "setup_failure_policy": "inconclusive",
            "setup_timeout_s": 600,
            "push": "restricted",
            "shell": "restricted",
            "pr_approve_enabled": False,
            "blast_radius_override": {},
            "mode_instructions": {},
            "static_checks": [],
            "analyzers": {},
            "learnings": None,
            "learnings_headings": [],
            "autopromote_learnings": False,
            "env_allowlist": None,
            "xrepo_brief": None,
            "xrepo_learnings": None,
            "xrepo_learnings_headings": [],
        }
    )


def parse_learnings_headings(body: str | None) -> list[LearningsHeading]:
    """Parse ATX headings (``#``-``######``) into TOC entries with 1-indexed ranges.

    Each heading's range starts at its own line and ends on the line before the
    next heading of equal or shallower depth (or EOF).
    """
    if not body:
        return []

    lines = body.splitlines()
    headings: list[tuple[int, int, str]] = []  # (line_1idx, depth, title)
    for idx, line in enumerate(lines, start=1):
        match = _HEADING_RE.match(line)
        if not match:
            continue
        depth = len(match.group(1))
        title = match.group(2).strip()
        if title:
            headings.append((idx, depth, title))

    if not headings:
        return []

    last_line = len(lines)
    result: list[LearningsHeading] = []
    for i, (start, depth, title) in enumerate(headings):
        end = last_line
        for j in range(i + 1, len(headings)):
            next_start, next_depth, _ = headings[j]
            if next_depth <= depth:
                end = next_start - 1
                break
        result.append(
            LearningsHeading.model_validate(
                {
                    "depth": depth,
                    "title": title,
                    "startLine": start,
                    "endLine": max(start, end),
                }
            )
        )
    return result


def _path_is_inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
    except (OSError, ValueError):
        return False
    else:
        return True


def _workspace_root(explicit: Path | None = None) -> Path:
    """Resolve the repo root for config and learnings paths.

    #573: the coverage gate re-points ``GITHUB_WORKSPACE`` at the base worktree
    it is measuring. When settings load from a *different* linked worktree of the
    same repo (cwd in the base tree, ``GITHUB_WORKSPACE`` at the head checkout),
    prefer the cwd worktree so each tree reads its own ``.mergecraft/config``.
    """
    if explicit is not None:
        return explicit
    cwd = Path.cwd()
    workspace_env = os.environ.get("GITHUB_WORKSPACE")
    if not workspace_env:
        return cwd
    workspace = Path(workspace_env)
    try:
        workspace_resolved = workspace.resolve()
        cwd_resolved = cwd.resolve()
    except OSError:
        return workspace
    if _path_is_inside(cwd, workspace) or cwd_resolved == workspace_resolved:
        return workspace
    # Lazy import: source_resolve → analyzers.trust → settings at module load.
    from mergecraft.utils.source_resolve import is_registered_git_worktree, resolve_git_common_dir

    cwd_common = resolve_git_common_dir(cwd_resolved)
    ws_common = resolve_git_common_dir(workspace_resolved)
    if (
        cwd_common is not None
        and ws_common is not None
        and cwd_common == ws_common
        and is_registered_git_worktree(cwd_resolved)
    ):
        return cwd_resolved
    return workspace


def _read_text(path: Path) -> str | None:
    """Read one learnings-adjacent text file, replacing undecodable bytes.

    The learnings files inform a review; a bad byte costs that byte, not the run.
    ``config.yaml`` is not read here and still fails closed on undecodable input.
    """
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        logger.warning("failed to read {}: {}", path, exc)
        return None


def _known_analyzer_ids_from_catalog() -> frozenset[str]:
    """Catalog ids without importing ``mergecraft.analyzers`` (avoids loguru re-init)."""
    catalog_dir = Path(__file__).resolve().parent.parent / "analyzers" / "catalog"
    if not catalog_dir.is_dir():
        return frozenset()
    return frozenset(path.stem for path in catalog_dir.glob("*.yaml"))


def _warn_unknown_analyzer_overrides(analyzers: dict[str, Any]) -> None:
    """Log override keys that do not match a bundled catalog id."""
    overrides = analyzers.get("overrides")
    if not isinstance(overrides, dict):
        return
    known = _known_analyzer_ids_from_catalog()
    for analyzer_id in overrides:
        if analyzer_id not in known:
            logger.warning("unknown analyzer id in config overrides: {}", analyzer_id)


def _value_differs_from_default(mapping: dict[str, Any], key: str, default: object) -> bool:
    """True when *mapping* sets *key* to something other than *default*."""
    if key not in mapping:
        return False
    return bool(mapping[key] != default)


def _warn_reserved_settings(raw: dict[str, Any]) -> None:
    """Log one warning per reserved key set to a non-default value.

    These settings validate and round-trip but have no consumer in the
    standalone runtime. They are kept rather than removed — a model with
    ``extra="forbid"`` would turn a key an existing consumer already has into
    a hard failure — so the warning is how the operator learns the key does
    nothing. ``modelIndex`` / ``providersSeeded`` have live readers and are
    deliberately not checked here.
    """
    reserved: list[str] = []
    gates = raw.get("gates")
    if isinstance(gates, dict) and _value_differs_from_default(gates, "thermostat", "shadow"):
        reserved.append("gates.thermostat")
    tracing = raw.get("tracing")
    if isinstance(tracing, dict) and _value_differs_from_default(tracing, "redaction", True):
        reserved.append("tracing.redaction")
    if _value_differs_from_default(raw, "stopScript", None):
        reserved.append("stopScript")
    for key in reserved:
        logger.warning(
            "reserved config key {!r} has no effect — it is accepted for "
            "forward compatibility and ignored by the runtime",
            key,
        )


def _merge_settings(raw: dict[str, Any] | None) -> RepoSettings:
    base = default_settings()
    if not raw:
        return base
    if isinstance(analyzers := raw.get("analyzers"), dict):
        _warn_unknown_analyzer_overrides(analyzers)
    _warn_reserved_settings(raw)
    overlay = RepoSettings.model_validate(raw)
    unset = overlay.model_dump(exclude_unset=True)
    if not unset:
        return base
    merged = {**base.model_dump(), **unset}
    return RepoSettings.model_validate(merged)


def load_learnings(
    *,
    root: Path | None = None,
    learnings_path: Path | str | None = None,
) -> tuple[str | None, list[LearningsHeading]]:
    """Load ``.mergecraft/learnings.md`` (or ``learnings_path``) and parse TOC."""
    from mergecraft.utils.learnings import load_learnings_text

    base = _workspace_root(root)
    path = Path(learnings_path) if learnings_path is not None else base / _LEARNINGS_REL
    body = load_learnings_text(path)
    if body is None:
        return None, []
    return body, parse_learnings_headings(body)


def load_repo_settings(
    path: Path | str | None = None,
    *,
    root: Path | None = None,
    load_learnings_files: bool = True,
) -> RepoSettings:
    """Load repo settings from path, ``MERGECRAFT_CONFIG``, or ``.mergecraft/config.yaml``.

    When no config file exists, returns ``default_settings()``; an explicit *path*
    or ``MERGECRAFT_CONFIG`` that names a missing file raises
    :class:`~mergecraft.config.yaml_unique.ConfigParseError`. Optionally merges
    learnings bodies + headings from ``.mergecraft/learnings.md`` (and xrepo files).
    """
    raw: dict[str, Any] | None = None
    if path is not None:
        candidate = Path(path)
        if not candidate.is_file():
            from mergecraft.config.yaml_unique import ConfigParseError

            # An explicitly named config that is missing must not fall back to defaults.
            raise ConfigParseError(f"config file not found: {candidate}")
        from mergecraft.config.layered import config_parse_error
        from mergecraft.config.yaml_unique import YamlLoadError, safe_load_unique

        try:
            loaded = safe_load_unique(candidate.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, YamlLoadError) as exc:
            # Fail closed: a config that cannot be parsed must not widen to defaults.
            raise config_parse_error(candidate, exc) from exc
        if loaded is None:
            raw = {}
        elif not isinstance(loaded, dict):
            msg = f"config must be a mapping, got {type(loaded).__name__}: {candidate}"
            raise config_parse_error(candidate, ValueError(msg))
        else:
            raw = migrate_config(loaded)
    else:
        from mergecraft.config.layered import load_layered_config_dict

        base = _workspace_root(root)
        layered = load_layered_config_dict(root=base)
        raw = layered if layered else None

    try:
        settings = _merge_settings(raw)
    except ValidationError as exc:
        from mergecraft.config.layered import resolve_config_sources

        files = (
            resolve_config_sources(_workspace_root(root)).files if path is None else [Path(path)]
        )
        note_config_files(exc, files)
        raise

    if not load_learnings_files:
        return settings

    base = _workspace_root(root)
    learnings, headings = load_learnings(root=base)
    xrepo_learnings = _read_text(base / _XREPO_LEARNINGS_REL)
    xrepo_brief = _read_text(base / _XREPO_BRIEF_REL)

    update: dict[str, Any] = {}
    if learnings is not None:
        update["learnings"] = learnings
        update["learnings_headings"] = headings
    if xrepo_learnings is not None:
        update["xrepo_learnings"] = xrepo_learnings
        update["xrepo_learnings_headings"] = parse_learnings_headings(xrepo_learnings)
    if xrepo_brief is not None:
        update["xrepo_brief"] = xrepo_brief

    if update:
        settings = settings.model_copy(update=update)
    return settings


def parse_cli_trust_override(raw: str | None) -> CliTrustOverride | None:
    """Parse the CLI-only ``--trust`` override (D3).

    Repo config cannot declare trust — this parser is for explicit operator
    flags on ``mergecraft review`` only.
    """
    if raw is None:
        return None
    value = raw.strip().lower()
    if not value:
        return None
    if value in {"trusted", "untrusted"}:
        return value  # type: ignore[return-value]  # — value verified against {"trusted","untrusted"} above
    msg = f"invalid --trust value: {raw!r} (expected trusted or untrusted)"
    raise ValueError(msg)
