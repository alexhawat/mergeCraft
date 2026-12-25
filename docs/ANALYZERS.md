# Analyzer catalog

Shipped mergeCraft catalog analyzers. Rows are generated from manifests — run ``uv run python -m mergecraft.analyzers.catalog_docs`` to refresh.


> **Provider configuration (catalog slugs, credential detection, `mergecraft auth <provider>`) is documented in [Authentication](../docs/authentication.md).** This page is the *analyzer* catalog — the rows below are deterministic, manifest-driven tools (`actionlint`, `zizmor`, `ShellCheck`, `Hadolint`, …) the reviewer runs mechanically. Model providers are not analyzers; they live in the [Authentication table](../docs/authentication.md).

| id | category | languages | default | runtime | provisioning | trust | exclusive group | notes |
|----|----------|-----------|---------|---------|--------------|-------|-----------------|-------|
| `actionlint` | ci | — | auto | managed | pinned download | untrusted | — | — |
| `agentsec` | security | — | enabled | repo-native | repo-native | untrusted | — | — |
| `antislop` | quality | python, javascript, typescript | disabled | repo-native | repo-native | trusted | — | — |
| `ast-grep` | security | python, javascript, typescript, go, java, rust, c, cpp, yaml | auto | managed | pinned download | untrusted | pattern-scanner | Substrate for a future native policy engine — not built in C3. |
| `bandit` | security | python | auto | repo-native | repo-native | trusted | — | — |
| `basedpyright` | lint | python | auto | repo-native | repo-native | trusted | python-typecheck | — |
| `biome` | lint | javascript, typescript | auto | repo-native | repo-native | trusted | js-lint | — |
| `blinter` | lint | batch | auto | managed | declared unavailable | trusted | — | requires non-Linux runner — Windows batch lint not supported on Linux (C6) |
| `brakeman` | security | ruby | auto | repo-native | repo-native | trusted | — | — |
| `buf` | contract | — | auto | managed | pinned download | untrusted | — | — |
| `bundler-audit` | vuln | ruby | auto | repo-native | repo-native | trusted | — | — |
| `cargo-audit` | vuln | rust | auto | repo-native | repo-native | trusted | — | — |
| `cargo-deny` | license | rust | auto | repo-native | repo-native | trusted | — | — |
| `checkmake` | lint | make | auto | managed | not provisioned — repo install (trusted tier) or CI SARIF only | trusted | — | — |
| `checkov` | security | terraform, cloudformation | auto | managed | declared unavailable | untrusted | — | manifest-only — checkov binary not bundled for linux-amd64 (provisioning gap; use repo-native install or wait for pinned provenance) |
| `circleci` | lint | yaml | disabled | managed | not provisioned — repo install (trusted tier) or CI SARIF only | untrusted | — | — |
| `clang-tidy` | lint | c, cpp | disabled | container | declared unavailable | trusted | — | requires compile_commands.json — mergeCraft never guesses compiler flags (C4) |
| `clippy` | lint | rust | auto | repo-native | repo-native | trusted | rust-lint | — |
| `cppcheck` | lint | c, cpp | auto | managed | not provisioned — repo install (trusted tier) or CI SARIF only | trusted | — | — |
| `detekt` | lint | kotlin | auto | repo-native | repo-native | trusted | — | — |
| `dotenv-linter` | lint | — | disabled | managed | not provisioned — repo install (trusted tier) or CI SARIF only | trusted | — | Values never printed in findings. |
| `ember-template-lint` | lint | ember | auto | repo-native | repo-native | trusted | — | — |
| `eslint` | lint | javascript, typescript | auto | repo-native | repo-native | trusted | js-lint | — |
| `flake8` | lint | python | disabled | repo-native | repo-native | trusted | python-lint | Legacy opt-in — disabled by default; enable via config override. |
| `fortitude` | lint | fortran | auto | managed | declared unavailable | trusted | — | manifest-only — Fortitude not bundled on Linux runners (C6 out of scope) |
| `gherkin-lint` | lint | gherkin | disabled | repo-native | repo-native | trusted | — | Syntax/structure only — never runs scenarios or step definitions. Opt-in: runs the repo's own pinned gherkin-lint (no managed npm runtime). No .gherkin-lintrc → structure-only fallback config. |
| `golangci-lint` | lint | go | auto | managed | not provisioned — repo install (trusted tier) or CI SARIF only | trusted | go-lint | — |
| `govulncheck` | vuln | go | auto | repo-native | repo-native | trusted | — | — |
| `hadolint` | lint | docker | auto | managed | pinned download | untrusted | — | — |
| `htmlhint` | lint | html | auto | repo-native | repo-native | trusted | — | — |
| `infer` | security | java, c, cpp | disabled | container | declared unavailable | trusted | — | requires compilation database and build — container-only heavyweight (C4) |
| `jscpd` | quality | javascript, typescript, python | auto | repo-native | repo-native | trusted | — | — |
| `knip` | quality | javascript, typescript | auto | repo-native | repo-native | trusted | — | — |
| `languagetool` | lint | text | disabled | container | declared unavailable | trusted | — | manifest-only — LanguageTool runtime not bundled on Linux runners (C6 out of scope) |
| `luacheck` | lint | lua | auto | repo-native | repo-native | trusted | — | — |
| `markdownlint` | lint | markdown | auto | repo-native | repo-native | trusted | — | No markdownlint config → shipped fallback disables MD060 (table-column-style) only. |
| `mypy` | lint | python | auto | repo-native | repo-native | trusted | python-typecheck | — |
| `oasdiff` | contract | — | auto | managed | pinned download | untrusted | — | — |
| `opengrep` | security | python, javascript, typescript, go, java, ruby, rust, yaml | disabled | managed | pinned download | untrusted | pattern-scanner | — |
| `osv-scanner` | vuln | — | auto | managed | pinned download | untrusted | dependency-vuln | — |
| `oxlint` | lint | javascript, typescript | auto | repo-native | repo-native | trusted | js-lint | — |
| `phpcs` | lint | php | disabled | repo-native | repo-native | trusted | php-lint | Legacy opt-in — disabled by default; phpstan is the default PHP signal. |
| `phpmd` | lint | php | disabled | repo-native | repo-native | trusted | — | Legacy opt-in — disabled by default; phpstan is the default PHP signal. |
| `phpstan` | lint | php | auto | repo-native | repo-native | trusted | — | No phpstan.neon/neon.dist → runs at --level=0. |
| `pmd` | lint | java | auto | managed | not provisioned — repo install (trusted tier) or CI SARIF only | trusted | — | — |
| `presidio` | security | — | disabled | container | not provisioned — repo install (trusted tier) or CI SARIF only | trusted | — | Container-only; high-confidence entity types only. |
| `prisma-lint` | lint | prisma | auto | repo-native | repo-native | trusted | — | — |
| `psscriptanalyzer` | lint | powershell | auto | managed | declared unavailable | trusted | — | requires non-Linux runner — Windows/macOS only (C6 out of scope) |
| `pylint` | lint | python | disabled | managed | not provisioned — repo install (trusted tier) or CI SARIF only | trusted | python-lint | Legacy opt-in — disabled by default; enable via config override. |
| `pyright` | lint | python | auto | repo-native | repo-native | trusted | python-typecheck | — |
| `regal` | lint | rego | auto | managed | not provisioned — repo install (trusted tier) or CI SARIF only | trusted | — | — |
| `rubocop` | lint | ruby | auto | repo-native | repo-native | trusted | ruby-lint | — |
| `ruff` | lint | python | auto | repo-native | repo-native | trusted | python-lint | — |
| `self-silencing` | security | — | enabled | repo-native | repo-native | untrusted | — | In-process, diff-only: reports added suppression markers and loosened analyzer/linter config; a PR's own analyzer config is never applied to its own review. |
| `semgrep` | security | python, javascript, typescript, go, java, ruby, rust, yaml | enabled | managed | pinned PyPI version, no hash | untrusted | pattern-scanner | — |
| `shellcheck` | lint | shell | auto | managed | pinned download | untrusted | — | — |
| `shopify-theme-check` | lint | liquid | auto | repo-native | declared unavailable | trusted | — | manifest-only — Shopify Theme Check not bundled on Linux runners (C6 out of scope) |
| `smarty-lint` | lint | smarty | auto | repo-native | declared unavailable | trusted | — | manifest-only — Smarty Lint not bundled on Linux runners (C6 out of scope) *.tpl extension is ambiguous (Go templates, Terraform, Smarty) — enable only when .smarty-lint.json confirms Smarty intent. |
| `sqlfluff` | lint | sql | auto | managed | not provisioned — repo install (trusted tier) or CI SARIF only | trusted | — | Dialect is mandatory — skip when repo declares none. |
| `squawk` | migration | — | auto | managed | pinned download | untrusted | — | — |
| `stylelint` | lint | css | auto | repo-native | repo-native | trusted | — | — |
| `swiftlint` | lint | swift | auto | managed | declared unavailable | trusted | — | requires non-Linux runner — SwiftLint needs macOS (C6 out of scope) |
| `tflint` | lint | terraform | auto | managed | not provisioned — repo install (trusted tier) or CI SARIF only | untrusted | — | — |
| `trivy` | vuln | — | auto | managed | pinned download | untrusted | dependency-vuln | — |
| `trufflehog` | secrets | — | auto | managed | pinned download | untrusted | — | verify off by default; impossible on fork PRs (C2). |
| `tsc` | lint | typescript | auto | repo-native | repo-native | trusted | — | — |
| `typos` | lint | python, javascript, typescript, rust, go, markdown | auto | repo-native | repo-native | trusted | — | — |
| `vulture` | quality | python | auto | repo-native | repo-native | trusted | — | — |
| `yamllint` | lint | yaml | auto | managed | declared unavailable | untrusted | — | manifest-only — yamllint binary not bundled for linux-amd64 (provisioning gap; use repo-native install or wait for pinned provenance) |
| `zizmor` | ci | — | auto | managed | pinned download | untrusted | — | — |

## Runtime x shell x trust x mode

Which analyzers run is decided on four independent axes. Each can skip a
manifest with a named reason — a skip is an outcome, never a failure, and it
appears as an `unavailable` row in the Analyzers pre-merge summary.

- **shell** (`shell:` in the workflow) — may mergeCraft execute anything the
  PR could have written? Enforced by `evaluate_manifest_for_shell()`.
- **trust** (derived from the event) — `pull_request_target` and fork-head PRs
  are `untrusted`. Enforced by `evaluate_manifest_for_tier()`.
- **egress** (declared ``network_allowlist``) — on untrusted events
  (`pull_request_target` or a fork-head PR), an analyzer that declares a
  non-empty allowlist is skipped with a named *egress policy* reason rather
  than granted host networking or left to fail as `unavailable`. Trusted
  events (`workflow_dispatch`, same-repo `pull_request`) keep today's
  behaviour: a declared allowlist drops network isolation so
  `osv-scanner`, `trivy`, `govulncheck`, and `bundler-audit` can reach
  their upstreams. On runners where `ip netns`, veth, and iptables are
  available, an operator may opt into the host FORWARD backend only in
  a disposable credential-free isolated runtime by setting
  `MERGECRAFT_FILTERED_EGRESS_ISOLATED_RUNTIME=1` in its parent environment.
  It is not a repo config field or an Action input. The GitHub Action
  image typically lacks `CAP_NET_ADMIN` / `CAP_SYS_ADMIN` for that host
  path, so it falls back to a userspace backend (user+net namespace plus a
  parent TCP relay). That backend is refused when mergeCraft runs as root,
  because its user namespace maps root to root and the analyzer's
  privilege drop could not take effect (`build_analyzer_sandbox_argv_for_run()`
  raises, and the analyzer ends as `unavailable`). The Action image runs
  mergeCraft as root, so **in the Action container allowlisted network
  analyzers such as `osv-scanner` and `trivy` do not run on untrusted
  pull requests**; they run on trusted events, and on a non-root runner
  where the userspace backend is available.
  The host-FORWARD opt-in asserts external filesystem isolation; the
  network backend does not provide host filesystem confidentiality.
  Within either backend, untrusted allowlisted analyzers are confined to
  the *IP addresses* the declared hosts resolved to at setup time
  (sandbox enforcement, not `HTTP_PROXY`) — not the hostnames themselves.
  Enforcement is by IP, so a CDN-hosted allowlist entry admits every
  other domain that shares its IP, and setup-time resolution can drift
  from what the analyzer resolves inside the netns for a load-balanced
  upstream. A loopback CONNECT proxy in
  `tests/analyzers/support_allowlist_proxy.py` encodes the same hostname
  allowlist for unit tests. Enforced by
  `evaluate_analyzer_egress_policy()`, `filtered_egress_available()`,
  and `build_analyzer_sandbox_argv_for_run()`.
  Analyzer capabilities are dropped after mount setup, preventing
  namespace switching or enabling IPv6 again; on a root orchestrator the
  analyzers drop capabilities **and** UID. The isolated runtime must
  use direct `unshare`; sudo-based backends are refused because sudo
  cannot safely carry the private payload-environment descriptor.
  Namespace helpers receive a minimal trusted environment. Payload
  environment values travel through a private descriptor and are
  restored only after capabilities are dropped, never in process argv.
  Analyzer timeouts kill the namespace init process and its descendants.
  The runtime must provision tools and libraries readable without DAC override; private
  installs owned by another user are intentionally inaccessible.
  Host INPUT destinations
  are always denied, IPv6 is disabled, and
  allowed IPv4 destinations admit every port/protocol. DNS permits
  arbitrary query names to configured external IPv4 resolvers (TCP/UDP
  port 53); DNS tunneling and shared-IP domains remain limitations.
  Loopback-only host resolvers cannot serve a namespace; configure an
  external resolver explicitly. Sessions require operator-enabled IPv4
  forwarding and never change the host's forwarding setting. Cleanup
  only removes owned state; forced termination may require operator
  cleanup of named resources, rather than a sweep of other sessions.
- **mode** (`analyzers:` in the workflow) — `off | auto | full |
  untrusted-only`. Enforced by `evaluate_manifest_for_mode()` plus
  `resolve_selection_tier()`.

### What untrusted and trusted runs get

- **Untrusted tier** (fork heads, `pull_request_target`): analyzers run in a
  pid + net + mount namespace with the source read-only, a private tmpfs,
  capabilities dropped, memory and process limits, and a timeout that kills
  the whole namespace. If the runner cannot provide that isolation, the
  analyzer does not run: it is a named skip, or an `unavailable` row.
  Binaries come only from mergeCraft's pinned managed cache or a container;
  nothing under the checkout is probed or executed (`resolve_analyzer()`).
  Scanners read rules and configuration from mergeCraft's bundled files or
  the base revision, never from the PR head, and a PR that changes a scanner
  config, ignore or plugin file produces a `scanner-config-changed` finding
  (`scanner_config_change_findings()`).
  Analyzer selection and settings (`analyzers.*`, including
  `analyzers.pattern.backend` and the `sgconfig.yml` that enables ast-grep)
  come from the run's pinned settings, the base revision or built-in
  defaults; a change to `.mergecraft/config.yaml` or
  `.mergecraft/config.local.yaml` is reported as `scanner-config-changed` too.
  `osv-scanner` and `trivy` compare each dependency manifest with its copy in
  the base revision; companion `*.base.*` files in the tree are a baseline on
  the trusted tier only. Impact extraction pins ast-grep's root config.
  The withdrawn-findings list comes from the run's pinned learnings copy or,
  without one, from the base revision.
- **Trusted tier** (`workflow_dispatch`, same-repo `pull_request`): analyzers
  run in the orchestrator's trust domain, with no namespace, no network
  isolation and no resource limits (on a root orchestrator the payload still
  drops to the agent user with capabilities cleared), and may execute
  repo-authored tool configuration (for example linter plugins). The tier is a statement that
  the head is trusted, not a sandbox. Namespace wrapping and limits apply to
  a trusted run only when a filtered-egress session is in use.

On both tiers `osv-scanner` and `trivy` report the advisories a change
introduces. A dependency manifest that is new in the change is compared with
an empty baseline; one whose baseline cannot be read is still scanned and its
advisories are reported with novelty unknown; a manifest the change removes
leaves nothing to scan.

On macOS, `sandbox-exec` is the MCP-shell backend (reads limited to the
workspace, system paths and common toolchain directories, with the rest
of `$HOME` denied; workspace-only writes,
`.git` write denied, network denied). It is not an analyzer isolation
backend: Linux capability probes are skipped, untrusted analyzers are
refused before launch, and trusted analyzer argv is not wrapped.
Trusted local `--shell enabled` is an explicit execution permission, not
an isolation guarantee; incomplete isolation produces a warning.
Use `MERGECRAFT_DISPOSABLE_LINUX=1 make test-filtered-egress` as root
only on a disposable Linux runner to exercise the real kernel boundary.
This test cannot prove the standard Docker Action supports that boundary.

Under `shell: disabled`, eligible runtimes are `managed` and `container`.
Their argv is copied verbatim out of a manifest mergeCraft ships, and a binary
the repo provides may not stand in for the pinned one, so nothing the PR
authored is executed. `runtime: repo-native` stays withheld because it exists
to run the *repo's* tool against the *repo's* config.

| runtime | trust | `shell: disabled` | `shell: restricted` / `enabled` |
|---------|-------|-------------------|----------------------------------|
| `repo-native` (35) | `trusted` | withheld — `runtime` needs repo-provided tooling | runs on trusted events; skipped on untrusted |
| `repo-native` (2) | `untrusted` | withheld — `runtime` needs repo-provided tooling | runs |
| `managed` (12) | `trusted` | runs on trusted events; skipped with a reason on untrusted ones | runs on trusted events; skipped on untrusted |
| `managed` (17) | `untrusted` | **runs** (pinned binary only) | runs |
| `container` (4) | `trusted` | runs on trusted events; skipped with a reason on untrusted ones | runs on trusted events; skipped on untrusted |

One documented exception to the runtime row: `agentsec`, `antislop`, `self-silencing`. They declare
`runtime: repo-native` but `resolve_analyzer()` special-cases them before the
repo-binary preference is consulted and `run_adapter()` executes them
in-process — no subprocess, no argv, nothing the PR authored is run. The
runtime axis asks whether PR content could steer what executes; for these
the answer is no, so they stay eligible (#38).

`antislop` is `trust: trusted` and `default_enabled: false`. Enabling it via
`analyzers.overrides` on untrusted fork runs still no-ops when the trust axis
skips trusted-only analyzers — opt in only on trusted events.

### The `analyzers:` mode axis

`untrusted-only` runs only analyzers that need no secrets, no network and no
PR-authored command construction: manifest selection is evaluated at the
`untrusted` tier *and* the repo-tooling gate applies whatever the shell is.
On `pull_request_target` and fork-head pull requests, `auto` resolves to it
— a narrowing default, so a hardened workflow gets mechanical signal without
loosening `shell:`. An unrecognised `analyzers:` value resolves there too,
with a warning, rather than silently widening to `auto`.

`full` requests more provisioning; it is never a trust override, and cannot
re-admit a manifest the tier axis skipped.

Counts below are analyzers passing selection, out of 70 shipped, with
`shell: restricted` (the shell axis inert) so the mode axis is isolated.

| mode | trusted event | untrusted event (`pull_request_target`, fork) |
|------|---------------|-----------------------------------------------|
| **`off`** | surface not registered | surface not registered |
| **`auto`** | 70 of 70 | 19 of 70 — `auto` ⇒ `untrusted-only` |
| **`full`** | 70 of 70 | 19 of 70 |
| **`untrusted-only`** | 19 of 70 | 19 of 70 |

Passing these axes is necessary, not sufficient: a `container` manifest
is eligible but still reports `unavailable` wherever no container runtime is
present, and the 11 `declared_unavailable` manifests keep their own skip reason. In the shipped Action image that leaves the `pinned download` and `pinned PyPI version` rows as the analyzers a `shell: disabled` run actually executes.

Repo-declared `staticChecks` are a third thing and are **always** withheld
under `shell: disabled`, on every event: they run command strings the PR
author controls. They report `declared-but-cannot-run` rather than vanishing.
No `analyzers:` value re-enables them.

### Captured analyzer output

Analyzer stdout and stderr are read through one reader per pipe. Each reader
keeps at most 32 MiB per stream and discards the rest while it keeps reading to
end-of-stream, so a chatty analyzer cannot grow the reviewer's memory and never
blocks on a full pipe. The limit is enforced **while the output is read** and
counts bytes: a stream of multi-byte text can be cut below 32 Mi characters.
The retained head is then cut on a redaction-safe boundary, redacted, and capped
for display; an over-cap stream's outcome carries an "exceeded … per stream"
notice. A stream that carries bytes which are not valid UTF-8 is drained to
end-of-stream anyway and reports a separate invalid-UTF-8 notice, never the
over-cap one.

## Overrides

Enable or disable tools in ``.mergecraft/config.yaml``:

```yaml
analyzers:
  overrides:
    golangci-lint:
      enabled: true
```

See [CONTRIBUTING-ANALYZERS.md](CONTRIBUTING-ANALYZERS.md) to add a tool.

## Noise budget

Inline review comments from analyzers and the reviewing agent share a single cap of **8** slots (measured; configurable via `analyzers.inlineBudget`). Placement is deterministic:

- **Inline** — highest-priority findings up to the cap. Agent findings win tie-breaks over analyzer findings at the same severity and path.
- **Mechanical overflow** — `source: analyzer` / `source: ci` findings that did not earn an inline slot render as a compact `### 🔧 Mechanical findings` table (tool, rule id, path:line). mergeCraft appends this section server-side at publish time.
- **Deferred overflow** — `source: agent` findings that did not earn an inline slot render in `### 🗂 Deferred findings` with severity, path, line, and the **full finding body**. This lane is non-blocking (no inline anchor) and is also server-appended at publish time so overflow reasoning is never discarded.
- **Nitpicks** — `Trivial` severity or `Low value` effort never occupy inline or deferred slots; they belong in the Nitpicks section.

## Verification gate

`Critical` and `Major` findings are hypotheses until the read-only `mergecraft-verifier` subagent reads the cited code. That gate applies to analyzer, CI, and agent-authored findings.

Verification depth is **independent** of inline placement (`analyzers.inlineBudget`, default 8). The verifier dispatch cap is `review.verificationBudget` (default **24**), **scaled per round by `review.roundBudgets`**. Set it to **`0`** to verify every eligible finding with no cap. Three filters run in order: severity (skip `Minor`/`Trivial`), withdrawn memory (skip fingerprints already refuted under `## Withdrawn review findings`), then the verification budget — so pre-budget skips never consume slots. Over-budget fingerprints surface in `skippedOverBudget` for the open-PR ledger.

## Execution preference

For any given gate, in order — the first that can produce a verdict wins:

1. **`repo-native`** — the repo's own pinned toolchain, when this environment can run it.
2. **An existing CI result** — a check run the repo *declared* as proof of that gate (#36).
3. **A managed pinned binary**, then **a container**.
4. **Skip, with a named reason.** A skip is never a finding.

## CI evidence

The Action image usually lacks `make`, the repo's venv, and its pinned toolchains, so a repo-native gate reports `unavailable` even when the consumer's own CI just proved the same thing. Declaring the mapping lets that finished CI stand in:

```yaml
ciEvidence:
  gates:
    # <mergeCraft gate name>: <exact GitHub check-run name>
    lint: Verify (drift gates)
  sarifArtifacts:
    - ruff-sarif
```

- **Declared only.** mergeCraft never infers that a check run *named* `lint` proves the `lint` gate — a pull request can add a workflow with any name it likes. With no `ciEvidence` block nothing is read and no extra API call is made.
- **Green only substitutes.** A declared check run that passed rewrites the gate row to `satisfied-by-ci`. A declared check run that *failed* leaves the row alone and is reported as a `source: ci` finding instead.
- **CI SARIF ingest on complete wait.** Declared `sarifArtifacts` are downloaded after `wait-for-ci` reaches `state=complete` (green or red CI). mergeCraft lists workflow runs for the PR head SHA and fetches matching artifacts from those runs. Wait states `timeout`, `absent`, and `skipped` skip ingest; `workflow_dispatch` does not pre-ingest because the wait job is PR-only.
- **Wait outputs required.** Forward `wait-for-ci` `state` and `failed_count` into the review job as `MERGECRAFT_CI_WAIT_STATE` / `MERGECRAFT_CI_FAILED_COUNT` (or the `CI_STATE` / `CI_FAILED_COUNT` aliases). Without `state=complete` ingest is skipped.
- **`actions: read` required.** The review workflow job must grant `actions: read` so artifact download succeeds. Without it GitHub answers 403 and SARIF ingest is skipped (the review still completes).
- **CI SARIF catalog.** Tools that arrive via CI SARIF when declared in `ciEvidence.sarifArtifacts` and uploaded from the consumer's `ci.yml` include **ruff**, **mypy**, **bandit**, **actionlint**, **zizmor**, **semgrep**, and **trufflehog** — artifact names follow the `<tool>-sarif` pattern and must match both config and workflow upload steps. **trufflehog**'s catalog parser is JSONL; CI converts that output to SARIF so ingest stays one path. A clean scan still uploads a valid empty-results SARIF with tool metadata, never a 0-byte file.
- **Reported, not blamed.** Bare check-run findings start non-blocking; SARIF `error` from declared `sarifArtifacts` keeps Major/Critical. `introduced_by_pr` stays `unknown` until `ci/blame.py` / `ci/flaky.py` attribute a finding to this PR.
- **Redacted.** Log excerpts are truncated and passed through `analyzers/redact.py` before they enter a finding.

## SARIF upload to code scanning

Opt-in, off by default. When enabled, mergeCraft exports the analyzer findings of a pull-request run as SARIF 2.1.0 and uploads them to GitHub code scanning, so mechanical findings stay readable when the review narrative is thin or when findings overflowed the inline comment budget.

```yaml
# .github/workflows/mergecraft.yml
permissions:
  contents: read
  pull-requests: write
  # Required for the upload. Without it GitHub answers 403 and mergeCraft
  # logs a warning — the review still completes.
  security-events: write

jobs:
  review:
    steps:
      - uses: alexhawat/mergeCraft@<sha>
        with:
          sarif_upload: enabled
```

Or in `.mergecraft/config.yaml` (the action input wins when it is set):

```yaml
analyzers:
  sarifUpload: true
```

What is and is not uploaded:

- **Catalog analyzers only.** Only `source: analyzer` findings are eligible. `source: ci` findings carry truncated pipeline log excerpts and `source: agent` findings carry narrative; neither is uploaded, and raw logs never leave the process.
- **The clustered, placed set.** The upload reuses the findings the pipeline already clustered and placed, not the raw analyzer output, so identical findings arrive as one alert. It is *not* truncated at the inline comment budget — the overflow is exactly what this surface exists to show.
- **Trust-gated.** Each finding's analyzer must still pass this run's `trust` x `shell` x `analyzers:` selection chain — the same predicates the pipeline calls, re-evaluated at upload time. A finding from a tool with no catalog manifest cannot be gated, so it is refused.
- **Redacted before serialization.** `message`, `evidence`, `remediation` and `autofix` pass through `analyzers/redact.py` while still typed `Finding`s, before SARIF is built. `path` is left intact: it becomes `artifactLocation.uri`, and mangling it would detach the alert from its file.
- **Never a gate.** A rejected upload — missing permission, code scanning unavailable, transport error — is logged at `warning` and the run continues.

Check-run annotations are the documented alternative surface and are not implemented: they need `checks: write` instead, cap at 50 annotations per request, and largely repeat the inline review comments mergeCraft already posts.
