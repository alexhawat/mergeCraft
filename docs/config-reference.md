# Repository configuration reference

Generated from the configuration schema by `make docs`. In `.mergecraft/config.yaml`, use nested mappings for dotted paths. `[]` denotes a list item and `*` a name you supply. Defaults apply inside each configured object.

A surviving mutant is evidence of a weak test. Finding zero survivors is not proof of correct behavior.

| Key | Type or choices | Default | Description |
|---|---|---|---|
| `harness` | agents-sdk / opencode / codex / claude / gemini / cursor or null | `null` | Runtime to use instead of inferring it from the model. |
| `agentIdleTimeout` | integer | `900` | Seconds without stream events before a stall, or zero to disable. |
| `model` | string or null | `null` | Preferred model for a review. |
| `models` | list of string or null | `null` | List of available models. |
| `modelFallbacks` | object or null | `null` | Fallback chains keyed by model. |
| `modelPin` | boolean | `false` | Restrict selection to the requested model. |
| `allowFallback` | boolean | `true` | Try another model after a retryable failure. |
| `modes` | list of object | `[]` | Custom review modes. |
| `modes[].id` | string | `required` | Identifier used to select the mode. |
| `modes[].name` | string | `required` | Display name for this mode. |
| `modes[].description` | string | `required` | Explain when to use the mode. |
| `modes[].prompt` | string | `""` | Prompt text for this mode. |
| `setupScript` | string or null | `null` | Command to prepare the trusted workspace. |
| `prepushScript` | string or null | `null` | Command to run before pushing changes. |
| `stopScript` | string or null | `null` | Reserved — no effect. Declared for trusted-tier gating but never executed by the standalone runtime; setting it only logs a warning. |
| `setupFailurePolicy` | inconclusive / fail / warn | `"inconclusive"` | How to handle a failed setup command. |
| `setupTimeout` | integer | `600` | Time limit for setup in seconds. |
| `push` | disabled / restricted / enabled | `"restricted"` | Permission for push operations. |
| `shell` | disabled / restricted / enabled | `"restricted"` | Permission for shell commands. |
| `prApproveEnabled` | boolean | `false` | Allow formal pull request approvals. |
| `reviewerBotLogin` | string or null | `null` | Bot login used to identify published reviews. |
| `blastRadiusOverride` | object | `see below` | Per-category blast-radius lane overrides and optional `flagFileGlobs` for feature-flag detection (#1489). Honoured from the PR base only. |
| `blastRadiusOverride.migrations` | object | `omitted` | Override the migration lane. |
| `blastRadiusOverride.migrations.lane` | low / medium / high | `omitted` | Review lane to require for this category. |
| `blastRadiusOverride.auth_security_payment` | object | `omitted` | Override the authentication, security and payments lane. |
| `blastRadiusOverride.auth_security_payment.lane` | low / medium / high | `omitted` | Review lane to require for this category. |
| `blastRadiusOverride.secrets_config_deployment` | object | `omitted` | Override the secrets, configuration and deployment lane. |
| `blastRadiusOverride.secrets_config_deployment.lane` | low / medium / high | `omitted` | Review lane to require for this category. |
| `blastRadiusOverride.generated_files` | object | `omitted` | Override the generated file lane. |
| `blastRadiusOverride.generated_files.lane` | low / medium / high | `omitted` | Review lane to require for this category. |
| `blastRadiusOverride.public_api_changes` | object | `omitted` | Override the public API change lane. |
| `blastRadiusOverride.public_api_changes.lane` | low / medium / high | `omitted` | Review lane to require for this category. |
| `blastRadiusOverride.dependency_changes` | object | `omitted` | Override the dependency change lane. |
| `blastRadiusOverride.dependency_changes.lane` | low / medium / high | `omitted` | Review lane to require for this category. |
| `blastRadiusOverride.source_without_tests` | object | `omitted` | Override the lane for source changes without tests. |
| `blastRadiusOverride.source_without_tests.lane` | low / medium / high | `omitted` | Review lane to require for this category. |
| `blastRadiusOverride.irreversible_infra` | object | `omitted` | Override the irreversible infrastructure lane. |
| `blastRadiusOverride.irreversible_infra.lane` | low / medium / high | `omitted` | Review lane to require for this category. |
| `blastRadiusOverride.review_config` | object | `omitted` | Override the review configuration lane. |
| `blastRadiusOverride.review_config.lane` | low / medium / high | `omitted` | Review lane to require for this category. |
| `blastRadiusOverride.flagFileGlobs` | list of string | `omitted` | File patterns used to detect feature flags. |
| `risk` | object | `see below` | Configure risk assessment. |
| `risk.mode` | deterministic / jev | `"deterministic"` | Choose the risk assessment mode. |
| `modeInstructions` | object | `{}` | Additional instructions keyed by mode. |
| `staticChecks` | list of object | `[]` | Mechanical checks reviewers should run. |
| `staticChecks[].name` | string | `required` | Display name of the check. |
| `staticChecks[].command` | string | `required` | Command to run, optionally using {files} for changed paths. |
| `staticChecks[].suffixes` | list of string | `[]` | Run only when changed files have these suffixes. |
| `ciEvidence` | object | `see below` | Map existing CI results to review evidence. |
| `ciEvidence.gates` | object | `{}` | Map local gate names to exact CI check names. |
| `ciEvidence.sarifArtifacts` | list of string | `[]` | Artifacts containing SARIF analyzer reports. |
| `ciEvidence.coverageArtifacts` | list of string | `[]` | Artifacts containing coverage reports. |
| `ciEvidence.mutationArtifacts` | list of string | `[]` | Artifacts containing mutation results. |
| `ciEvidence.revertProofArtifacts` | list of string | `[]` | Artifacts containing revert proof receipts. |
| `ciEvidence.redGreen` | object or null | `null` | Declare where to find fail-then-pass evidence. |
| `ciEvidence.redGreen.artifact` | string | `required` | Artifact containing the fail-then-pass receipt. |
| `ciEvidence.redGreen.workflow` | string | `required` | Workflow allowed to publish the receipt. |
| `coverage` | object | `see below` | Configure coverage and complexity analysis. |
| `coverage.mode` | shadow / enforce | `"shadow"` | Record or enforce coverage evidence. |
| `coverage.bands` | object | `see below` | Set inclusive lower bounds for CRAP scores. |
| `coverage.bands.watch` | number | `5.0` | Minimum score for the watch band. |
| `coverage.bands.elevated` | number | `15.0` | Minimum score for the elevated band. |
| `coverage.bands.crap` | number | `30.0` | Minimum score for the CRAP band. |
| `coverage.bands.severe` | number | `50.0` | Minimum score for the severe band. |
| `coverage.timeoutSeconds` | integer | `300` | Time limit for the coverage command in seconds. |
| `mutation` | object | `see below` | Configure mutation testing. |
| `mutation.mode` | shadow / enforce | `"shadow"` | Record or enforce mutation evidence. |
| `mutation.survivorThreshold` | integer | `0` | Threshold for surviving mutants. |
| `mutation.timeoutSeconds` | integer | `300` | Time limit for mutation testing in seconds. |
| `mutation.maxMutants` | integer | `50` | Maximum number of mutants to test. |
| `mutation.pathAllowlist` | list of string | `[]` | Restrict mutation testing to matching paths. |
| `revertProof` | object | `see below` | Configure evidence from reverting a fix. |
| `revertProof.mode` | shadow / enforce | `"shadow"` | Record or enforce evidence from reverting the fix. |
| `uiProof` | object | `see below` | Require visual proof when UI paths change. |
| `uiProof.enabled` | boolean | `false` | Require visual proof for UI file changes. |
| `uiProof.paths` | list of string | `[]` | Globs for paths that count as UI (built-in defaults apply when empty). |
| `uiProof.severity` | advisory / blocking | `"advisory"` | `advisory` is a Minor finding; `blocking` is Major. |
| `uiProof.exemptLabels` | list of string | `[]` | Pull request labels that skip the UI proof gate. |
| `analyzers` | object | `see below` | Select static analysis behavior. |
| `analyzers.enabled` | boolean | `true` | Run static analyzers. |
| `analyzers.inlineBudget` | integer | `8` | Maximum number of inline analyzer findings. |
| `analyzers.baseComparison` | string | `"diff"` | How to compare against the base revision. |
| `analyzers.overrides` | object | `{}` | Settings keyed by analyzer name. |
| `analyzers.overrides.*.enabled` | boolean or null | `null` | Override whether this analyzer runs. |
| `analyzers.overrides.*.rules` | object or null | `null` | Override individual rules by identifier. |
| `analyzers.overrides.*.ignore` | list of string or null | `null` | Paths this analyzer should ignore. |
| `analyzers.overrides.*.landmines` | boolean or null | `null` | Override landmine detection for this analyzer. |
| `analyzers.pattern` | object | `see below` | Select the pattern analysis engine. |
| `analyzers.pattern.backend` | string or null | `null` | Engine to use for pattern analysis. |
| `analyzers.sarifUpload` | boolean | `false` | Upload analyzer results to GitHub code scanning. |
| `analyzers.impact` | boolean | `false` | Extract declaration references for change impact analysis. |
| `review` | object | `see below` | Configure review depth and scheduling. |
| `review.drafts` | skip / lite / full | `"skip"` | Choose how deeply to review draft pull requests. |
| `review.triggers` | object | `see below` | Control automatic review frequency. |
| `review.triggers.frequency` | everyPush / oncePerPr / onRequest | `"everyPush"` | When to start automatic pull request reviews. |
| `review.verificationBudget` | integer | `24` | Maximum eligible findings to verify per run, or zero for all. |
| `review.judgeModel` | string or null | `null` | Default model for the verifier. |
| `review.recallPass` | boolean | `false` | Run an extra adversarial pass after aggregation. |
| `review.coverage` | object | `see below` | Handle changed lines the reviewer did not read. |
| `review.coverage.onIncomplete` | inconclusive / warn | `"inconclusive"` | How to report a review that missed changed hunks. |
| `review.fastPath` | object | `see below` | Configure shortcuts for recognized changes. |
| `review.fastPath.enabled` | boolean | `false` | Classify simple changes before full review. |
| `review.fastPath.skipLlm` | list of pinBump / prose / whitespace / generated / commentOnly | `[]` | Recognizers allowed to skip the model call. |
| `review.fastPath.pinBump` | object | `see below` | Verification policy for dependency pin updates. |
| `review.fastPath.pinBump.requireChecks` | list of string | `[]` | Checks that must pass before skipping a pin update. |
| `review.fastPath.pinBump.trustedCheckApps` | list of string | `[]` | GitHub Apps trusted to report the required checks. |
| `review.fastPath.lite` | object | `see below` | Use one capped call for eligible changes. |
| `review.fastPath.lite.enabled` | boolean | `false` | Allow a single capped review call on qualifying changes. |
| `review.fastPath.lite.provider` | string | `""` | Registered provider for the lightweight call. |
| `review.fastPath.lite.model` | string | `""` | Model for the lightweight call. |
| `review.fastPath.lite.tokenCap` | integer | `50000` | Maximum combined prompt and output token estimate. |
| `review.fastPath.lite.maxOutputTokens` | integer | `4000` | Maximum response length in tokens. |
| `review.fastPath.reapproval` | object | `see below` | Set when an earlier approval may be reused. |
| `review.fastPath.reapproval.enabled` | boolean | `false` | Allow reuse of an earlier approval for eligible changes. |
| `review.fastPath.reapproval.paths` | list of string | `["CHANGELOG.md"]` | Paths eligible for reapproval. |
| `review.fastPath.reapproval.trustedCheckApps` | list of string | `[]` | GitHub Apps trusted to publish prior checks. |
| `review.mergeQueue` | object | `see below` | Set the trust policy for merge queue evidence. |
| `review.mergeQueue.trustedCheckApps` | list of string | `[]` | GitHub Apps trusted to report component checks. |
| `review.promotionCredit` | object | `see below` | Reuse previous reviews during promotion. |
| `review.promotionCredit.enabled` | boolean | `false` | Reuse review evidence for eligible promotions. |
| `review.promotionCredit.headBranches` | list of string | `[]` | Source branches eligible for promotion credit. |
| `review.promotionCredit.trustedCheckApps` | list of string | `[]` | GitHub Apps trusted to report prior checks. |
| `review.fileGroupFanout` | object | `see below` | Split advisory work across groups of files. |
| `review.fileGroupFanout.enabled` | boolean | `false` | Enable parallel read-only reviews of file groups. |
| `review.fileGroupFanout.maxGroups` | integer | `6` | Maximum number of file groups. |
| `review.fileGroupFanout.minDiffLines` | integer | `800` | Minimum diff size in lines to consider grouping. |
| `review.fileGroupFanout.minFiles` | integer | `20` | Minimum number of files for grouping. |
| `review.fileGroupFanout.binding` | string or null | `null` | Agent binding to use for group reviews. |
| `review.fileGroupFanout.concurrency` | integer | `1` | Maximum simultaneous group reviews. |
| `review.fileGroupFanout.perGroupTimeoutS` | integer | `600` | Time limit per group in seconds. |
| `review.fileGroupFanout.budgetShare` | number | `0.5` | Fraction of the run budget available for group reviews. |
| `review.splitReview` | object | `see below` | Control review of large changes in parts. |
| `review.splitReview.mode` | off / manual / shadow / auto | `"off"` | Choose how review splitting is activated. |
| `review.splitReview.threshold` | object | `see below` | Size at which to consider splitting a review. |
| `review.splitReview.threshold.hunks` | integer | `400` | Hunk count used to decide when to split. |
| `review.splitReview.maxParts` | integer | `20` | Maximum number of parts. |
| `review.splitReview.concurrency` | integer | `2` | Maximum parts reviewed at once. |
| `review.splitReview.maxRuns` | integer | `24` | Total run limit including retries and integration. |
| `review.splitReview.carry` | off / unchangedFiles | `"off"` | Reuse evidence for unchanged files across revisions. |
| `review.splitReview.sizing` | string | `".mergecraft/split-sizing.json"` | Repository-relative path to split sizing data. |
| `review.precedent` | object | `see below` | Record earlier findings like the published ones. |
| `review.precedent.mode` | off / shadow | `"off"` | Record earlier findings like the published ones in an artifact after the review. No review reads it. Honoured only from the PR base. |
| `review.precedent.limit` | integer | `3` | Maximum earlier findings recorded for each published finding. |
| `review.rosterRequired` | all / marked | `"all"` | Which secondary reviewers the run needs. `all` (default): every configured reviewer is required, and any one that fails or times out makes the run inconclusive. `marked`: only reviewers with `required: true` under `agents:` count; any other failure is recorded as a degradation note. |
| `review.ignorePaths` | list of string | `[]` | Globs (`**` supported) whose changed files are left out of the diff the reviewer sees and listed as not reviewed. Honoured only from the PR base. |
| `review.ignorePathDefaults` | boolean | `true` | Also ignore changelogs, known dependency lockfiles (uv.lock, poetry.lock, Cargo.lock, yarn.lock, Gemfile.lock, composer.lock, pnpm-lock.yaml, package-lock.json, Pipfile.lock, go.sum) and minified files. An entirely ignored change containing a dependency lockfile blocks approval for human review. `false` disables these defaults. A `generated/` directory is reviewed unless an `ignorePaths` glob names it. |
| `review.fixLabels` | list of string | `["bug", "fix"]` | Label names (case-insensitive) that mark a pull request as a fix. A fix needs a proven fail-then-pass receipt to reach the low lane. |
| `review.roundBudgets` | object | `see below` | Adjust resource budgets by round. |
| `review.roundBudgets.multipliers` | list of number | `[1.0]` | Scale token, cost, tool and subagent ceilings for each round. |
| `review.maxReviewRounds` | integer | `3` | After this many mergeCraft review rounds on one PR, post one 'reconsider the approach' finding and keep reviewing only the new diff. Never auto-approves because of the cap; 0 disables. |
| `review.mcpServers` | list of object | `[]` | Optional read-only consumer MCP servers attached during trusted review (#620). Local stdio only; OAuth remotes, URL remotes, and write tools are rejected. Dropped on the untrusted tier. |
| `review.instructionBundleByteCap` | integer | `65536` | Maximum UTF-8 byte size for the rendered review instruction bundle (review skills, references, and repo instructions). Review skills and their references are retained first when truncation is required. |
| `review.pathInstructions` | list of object | `[]` | Additional review guidance scoped to changed repository paths. |
| `review.pathInstructions[].glob` | string | `required` | Path pattern that selects the instruction. |
| `review.pathInstructions[].text` | string | `required` | Instruction to apply to matching files. |
| `review.instructionExtraFilenames` | list of string | `[]` | Additional repo-root filenames to treat as discovered instruction sources during review-context rendering (for example TEAM.md). |
| `review.budget` | object | `see below` | Measure review costs against targets. |
| `review.budget.target` | object | `see below` | Median targets for review resource use. |
| `review.budget.target.tokensP50` | integer or null | `null` | Target median token count. |
| `review.budget.target.costUsdP50` | number or null | `null` | Target median cost in US dollars. |
| `review.budget.target.wallSecondsP50` | number or null | `null` | Target median elapsed time in seconds. |
| `review.budget.windowSize` | integer | `20` | Number of runs in the measurement window. |
| `review.mergeAttention` | object | `see below` | Configure merge attention reporting. |
| `review.mergeAttention.enabled` | boolean | `true` | Compute and show the merge-attention grade on the review summary and run record. Does not change approval, checks, or exit codes. |
| `review.mergeAttention.includeInPacket` | boolean | `true` | Persist the grade on the merge evidence packet. |
| `review.mergeAttention.displayInSummary` | boolean | `true` | Append the grade block to the published review summary. |
| `review.mergeAttention.userFacingGlobs` | list of string | `[]` | Extra path globs treated as user-facing for end-to-end proof (#1611). Merged with built-in defaults for UI, CLI, and public API paths. |
| `review.mergeAttention.perfSensitiveGlobs` | list of string | `[]` | Extra globs for performance-sensitive changes requiring benchmark or profiling proof. Merged with built-in perf defaults. |
| `review.artifacts` | boolean | `false` | Publish each completed review as a self-contained HTML artifact in the pull request's Artifacts tab, pinned to the reviewed commit. GitHub public preview; needs the Pull Request Artifacts feature preview and pull-requests: write. Best effort: failures never fail the review. The review_artifacts Action input overrides this. |
| `agents` | object | `{}` | Override agent bindings by name. |
| `agents.*.role` | string or null | `null` | Agent role for this binding. |
| `agents.*.lens` | string or null | `null` | Specialist perspective to apply. |
| `agents.*.after` | string or null | `null` | Agent that must run first. |
| `agents.*.model` | string or null | `null` | Preferred model for this agent. |
| `agents.*.modelChain` | list of string or null | `null` | Ordered models to try for this agent. |
| `agents.*.credentialEnv` | list of string or null | `null` | One environment variable name per `modelChain` position. Position i runs with its provider's API-key variable taken from NAME[i], for that attempt only. |
| `agents.*.promptId` | string or null | `null` | Prompt template identifier. |
| `agents.*.promptVersion` | string or null | `null` | Version of the selected prompt. |
| `agents.*.budget` | integer or null | `null` | Budget allocated to the agent. |
| `agents.*.timeoutS` | integer or null | `null` | Timeout for this agent in seconds. |
| `agents.*.dispatch` | single / ensemble / shadow or null | `null` | When to dispatch the agent. |
| `agents.*.triggers` | object or null | `null` | Conditions that activate the lens. |
| `agents.*.triggers.categories` | list of string | `[]` | Change categories that activate this lens. |
| `agents.*.triggers.minRiskBand` | low / medium / high or null | `null` | Lowest risk band that activates this lens. |
| `agents.*.required` | boolean | `false` | Mark a secondary reviewer as required. Read only when `review.rosterRequired` is `marked`: a required reviewer that fails or times out makes the run inconclusive. |
| `learnings` | string or null | `null` | Repository learning notes in Markdown. |
| `autopromoteLearnings` | boolean | `false` | Automatically promote eligible maintainer learning entries. |
| `gates` | object | `see below` | Choose which gate decisions to enforce. |
| `gates.gate_action` | shadow / enforce | `"shadow"` | Record or enforce gate actions. |
| `gates.thermostat` | shadow / enforce | `"shadow"` | Reserved — no effect. The standalone runtime does not consume a gate thermostat today; setting it only logs a warning. |
| `gates.terminal_verdict` | shadow / enforce | `"enforce"` | Record or enforce the final verdict policy. |
| `gates.jev` | shadow / enforce | `"shadow"` | Record or enforce JEV decisions. |
| `gates.override` | object | `{}` | Map gate rule identifiers to alternative actions. |
| `policy` | object | `see below` | Set evidence requirements for policy decisions. |
| `policy.evidence` | object | `{}` | Declare trusted evidence producers for policy requirements. |
| `policy.evidence.*.checkRun` | object or null | `null` | Accept a check run as evidence. |
| `policy.evidence.*.checkRun.name` | string | `required` | Check run that proves the requirement. |
| `policy.evidence.*.checkRun.trustedApps` | list of string | `required` | GitHub Apps trusted to publish the check. |
| `policy.evidence.*.artifact` | object or null | `null` | Accept a workflow artifact as evidence. |
| `policy.evidence.*.artifact.name` | string | `required` | Name of the evidence artifact. |
| `policy.evidence.*.artifact.workflow` | string | `required` | Workflow allowed to produce the evidence. |
| `trust` | object | `see below` | Configure trust boundaries. |
| `trust.selfReview` | off / analyzers / full | `"off"` | off — default untrusted posture; analyzers — trusted-tier analyzers only; full — authority trust too (requires explicit CLI confirmation at write time) |
| `trust.agentSandbox` | never / merged-only / dispatch / same-repo | `"dispatch"` | never — always keep Codex sandboxed; merged-only — head SHA on default branch; dispatch (default) — workflow_dispatch on a non-fork head; same-repo — any non-fork head (fork heads always refuse) |
| `trust.sandboxTrustedAuthors` | list of string | `[]` | Empty (default) — no additional author gate; agentSandbox tier alone decides whether the sandbox override is honoured. Non-empty — every commit in the PR head range must have both its author and committer email in this list (case-insensitive) or the override is refused, even on a tier that would otherwise grant it. Additive only — never widens what a tier grants. |
| `envAllowlist` | string or null | `null` | Newline-separated variable names to pass to subprocesses, excluding credentials. |
| `commentInvocationAllowlist` | string or null | `null` | Additional GitHub logins allowed to invoke reviews by comment, separated by commas. |
| `xrepoBrief` | string or null | `null` | Context shared across repositories. |
| `xrepoLearnings` | string or null | `null` | Learning notes shared across repositories. |
| `tracing` | object | `see below` | Configure trace collection and export. |
| `tracing.enabled` | boolean or null | `null` | Collect review traces. |
| `tracing.retentionDays` | integer | `30` | Number of days to retain traces. |
| `tracing.sinks` | list of object | `[]` | Destinations for exported traces. |
| `tracing.sinks[].type` | string | `required` | Destination type for exported traces. |
| `tracing.sinks[].path` | string or null | `null` | Output path for local traces. |
| `tracing.sinks[].tokenRef` | string or null | `null` | Reference to the authentication token. |
| `tracing.sinks[].project` | string or null | `null` | Destination tracing project. |
| `tracing.sinks[].region` | us / eu | `"us"` | Destination region for traces. |
| `tracing.sinks[].endpoint` | string or null | `null` | URL to receive exported traces. |
| `tracing.sinks[].headers` | object or null | `null` | Additional headers sent to the destination. |
| `tracing.redaction` | boolean | `true` | Reserved — no effect. Export paths redact reviewed content before it leaves the runner regardless of this value; setting it only logs a warning. |
| `tracing.content` | string | `"redacted"` | Choose which content to include in traces. |
| `tracing.exportUntrustedContent` | boolean | `false` | Permit export of content from untrusted runs. |
| `jev` | object | `see below` | Configure JEV evaluation. |
| `jev.enabled` | boolean | `false` | Enable JEV evaluation. |
| `jev.model` | string | `"jev-1.13.0"` | Model used for JEV evaluation. |
| `jev.budgetTokens` | integer | `250000` | Token budget for JEV evaluation. |
| `jev.packs` | object | `{"unit/v1": true, "evidence/v1": true, "claim/v1": true, "align/v1": true, "lens/v1": true, "criterion/v1": true, "repro/v1": true, "risk/v1": true}` | Evaluation packs to apply. |
| `jev.thresholds` | object | `{"unit/v1.certain": 0.9, "unit/v1.likely": 0.6, "lens/v1.likely": 0.6, "evidence/v1.relation": 0.5}` | Decision thresholds by category. |
| `jev.thresholdsByModel` | object | `{}` | Model-specific threshold overrides. |
| `adjudication` | object | `see below` | Set label approval and calibration rules. |
| `adjudication.adjudicators` | object | `{"human": {"enabled": true, "independence": "independent"}, "jev": {"enabled": false, "independence": "model"}, "llm": {"enabled": false, "independence": "model"}}` | Set approval and independence per adjudicator. |
| `adjudication.adjudicators.*.enabled` | boolean | `false` | Allow this adjudicator to assign labels. |
| `adjudication.adjudicators.*.independence` | independent / model / none | `"none"` | How independent the adjudicator is from the labels it scores. |
| `adjudication.requireForCalibration` | independent / model | `"independent"` | Minimum independence needed for calibration claims. |
| `runBounds` | object | `see below` | Limit resource use during a run. |
| `runBounds.tokenBudget` | integer | `2000000` | Token ceiling for the run. |
| `runBounds.tokenBudgetTolerance` | number | `0.1` | Fraction above tokenBudget defining the advisory ceiling (default 10%). Token overages are reported without failing the review or stopping later reviewers, including at 0. |
| `runBounds.costBudgetUsd` | number | `3.0` | Cost ceiling for the run in US dollars. |
| `runBounds.toolCallBudget` | integer | `500` | Maximum number of tool calls. |
| `runBounds.maxDiffLines` | integer | `50000` | Maximum number of diff lines. |
| `runBounds.contextRetrievalTimeoutS` | integer | `30` | Time allowed to retrieve context in seconds. |
| `runBounds.cacheMaxBytes` | integer | `536870912` | Maximum cache size in bytes. |
| `enterprise` | object | `see below` | Configure network and enterprise policies. |
| `enterprise.telemetry` | on / opt-out / off | `"on"` | Control telemetry for this repository. |
| `enterprise.httpsProxy` | string | `""` | Proxy URL for HTTPS connections. |
| `enterprise.noProxy` | string | `""` | Hosts that bypass the proxy. |
| `enterprise.caFile` | string or null | `null` | Path to additional trusted CA certificates. |
| `enterprise.allowedRegions` | list of string | `[]` | Regions allowed for provider requests. |
| `enterprise.retentionDays` | integer or null | `null` | Enterprise retention period in days. |
| `providers` | list of object | `[]` | Providers registered for this repository. |
| `providers[].label` | string | `required` | Local name for this provider. |
| `providers[].url` | string or null | `null` | Base URL of the provider API. |
| `providers[].harness` | string | `required` | Runtime that connects to this provider. |
| `providers[].envIndex` | integer | `required` | Index used to locate provider credentials. |
| `providers[].authKind` | string or null | `null` | Authentication method for this provider. |
| `providers[].region` | string or null | `null` | Region used for provider policy checks. |
| `providers[].models` | list of object | `[]` | Models registered with this provider. |
| `providers[].models[].id` | string | `required` | Model identifier accepted by the provider. |
| `providers[].models[].modelIndex` | integer | `required` | Index of this model in the provider registry. |

## Internal keys

mergeCraft maintains these values. Leave them unchanged.

| Key | Type or choices | Default | Description |
|---|---|---|---|
| `schemaVersion` | string | `"1.0.0"` | Version used to interpret the configuration. |
| `learningsHeadings` | list of object | `[]` | Generated section index for repository learning notes. |
| `learningsHeadings[].depth` | 1 / 2 / 3 / 4 / 5 / 6 | `required` | Markdown heading level. |
| `learningsHeadings[].title` | string | `required` | Text of the heading. |
| `learningsHeadings[].startLine` | integer | `required` | First line of the section, counting from one. |
| `learningsHeadings[].endLine` | integer | `required` | Last line of the section, counting from one. |
| `xrepoLearningsHeadings` | list of object | `[]` | Generated section index for shared learning notes. |
| `xrepoLearningsHeadings[].depth` | 1 / 2 / 3 / 4 / 5 / 6 | `required` | Markdown heading level. |
| `xrepoLearningsHeadings[].title` | string | `required` | Text of the heading. |
| `xrepoLearningsHeadings[].startLine` | integer | `required` | First line of the section, counting from one. |
| `xrepoLearningsHeadings[].endLine` | integer | `required` | Last line of the section, counting from one. |
| `providersSeeded` | boolean | `false` | Track whether the initial providers have been seeded. |
| `providersEnvIndexHighWater` | integer | `0` | Highest released credential index, retained to prevent reuse. |
