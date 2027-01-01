<!-- Generated header — sentinel blocks below are spliced by scripts/gen_reference_docs.py. -->

# Action reference

Complete `action.yml` input and output reference for the mergeCraft GitHub Action.

**Audience:** consumer

## Action inputs (`with:`)

<!-- BEGIN:action-inputs -->
The full input list:

| Input | Default | Description |
|-------|---------|-------------|
| `allow_pr_target_comments` | `false` | Opt-in to comment-driven invocation under `pull_request_target`. Default: false (refused). When set to `true`, comments from authors in {OWNER, MEMBER, COLLABORATOR} dispatch the agent even under `pull_request_target`. Set this only on workflows whose `if:` already gates comment triggers to trusted authors; leave it off everywhere else. |
| `analyzers` | `auto` | Analyzer execution tier: off (disabled), auto (detect + provision), full (baked image tools), or untrusted-only (trust-aware: run only analyzers that need no secrets, no network and no PR-authored command construction — trusted-tier and repo-native manifests are skipped with a named reason rather than failing). Under `pull_request_target` and fork-head pull requests, `auto` resolves to `untrusted-only`. An unrecognised value also resolves to `untrusted-only`, with a warning. Default: auto |
| `codex_sandbox` | _(unset)_ | Request Codex platform-sandbox policy for this run. Set to danger-full-access to ask mergeCraft to skip Codex's nested bubblewrap/Landlock sandbox when the runner is already isolated (for example inside a Docker container action). This input is a request only: trust.agentSandbox in the consuming repo's .mergecraft/config.yaml decides whether it is granted. Fork heads always refuse regardless of tier. mergeCraft's own shell/push controls are unaffected. See docs/trust-policy.md. |
| `cwd` | _(unset)_ | Working directory for the agent (defaults to GITHUB_WORKSPACE) |
| `discuss` | `disabled` | Enable replies to trusted human mentions in existing inline review threads on native pull_request_review_comment events. Use a separate Discuss workflow and a reviewer App or PAT. Defaults to disabled. |
| `ignore_paths` | _(empty)_ | Globs (newline- or comma-separated, `**` crosses directories) whose changed files are left out of the diff the reviewer sees. The review lists them as "not reviewed (ignored by config)". When every file is ignored, a changed dependency lockfile blocks approval for human review. Otherwise approval stays neutral unless a policy rule blocks it. Globs match the whole repository-relative path. Added to the built-in defaults (CHANGELOG.md, uv.lock, poetry.lock, Cargo.lock, yarn.lock, Gemfile.lock, composer.lock, pnpm-lock.yaml, package-lock.json, Pipfile.lock, go.sum and minified `*.min.js` / `*.min.css` files at any depth) and to `review.ignorePaths` from the base branch's `.mergecraft/config.yaml`; set `review.ignorePathDefaults: false` there to review the defaults. A `generated/` directory is reviewed unless a glob such as `**/generated/**` names it. Example: `host/evals/**/*.jsonl`. Default: empty (defaults only). |
| `logfire-token` | _(empty)_ | Direct logfire token. Wire from a `LOGFIRE_TOKEN` GitHub Actions secret (interpolated in your workflow YAML, not written literally here) so the secret never appears in the workflow file. Held at runtime only; never inlined into config dumps. |
| `model` | _(unset)_ | Model to use — a curated slug (e.g. anthropic/claude-opus, tokenhub/hy3, opencode-go/deepseek-v4.1-flash) or a raw models.dev specifier. Overrides repo settings. OpenAI-compatible gateways: set TOKENHUB_API_KEY (or MERGECRAFT_CUSTOM_PROVIDER_*), or register the provider under `providers:` and set LLM_PROVIDER_<N>_API_KEY. Default behaviour: the supplied `model:` becomes the **head** of the configured chain — the repo's `models:` list (and any `modelFallbacks:`) is retained as the tail and walked on credential miss or retryable failure. To restore the legacy "use exactly this model, suppress the chain" semantics, set `model_pin: enabled`. |
| `model_pin` | _(unset)_ | Choose the chain semantics for the `model:` input. Leave unset to follow the repository's `.mergecraft/config.yaml` `modelPin` setting. Set to `enabled` to collapse the chain to `[model]` (suppress the configured `models:` / `modelFallbacks:` fallbacks); set to `disabled` to force the chain-preserving behaviour for this run, overriding a repository `modelPin: true`. An explicit value here wins over the repository setting. |
| `otel-endpoint` | _(empty)_ | OTLP collector URL: e.g. `http://127.0.0.1:4318/v1/traces`. Wins over the config block. |
| `output_schema` | _(unset)_ | JSON Schema (draft-07) for structured output validation. |
| `prompt` | _(unset)_ | Prompt to send to the agent (string or JSON payload) |
| `prompt_file` | _(unset)_ | Path to a file (relative to GITHUB_WORKSPACE) whose contents are used as the prompt. Set exactly one of prompt or prompt_file. |
| `provider_api_key_env` | _(unset)_ | Name of an environment variable that holds the singleton provider's API key (e.g. `MY_PROVIDER_API_KEY`). mergeCraft reads this env var's value and exposes it to the harness as `MERGECRAFT_CUSTOM_PROVIDER_API_KEY`. Never inline the API key value here — reference the env-var *name* only (convention 7). Wire the secret via the workflow's `env:` block from a GitHub Actions secret named `MY_PROVIDER_API_KEY` (interpolated in your workflow YAML, not written literally here — a literal `secrets.*` expression inside this file's own description text fails action.yml validation, since `secrets` isn't a valid context for a composite action's metadata). |
| `provider_base_url` | _(unset)_ | Custom OpenAI-compatible base URL for the singleton provider (`MERGECRAFT_CUSTOM_PROVIDER_BASE_URL`). Use this to point Codex or OpenCode at a third-party OpenAI-compatible gateway without committing env-var names in workflow YAML. The indexed multi-provider form (`MERGECRAFT_CUSTOM_PROVIDER_{API_KEY,BASE_URL}_<N>` for `N >= 1`) is env-only and not exposed here — that path is for advanced multi-provider setups where `with:` cannot enumerate multiple entries. |
| `push` | _(unset)_ | Git push permission: disabled, restricted, or enabled. Production modes are review-only: mergeCraft refuses commit and push whatever the value, so no value grants write access. Default: restricted |
| `review_artifacts` | _(unset)_ | Publish each completed review as a self-contained HTML artifact in the pull request's Artifacts tab, pinned to the reviewed commit: enabled or disabled. When unset, `.mergecraft/config.yaml`'s `review.artifacts` decides (default false). GitHub Pull Request Artifacts are in public preview: the account must enable the "Pull Request Artifacts" feature preview, and the token needs pull-requests: write. Best effort only — a 403/404/422/5xx or any other failure logs a warning and skips the artifact; the review, checks and merge verdict are unchanged. Replaced on each publish under the stable name `mergecraft-review`. An unrecognised value resolves to disabled, with a warning. |
| `review_event` | _(unset)_ | Which GitHub review event mergeCraft publishes. `verdict` (default): the recorded verdict decides (APPROVE when approval is enabled, REQUEST_CHANGES, or COMMENT). `comment`: always a COMMENT review, and the run never resolves review threads — for an advisory reviewer that must not block or unblock a merge. Any other value fails the run as a configuration error. |
| `sarif_upload` | _(unset)_ | Upload catalog-analyzer findings to GitHub code scanning as SARIF 2.1.0: enabled or disabled. When unset, `.mergecraft/config.yaml`'s `analyzers.sarifUpload` decides (default false). Complementary evidence for when the review narrative is thin or findings overflow the inline comment budget — never a gate: an upload failure is logged and the run still completes. Requires `security-events: write` on the job, and code scanning to be available on the repository. Only findings from catalog analyzers that this run's trust tier, shell policy and `analyzers:` mode actually admitted are uploaded, after secret redaction. CI-sourced and agent-sourced findings are never uploaded. An unrecognised value resolves to disabled, with a warning. |
| `setup_failure_policy` | _(empty)_ | What happens when a trusted-tier `setupScript` fails (non-zero exit) or times out. `inconclusive` (default) maps the run to `RunOutcome.inconclusive` (a `neutral` check conclusion) — the run is treated as no-verdict, never a passing review of an under-provisioned tree. `fail` aborts the run as `RunOutcome.configuration_error` (the consumer has declared the failure is unrecoverable). `warn` reproduces the legacy continue-on-failure behaviour; the prompt still carries the failure text so the reviewing agent knows its tree may be partially provisioned. Unknown values fail closed as `configuration_error` (this is a security/runtime surface — `extra="forbid"` semantics). |
| `setup_timeout` | _(empty)_ | S1 / F6 — maximum wall-clock duration for `setupScript` (e.g. `5m`, `30s`, `1h`). A hanging install stalls the run otherwise. The setup runs as a session leader so its whole process tree is TERM→KILLed on timeout. Reusing `resolve_timeout_ms` — the same parser the `timeout` input uses. Default `10m` applies even when `timeout` is unset or `--notimeout`; setup never consumes the whole run budget. Note: `setupTimeout` must be strictly less than `timeout` (or the run aborts as `configuration_error`). Equal / larger budgets would let the setup script eat the whole run deadline; the agent is then given ≈1 ms and a setup timeout surfaces as `timed_out` instead of the `inconclusive` / `configuration_error` the setup policy was supposed to produce. Lower `setupTimeout` or raise `timeout` to satisfy the guard — see `config-failure-policy.md` for the runtime reason text. |
| `shell` | _(unset)_ | Shell permission: disabled, restricted, or enabled. |
| `status_checks` | _(unset)_ | Post mergecraft and mergecraft-approval check runs: disabled (default) or enabled. |
| `suggest_eval_add` | `disabled` | Opt-in: when enabled, log a logger.info suggestion to add the run to the eval bank when the run produced no positive findings, the trust tier is trusted, and the trigger is a re-review (not a fresh PR). Accepts disabled\|enabled (also true/false aliases). Default: disabled; mergeCraft never auto-adds. |
| `timeout` | _(unset)_ | Maximum run duration (e.g., 10m, 1h30m). Default: 1h |
| `token` | `${{ github.token }}` | GitHub-provided token with job-scoped permissions. |
| `tracing` | _(empty)_ | Tracing enablement: true / false. Wins over the .mergecraft/config.yaml `tracing.enabled` block when set. Unset defers to the config (default off). |
| `tracing-content` | _(empty)_ | Model-payload capture level: off, metadata, redacted, or full. Wins over MERGECRAFT_TRACING_CONTENT and tracing.content when set. Untrusted runs still cap at metadata unless tracing-export-untrusted-content is also true. Unset defers to config (default redacted). |
| `tracing-export-untrusted-content` | _(empty)_ | Allow prompt and completion bodies on untrusted (fork-PR) runs when the capture level emits bodies. Required to ship fork-PR content to Logfire. Fork-controlled repository config cannot lift this cap. Wins over MERGECRAFT_TRACING_EXPORT_UNTRUSTED_CONTENT. Default false; content full alone does not lift the cap. |
| `tracing-to` | _(empty)_ | Tracing shorthand: `local_files` / `logfire` / `otel`. Wins over the config block. The optional `[tracing]` extra is installed in the Action image; `logfire` needs a `LOGFIRE_TOKEN` secret wired via `logfire-token` below; `otel` requires an `otel-endpoint`. |
<!-- END:action-inputs -->

Behavioural note: `setup_failure_policy`'s and `setup_timeout`'s literal
`action.yml` default is an empty string (unset defers to the setup-script policy
described in [config failure policy](config-failure-policy.md)); the
*effective* runtime default when left unset is `inconclusive` and `10m`
respectively.

### When every changed file is ignored

A pull request whose every changed file matches `ignore_paths`, `review.ignorePaths`
or the built-in defaults skips the agent. The `evidence_packet` output records
`triage.tier: skip` with `triage.recognizer: ignorePaths`. A changed dependency
lockfile requires human review and fails `mergecraft-approval`, even if a custom
glob ignored it. Otherwise approval stays neutral unless policy blocks it.
The ignore decision uses
the base branch's configuration, so a pull request cannot add a glob that makes its
own files ignored. Instruction and skill files, a review skill's `references/` files,
agent configuration and `.mergecraft/` are never ignored, so a pull request that
changes one of them is reviewed whatever the globs say.

The starter job requires approval success on same-repository pull requests.
The hardened workflow's review job (`examples/workflows/mergecraft-hardened.yml`)
allows the neutral ignore-paths exception only when the skip is recorded in
this run's `evidence_packet` and the neutral approval check is
attributed to this run and head. The job log shows a notice such as
`nothing to review: all 2 changed files are ignored by review.ignorePaths; passing
without a review`, and the job summary says the pull request was not reviewed. Every
other `neutral` result still fails the job.

## Action outputs

<!-- BEGIN:action-outputs -->
| Output | Description |
|--------|-------------|
| `evidence_packet` | JSON body of this run's Merge Evidence Packet (#47) — the versioned, structured record of the findings, deterministic checks, blast-radius lane, self-assessment, and decision behind the review. Emitted via `$GITHUB_OUTPUT` as multiline JSON (not a filesystem path). Empty when the run had no pull request to attest to. To upload as an artifact, write the output to a file in a later step. Schema: `evidence-packet.md`. |
| `failover_eligible` | `true` when the run failed in a way the next reviewer vendor may not share (an expired subscription login, for example), so a cascade should hand the review to its next rung even though this rung emitted a `neutral` evidence packet. This is not `retryable`: re-running the same rung with the same credential cannot succeed. `false` otherwise. |
| `fix_brief` | Versioned JSON hand-off for a separate coding agent, including the reviewed commit and actionable/deferred findings. Findings are untrusted hypotheses to verify, never execution authority. Empty when a complete brief cannot be emitted. Validate and render with the experimental `mergecraft findings brief`; see `workflows.md#fix-hand-off`. mergeCraft stays review-only. |
| `result` | Set when the prompt requests it; required when output_schema is provided. |
| `verdict_diagnostic` | Closed VerdictDiagnostic code from the terminal-verdict policy path for this run. Empty when the run did not evaluate terminal protocol policy. |
<!-- END:action-outputs -->

## See also

- [CLI reference](cli.md)
- [Authentication](authentication.md)
- [Config failure policy](config-failure-policy.md)

## GitHub Enterprise endpoints

The GitHub client uses `GITHUB_API_URL` for REST requests and
`GITHUB_GRAPHQL_URL` for GraphQL requests. GitHub Actions supplies these values
for the runner's server. Outside Actions, set them when using a custom API
proxy. Without an explicit GraphQL URL, a REST base ending in `/api/v3` maps
to `/api/graphql`; other bases use `/graphql` beneath the configured API base.
